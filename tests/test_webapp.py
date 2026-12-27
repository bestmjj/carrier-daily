"""Web 管理台离线测试：页面、状态、口令校验、短信/登录/删除/立即执行/刷新路由。"""

from __future__ import annotations

import json
import os
import sys
import tempfile
import threading
import unittest
import urllib.error
import urllib.request
from pathlib import Path
from unittest import mock

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from app.core.config import load_core_config  # noqa: E402
from app.core.webapp import WebContext, make_server  # noqa: E402
from app.providers.base import Account, CarrierProvider  # noqa: E402


class _StubProvider(CarrierProvider):
    key = "stub"
    name = "测试运营商"
    login_web = True

    def load(self):
        self._accounts = [Account(index=1, name="主号", mobile="13800138000", managed=True)]
        self.calls: list[tuple] = []

    def run(self, log, only=None):
        raise AssertionError("web 测试不调用 run")

    def compose(self, outcomes, stamp):
        return []

    def web_accounts(self):
        return [{
            "mobile": "13800138000", "mobile_masked": "138****8000", "name": "主号",
            "managed": True, "source": "web", "logged_in": True,
            "updated_at": "2026-12-27T09:00:00+08:00", "login_hint": "",
        }]

    def web_send_sms(self, mobile, name="", result_token=""):
        self.calls.append(("send", mobile, name, result_token))
        return {"ok": True, "status": "sent", "message": "验证码已发送"}

    def web_captcha(self, mobile, challenge_mobile, ticket, rand_str):
        self.calls.append(("captcha", mobile, challenge_mobile, ticket, rand_str))
        return {"ok": True, "result_token": "RT"}

    def web_login(self, mobile, code):
        self.calls.append(("login", mobile, code))
        return {"ok": code == "123456", "message": "登录成功" if code == "123456" else "验证码有误"}

    def web_remove_account(self, mobile):
        self.calls.append(("remove", mobile))
        return {"ok": True, "message": "已删除"}


def _load(tmp: str, **extra: str):
    env = {"CARRIER_DATA_DIR": tmp, "TZ": "Asia/Shanghai", **extra}
    with mock.patch.dict(os.environ, env, clear=True):
        return load_core_config()


class WebAppTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.core = _load(self.tmp.name, WEB_ACCESS_KEY="", PUSH_MODE="per-account")
        self.provider = _StubProvider(self.core)
        self.provider.load()
        self.actions = {"run": 0, "refresh": 0}
        ctx = WebContext(
            self.core,
            [self.provider],
            run_now=self._run_now,
            refresh=self._refresh,
            next_run_text=lambda: "2026-12-28 08:45",
        )
        self.server = make_server(ctx, "127.0.0.1", 0)
        self.port = self.server.server_address[1]
        self.thread = threading.Thread(target=self.server.serve_forever, kwargs={"poll_interval": 0.1}, daemon=True)
        self.thread.start()

    def tearDown(self):
        self.server.shutdown()
        self.server.server_close()
        self.tmp.cleanup()

    def _run_now(self, only=None):
        self.actions["run"] += 1
        self.actions["only"] = only
        return True

    def _refresh(self):
        self.actions["refresh"] += 1
        return ["账号1 登录态已刷新"]

    def _call(self, path, body=None, headers=None, method=None):
        url = f"http://127.0.0.1:{self.port}{path}"
        data = None
        hdrs = dict(headers or {})
        if body is not None:
            data = json.dumps(body).encode("utf-8")
            hdrs.setdefault("Content-Type", "application/json")
        req = urllib.request.Request(url, data=data, headers=hdrs, method=method or ("POST" if data is not None else "GET"))
        try:
            with urllib.request.urlopen(req, timeout=5) as resp:
                raw = resp.read().decode("utf-8")
                return resp.status, raw
        except urllib.error.HTTPError as exc:
            return exc.code, exc.read().decode("utf-8")

    def _json(self, path, body=None, headers=None):
        status, raw = self._call(path, body, headers)
        return status, json.loads(raw)

    def test_index_page(self):
        status, raw = self._call("/")
        self.assertEqual(status, 200)
        self.assertIn("运营商每日签到", raw)
        self.assertIn("TJCaptcha.js", raw)

    def test_state(self):
        status, data = self._json("/api/state")
        self.assertEqual(status, 200)
        self.assertTrue(data["ok"])
        self.assertEqual(data["next_run"], "2026-12-28 08:45")
        self.assertEqual(data["run_at_text"], "08:45")
        p = data["providers"][0]
        self.assertEqual(p["key"], "stub")
        self.assertEqual(p["logged_in"], 1)
        self.assertEqual(p["accounts"][0]["mobile_masked"], "138****8000")

    def test_send_login_captcha_remove(self):
        status, data = self._json("/api/send", {"provider": "stub", "mobile": "13800138000", "name": "主号"})
        self.assertEqual(status, 200)
        self.assertTrue(data["ok"])
        self.assertEqual(self.provider.calls[-1], ("send", "13800138000", "主号", ""))

        status, data = self._json("/api/captcha", {
            "provider": "stub", "mobile": "13800138000", "challenge_mobile": "C",
            "ticket": "T", "randstr": "R",
        })
        self.assertEqual(data["result_token"], "RT")
        self.assertEqual(self.provider.calls[-1], ("captcha", "13800138000", "C", "T", "R"))

        status, data = self._json("/api/login", {"provider": "stub", "mobile": "13800138000", "code": "000000"})
        self.assertFalse(data["ok"])
        status, data = self._json("/api/login", {"provider": "stub", "mobile": "13800138000", "code": "123456"})
        self.assertTrue(data["ok"])

        status, data = self._json("/api/remove", {"provider": "stub", "mobile": "13800138000"})
        self.assertTrue(data["ok"])
        self.assertEqual(self.provider.calls[-1], ("remove", "13800138000"))

    def test_unknown_provider_and_action(self):
        status, data = self._json("/api/send", {"provider": "nope", "mobile": "13800138000"})
        self.assertEqual(status, 200)
        self.assertFalse(data["ok"])
        status, data = self._json("/api/nope", {})
        self.assertEqual(status, 404)
        status, data = self._json("/api/login", {"provider": "stub", "mobile": "13800138000", "code": "1"})
        self.assertIn("验证码有误", data["message"])

    def test_run_and_refresh(self):
        status, data = self._json("/api/run", {})
        self.assertTrue(data["ok"])
        self.assertEqual(self.actions["run"], 1)
        status, data = self._json("/api/refresh", {})
        self.assertTrue(data["ok"])
        self.assertEqual(data["lines"], ["账号1 登录态已刷新"])
        self.assertEqual(self.actions["refresh"], 1)

    def test_run_single_account(self):
        status, data = self._json("/api/run", {"provider": "stub", "mobile": "13800138000"})
        self.assertEqual(status, 200)
        self.assertTrue(data["ok"])
        self.assertTrue(data["started"])
        self.assertEqual(self.actions["only"], {"13800138000"})
        self.assertIn("账号1", data["message"])
        self.assertIn("138****8000", data["message"])
        # 未找到的号码 / 未知运营商
        status, data = self._json("/api/run", {"provider": "stub", "mobile": "13900139000"})
        self.assertFalse(data["ok"])
        self.assertIn("未找到该账号", data["message"])
        status, data = self._json("/api/run", {"provider": "nope", "mobile": "13800138000"})
        self.assertFalse(data["ok"])
        # 全量执行传 None
        status, data = self._json("/api/run", {})
        self.assertTrue(data["ok"])
        self.assertIsNone(self.actions["only"])
        self.assertEqual(self.actions["run"], 2)

    def test_index_has_account_run_button(self):
        status, raw = self._call("/")
        self.assertIn("function runAccount", raw)
        self.assertIn("只执行这个账号的签到任务", raw)

    def test_login_failure_is_logged(self):
        logs: list[str] = []
        ctx = WebContext(self.core, [self.provider], run_now=lambda only=None: True,
                         refresh=lambda: [], next_run_text=lambda: "", log=logs.append)
        res = ctx.dispatch("login", {"provider": "stub", "mobile": "13800138000", "code": "000000"})
        self.assertFalse(res["ok"])
        self.assertTrue(any("[web] 测试运营商 短信登录未成功" in x for x in logs), logs)
        res = ctx.dispatch("login", {"provider": "stub", "mobile": "13800138000", "code": "123456"})
        self.assertTrue(res["ok"])
        self.assertTrue(any("短信登录成功" in x for x in logs), logs)

    def test_bad_json_and_method(self):
        req = urllib.request.Request(
            f"http://127.0.0.1:{self.port}/api/send", data=b"{bad", headers={"Content-Type": "application/json"}, method="POST",
        )
        with self.assertRaises(urllib.error.HTTPError) as cm:
            urllib.request.urlopen(req, timeout=5)
        self.assertEqual(cm.exception.code, 400)
        status, _ = self._call("/api/state", method="POST")
        self.assertEqual(status, 404)

    def test_provider_without_captcha(self):
        class NoCaptcha(_StubProvider):
            web_captcha = None  # type: ignore[assignment]

        p = NoCaptcha(self.core)
        p.load()
        ctx = WebContext(self.core, [p], run_now=self._run_now, refresh=self._refresh, next_run_text=lambda: "")
        self.assertEqual(ctx.dispatch("captcha", {"provider": "stub", "mobile": "13800138000"})["ok"], False)


class WebAccessKeyTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.core = _load(self.tmp.name, WEB_ACCESS_KEY="s3cret")
        self.provider = _StubProvider(self.core)
        self.provider.load()
        ctx = WebContext(
            self.core, [self.provider], run_now=lambda only=None: True, refresh=lambda: [], next_run_text=lambda: "",
        )
        self.server = make_server(ctx, "127.0.0.1", 0)
        self.port = self.server.server_address[1]
        threading.Thread(target=self.server.serve_forever, kwargs={"poll_interval": 0.1}, daemon=True).start()

    def tearDown(self):
        self.server.shutdown()
        self.server.server_close()
        self.tmp.cleanup()

    def _get(self, path, headers=None):
        req = urllib.request.Request(f"http://127.0.0.1:{self.port}{path}", headers=headers or {})
        try:
            with urllib.request.urlopen(req, timeout=5) as resp:
                return resp.status, resp.read().decode("utf-8")
        except urllib.error.HTTPError as exc:
            return exc.code, exc.read().decode("utf-8")

    def test_access_key_required(self):
        status, _ = self._get("/api/state")
        self.assertEqual(status, 401)
        status, raw = self._get("/api/state", {"X-Access-Key": "wrong"})
        self.assertEqual(status, 401)
        status, raw = self._get("/api/state", {"X-Access-Key": "s3cret"})
        self.assertEqual(status, 200)
        self.assertTrue(json.loads(raw)["ok"])
        status, raw = self._get("/api/state?key=s3cret")
        self.assertEqual(status, 200)
        # 页面本身不需要口令（口令在页面里输入）
        status, raw = self._get("/")
        self.assertEqual(status, 200)


if __name__ == "__main__":
    unittest.main()
