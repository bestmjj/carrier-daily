"""暂停账号与风控告警离线测试：暂停存储、跳过执行/保活、管理台动作、风控识别与 pushplus 告警。"""

from __future__ import annotations

import json
import os
import sys
import tempfile
import threading
import unittest
import urllib.request
from pathlib import Path
from unittest import mock

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from app.core.config import load_core_config  # noqa: E402
from app.core.pause import PauseBook  # noqa: E402
from app.core.risk import RiskAlerter, RiskBook, risk_reason  # noqa: E402
from app.core.webapp import WebContext, make_server  # noqa: E402
from app.main import Runner  # noqa: E402
from app.providers.base import Account, AccountOutcome, CarrierProvider  # noqa: E402
from app.providers.mobile import MobileProvider  # noqa: E402
from app.providers.unicom import UnicomProvider  # noqa: E402


def _core(tmp: str, **extra: str):
    env = {"CARRIER_DATA_DIR": tmp, "TZ": "Asia/Shanghai"}
    env.update(extra)
    with mock.patch.dict(os.environ, env, clear=True):
        return load_core_config()


def _make_mobile(tmp: str, **extra: str) -> MobileProvider:
    env = {"CARRIER_DATA_DIR": tmp, "TZ": "Asia/Shanghai", **extra}
    with mock.patch.dict(os.environ, env, clear=True):
        p = MobileProvider(load_core_config())
        p.load()
    return p


def _make_unicom(tmp: str, **extra: str) -> UnicomProvider:
    env = {"CARRIER_DATA_DIR": tmp, "TZ": "Asia/Shanghai", **extra}
    with mock.patch.dict(os.environ, env, clear=True):
        p = UnicomProvider(load_core_config())
        p.load()
    return p


class RiskDetectionTests(unittest.TestCase):
    def test_codes_and_keywords(self):
        self.assertTrue(risk_reason("214100", ""))
        self.assertTrue(risk_reason("TRAFFIC_LIMITED", ""))
        self.assertTrue(risk_reason("USER_LIMITED", ""))
        self.assertTrue(risk_reason("WORK_ORDER_RESTRIC_LIMIT", ""))
        self.assertTrue(risk_reason("", "操作频繁，请稍后再试"))
        self.assertTrue(risk_reason("", "官方要求完成滑块验证"))
        self.assertTrue(risk_reason("", "疑似命中风控"))
        self.assertEqual(risk_reason("", "验证码错误"), "")
        self.assertEqual(risk_reason("NET_ERROR", "官方服务繁忙"), "")
        self.assertEqual(risk_reason("PRIZE_LIMIT_DAY", "今日领取次数已用完"), "")


class PauseBookTests(unittest.TestCase):
    def test_persist_set_clear(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "paused.json"
            book = PauseBook(path)
            self.assertFalse(book.is_paused("mobile", "13800138000"))
            self.assertTrue(book.set_paused("mobile", "13800138000", True))
            self.assertFalse(book.set_paused("mobile", "13800138000", True))
            self.assertEqual(book.paused_set("mobile"), {"13800138000"})
            self.assertEqual(PauseBook(path).paused_set("mobile"), {"13800138000"})
            self.assertTrue(book.set_paused("mobile", "13800138000", False))
            self.assertEqual(PauseBook(path).paused_set("mobile"), set())
            with self.assertRaises(ValueError):
                book.set_paused("mobile", "123", True)


class MobilePauseTests(unittest.TestCase):
    def test_run_skips_paused_account_and_logs(self):
        with tempfile.TemporaryDirectory() as tmp:
            p = _make_mobile(tmp, MOBILE_ACCOUNTS="13800138000 13900139000")
            p.store.save("13800138000", {"cookies": {"QWHD_SESSION_TOKEN": "x"}, "saved_at": "t"})
            p.store.save("13900139000", {"cookies": {"QWHD_SESSION_TOKEN": "y"}, "saved_at": "t"})
            p.set_paused("13800138000", True)
            state = {"result": "already", "today_signed": True, "marked_times": 1, "total_times": 3,
                     "cycle_complete": False, "prizes": []}
            logs: list[str] = []
            with mock.patch.object(p.checkin, "signin", return_value=state) as signin:
                outcomes, _ = p.run(logs.append)
            self.assertEqual([o.account.mobile for o in outcomes], ["13900139000"])
            self.assertEqual(signin.call_count, 1)
            self.assertEqual(signin.call_args[0][1], "13900139000")
            self.assertTrue(any("[暂停] 中国移动 账号1 138****8000 已暂停，跳过签到" in ln for ln in logs), logs)

    def test_only_paused_account_executes_nothing(self):
        with tempfile.TemporaryDirectory() as tmp:
            p = _make_mobile(tmp, MOBILE_ACCOUNTS="13800138000")
            p.store.save("13800138000", {"cookies": {"QWHD_SESSION_TOKEN": "x"}, "saved_at": "t"})
            p.set_paused("13800138000", True)
            logs: list[str] = []
            with mock.patch.object(p.checkin, "signin") as signin:
                outcomes, _ = p.run(logs.append, only={"13800138000"})
            self.assertEqual(outcomes, [])
            self.assertFalse(signin.called)
            self.assertTrue(any("已暂停，跳过签到" in ln for ln in logs), logs)

    def test_keepalive_and_refresh_skip_paused(self):
        with tempfile.TemporaryDirectory() as tmp:
            p = _make_mobile(tmp, MOBILE_ACCOUNTS="13800138000 13900139000")
            for m in ("13800138000", "13900139000"):
                p.store.save(m, {"cookies": {"QWHD_SESSION_TOKEN": "x"}, "saved_at": "t"})
            p.app_store.save("13800138000", {"cookie": "JSESSIONID=a", "phone": "13800138000", "refreshed_at": 0})
            p.set_paused("13800138000", True)
            with mock.patch.object(p.checkin, "status", return_value={
                "today_signed": True, "marked_times": 1, "total_times": 3,
            }) as status, \
                 mock.patch.object(p, "_refresh_app_cred") as refresh:
                p.keepalive(lambda _m: None)
            self.assertFalse(refresh.called)
            self.assertEqual([c.args[1] for c in status.call_args_list], ["13900139000"])
            with mock.patch.object(p.checkin, "status", return_value={
                "today_signed": True, "marked_times": 1, "total_times": 3,
            }):
                lines = p.refresh_all(lambda _m: None)
            self.assertEqual(len(lines), 2)
            self.assertIn("已暂停（跳过校验", lines[0])
            self.assertIn("会话有效", lines[1])

    def test_web_accounts_show_pause_and_risk_and_remove_clears(self):
        with tempfile.TemporaryDirectory() as tmp:
            p = _make_mobile(tmp, MOBILE_ACCOUNTS="13800138000")
            p.set_paused("13800138000", True)
            p.risk_book.record("mobile", "13800138000", code="214100", message="要求滑块验证",
                               source="App 登录", pushed=True, ts=1000.0)
            row = p.web_accounts()[0]
            self.assertTrue(row["paused"])
            self.assertEqual(row["risk"]["code"], "214100")
            # env 号码不能删；模拟网页添加的号码删除后暂停/风控标记一并清除
            p2 = _make_mobile(tmp, MOBILE_ACCOUNTS="13900139000")
            p2.book.add("mobile", "13800138000", "")
            p2.set_paused("13800138000", True)
            p2.risk_book.record("mobile", "13800138000", code="214100", message="x", source="s", pushed=False, ts=1000.0)
            r = p2.web_remove_account("13800138000")
            self.assertTrue(r["ok"], r)
            self.assertFalse(p2.is_paused("13800138000"))
            self.assertIsNone(p2.risk_book.last("mobile", "13800138000"))

    def test_status_and_check_lines_mention_paused(self):
        with tempfile.TemporaryDirectory() as tmp:
            p = _make_mobile(tmp, MOBILE_ACCOUNTS="13800138000")
            p.set_paused("13800138000", True)
            self.assertIn("已暂停 1 个", p.status_lines()[0])
            self.assertTrue(any("已暂停: 1 个" in ln for _ok, ln in p.check_lines()))


class UnicomPauseTests(unittest.TestCase):
    def test_run_and_refresh_skip_paused(self):
        with tempfile.TemporaryDirectory() as tmp:
            p = _make_unicom(tmp, UNICOM_ACCOUNTS="13800138000")
            p.set_paused("13800138000", True)
            logs: list[str] = []
            outcomes, _ = p.run(logs.append)
            self.assertEqual(outcomes, [])
            self.assertTrue(any("[暂停] 中国联通" in ln and "已暂停，跳过签到" in ln for ln in logs), logs)
            lines = p.refresh_all(lambda _m: None)
            self.assertEqual(len(lines), 1)
            self.assertIn("已暂停（跳过校验", lines[0])
            row = p.web_accounts()[0]
            self.assertTrue(row["paused"])
            self.assertEqual(row["risk"], {})


class _PauseStubProvider(CarrierProvider):
    key = "stub"
    name = "测试运营商"
    login_web = True

    def load(self):
        self._accounts = [Account(index=1, name="主号", mobile="13800138000", managed=True)]
        self.calls: list[tuple] = []

    def run(self, log, only=None):
        raise AssertionError("not used in web tests")

    def compose(self, outcomes, stamp):
        return []

    def web_accounts(self):
        return [{
            "mobile": "13800138000", "mobile_masked": "138****8000", "name": "主号",
            "managed": True, "source": "web", "logged_in": True, "updated_at": "",
            "login_hint": "", "app_logged_in": False, "app_updated_at": "",
            "paused": self.is_paused("13800138000"),
            "risk": self.risk_info("13800138000") or {},
        }]

    def web_send_sms(self, mobile, name="", result_token=""):
        self.calls.append(("send", mobile))
        return {"ok": False, "code": "TRAFFIC_LIMITED", "message": "操作频繁，请稍后再试"}


class WebPauseAndRiskTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.core = _core(self.tmp.name, PUSH_MODE="off", PUSHPLUS_TOKEN="tok")
        self.provider = _PauseStubProvider(self.core)
        self.provider.load()
        self.logs: list[str] = []
        self.run_calls: list = []
        self.ctx = WebContext(
            self.core, [self.provider],
            run_now=lambda only=None: self.run_calls.append(only) or True,
            refresh=lambda: [], next_run_text=lambda: "", log=self.logs.append,
        )

    def tearDown(self):
        self.tmp.cleanup()

    def test_pause_resume_dispatch_and_state(self):
        r = self.ctx.dispatch("pause", {"provider": "stub", "mobile": "13800138000"})
        self.assertTrue(r["ok"])
        self.assertTrue(r["paused"])
        self.assertIn("已暂停", r["message"])
        state = self.ctx.state_payload()
        self.assertEqual(state["providers"][0]["paused"], 1)
        self.assertTrue(state["providers"][0]["accounts"][0]["paused"])
        self.assertTrue(any("[web] 暂停账号：测试运营商 账号1 138****8000" in ln for ln in self.logs), self.logs)

        # 暂停中的账号不能单独执行
        run = self.ctx.dispatch("run", {"provider": "stub", "mobile": "13800138000"})
        self.assertFalse(run["ok"])
        self.assertIn("已暂停", run["message"])
        self.assertEqual(self.run_calls, [])

        # 记录风控后恢复：清除风控标记并允许执行
        self.provider.risk_book.record("stub", "13800138000", code="214100", message="要求滑块",
                                       source="App 登录", pushed=False, ts=1000.0)
        r2 = self.ctx.dispatch("resume", {"provider": "stub", "mobile": "13800138000"})
        self.assertTrue(r2["ok"])
        self.assertFalse(r2["paused"])
        self.assertIsNone(self.provider.risk_book.last("stub", "13800138000"))
        self.assertEqual(self.ctx.state_payload()["providers"][0]["paused"], 0)
        self.assertTrue(any("[web] 恢复账号：" in ln for ln in self.logs), self.logs)
        run2 = self.ctx.dispatch("run", {"provider": "stub", "mobile": "13800138000"})
        self.assertTrue(run2["ok"])
        self.assertEqual(self.run_calls, [{"13800138000"}])

    def test_web_action_failure_triggers_risk_alert_even_with_push_off(self):
        with mock.patch("app.core.risk.send_pushplus", return_value=(True, "flow-1")) as send:
            res = self.ctx.dispatch("send", {"provider": "stub", "mobile": "13800138000"})
        self.assertFalse(res["ok"])
        self.assertEqual(send.call_count, 1)
        title = send.call_args.args[1]
        self.assertIn("风控告警", title)
        self.assertIn("138****8000", title)
        self.assertTrue(any("[风控告警]" in ln for ln in self.logs), self.logs)
        rec = self.ctx.risk.book.last("stub", "13800138000")
        self.assertEqual(rec["code"], "TRAFFIC_LIMITED")

    def test_http_pause_routes(self):
        server = make_server(self.ctx, "127.0.0.1", 0)
        port = server.server_address[1]
        thread = threading.Thread(target=server.serve_forever, kwargs={"poll_interval": 0.05}, daemon=True)
        thread.start()
        try:
            body = json.dumps({"provider": "stub", "mobile": "13800138000"}).encode("utf-8")
            for path in ("/api/pause", "/api/resume"):
                req = urllib.request.Request(f"http://127.0.0.1:{port}{path}", data=body,
                                             headers={"Content-Type": "application/json"}, method="POST")
                with urllib.request.urlopen(req, timeout=5) as resp:
                    data = json.loads(resp.read().decode("utf-8"))
                self.assertTrue(data["ok"], (path, data))
        finally:
            server.shutdown()
            server.server_close()


class RiskAlerterTests(unittest.TestCase):
    def test_alert_push_throttle_and_history(self):
        with tempfile.TemporaryDirectory() as tmp:
            core = _core(tmp, PUSHPLUS_TOKEN="tok", PUSH_MODE="per-account", PUSHPLUS_TOPIC="grp")
            clock = [1000.0]
            logs: list[str] = []
            alerter = RiskAlerter(core, logs.append, clock=lambda: clock[0], cooldown=1800)
            with mock.patch("app.core.risk.send_pushplus", return_value=(True, "flow-1")) as send:
                r1 = alerter.alert("mobile", "中国移动", "13800138000", "214100", "要求滑块验证", source="App 登录")
                self.assertFalse(r1["suppressed"])
                self.assertTrue(r1["pushed"])
                self.assertEqual(send.call_count, 1)
                args, kwargs = send.call_args
                self.assertEqual(args[0], "tok")
                self.assertIn("风控告警", args[1])
                self.assertIn("214100", args[2])
                self.assertIn("暂停", args[2])
                self.assertEqual(kwargs.get("topic"), "grp")
                self.assertTrue(any("[风控告警]" in ln and "已通过 pushplus" in ln for ln in logs), logs)
                # 同账号同风控码冷却期内不重复推送
                r2 = alerter.alert("mobile", "中国移动", "13800138000", "214100", "要求滑块验证", source="签到")
                self.assertTrue(r2["suppressed"])
                self.assertEqual(send.call_count, 1)
                self.assertIn("不重复推送", logs[-1])
                # 冷却结束后再次推送
                clock[0] += 1801
                r3 = alerter.alert("mobile", "中国移动", "13800138000", "214100", "要求滑块验证", source="签到")
                self.assertTrue(r3["pushed"])
                self.assertEqual(send.call_count, 2)
            self.assertEqual(len(alerter.book._load()["history"]), 2)
            self.assertEqual(alerter.book.last("mobile", "13800138000")["code"], "214100")

    def test_no_token_and_push_failure_are_logged(self):
        with tempfile.TemporaryDirectory() as tmp:
            core = _core(tmp, PUSH_MODE="off")
            logs: list[str] = []
            alerter = RiskAlerter(core, logs.append, clock=lambda: 1000.0)
            with mock.patch("app.core.risk.send_pushplus") as send:
                r = alerter.alert("stub", "测试运营商", "13800138000", "", "操作频繁，请稍后再试")
            self.assertFalse(r["pushed"])
            self.assertFalse(send.called)
            self.assertIn("未配置 PUSHPLUS_TOKEN", logs[-1])

            core2 = _core(tmp, PUSHPLUS_TOKEN="tok", PUSH_MODE="off")
            logs2: list[str] = []
            alerter2 = RiskAlerter(core2, logs2.append, clock=lambda: 1000.0)
            with mock.patch("app.core.risk.send_pushplus", return_value=(False, "code=999")):
                r2 = alerter2.alert("stub", "测试运营商", "13800138000", "USER_LIMITED", "官方限制该号码参与")
            self.assertFalse(r2["pushed"])
            self.assertIn("pushplus 推送失败", logs2[-1])


class _RiskOutcomeProvider(CarrierProvider):
    key = "stub"
    name = "测试运营商"

    def load(self):
        self._accounts = [Account(index=1, name="主号", mobile="13800138000", managed=True)]

    def run(self, log, only=None):
        return [AccountOutcome(account=self._accounts[0], res={
            "status": "fail", "code": "TRAFFIC_LIMITED", "msg": "当前参与用户太多啦，请稍后重试",
        })], []

    def compose(self, outcomes, stamp):
        return [("标题", "正文")]

    def compose_summary(self, outcomes, stamp):
        return ("汇总标题", "汇总正文")


class RunnerRiskAlertTests(unittest.TestCase):
    def test_runner_pushes_risk_alert_even_when_normal_push_off(self):
        with tempfile.TemporaryDirectory() as tmp:
            core = _core(tmp, PUSH_MODE="off", PUSHPLUS_TOKEN="tok")
            p = _RiskOutcomeProvider(core)
            p.load()
            runner = Runner(core, [p])
            logs: list[str] = []
            runner.log = logs.append  # 避免测试输出到 stdout，同时收集日志
            with mock.patch("app.core.risk.send_pushplus", return_value=(True, "flow-1")) as send:
                self.assertTrue(runner.run_round("schedule", wait=True))
            self.assertEqual(send.call_count, 1)
            self.assertIn("风控告警", send.call_args.args[1])
            self.assertTrue(any("[风控告警]" in ln for ln in logs), logs)
            doc = json.loads((Path(tmp) / "last_result.json").read_text(encoding="utf-8"))
            risks = doc["providers"]["stub"]["risks"]
            self.assertEqual(risks[0]["code"], "TRAFFIC_LIMITED")
            push = json.loads((Path(tmp) / "last_push.json").read_text(encoding="utf-8"))
            self.assertEqual(push["results"], [])  # 常规推送仍按 PUSH_MODE=off 关闭

    def test_runner_alert_when_login_failure_has_risk_message(self):
        with tempfile.TemporaryDirectory() as tmp:
            core = _core(tmp, PUSH_MODE="summary", PUSHPLUS_TOKEN="tok")
            p = _RiskOutcomeProvider(core)
            p.load()
            p.run = lambda log, only=None: ([AccountOutcome(account=p._accounts[0], res={
                "status": "need_login", "msg": "官方要求完成滑块验证",
            })], [])
            runner = Runner(core, [p])
            logs: list[str] = []
            runner.log = logs.append
            with mock.patch("app.core.risk.send_pushplus", return_value=(True, "flow-1")) as send, \
                 mock.patch("app.main.send_pushplus", return_value=(True, "flow-2")) as regular:
                runner.run_round("schedule", wait=True)
            self.assertEqual(send.call_count, 1)
            self.assertEqual(regular.call_count, 1)
            titles = [regular.call_args.args[1]]
            self.assertTrue(any("风控告警" in c.args[1] for c in send.call_args_list), titles)
            self.assertTrue(any("汇总标题" in c.args[1] for c in regular.call_args_list), titles)
            self.assertTrue(any("[风控告警]" in ln for ln in logs), logs)


class WebAppLoginRiskTests(unittest.TestCase):
    def test_app_login_slider_returns_challenge_and_alerts(self):
        with tempfile.TemporaryDirectory() as tmp:
            core = _core(tmp, PUSH_MODE="off", PUSHPLUS_TOKEN="tok")
            p = _PauseStubProvider(core)
            p.load()

            def app_login(mobile, code, risk_token="", challenge_id=""):
                return {"ok": False, "code": "214100", "message": "官方要求完成滑块验证",
                        "challenge": {"id": "cid", "app_id": "app"}}

            p.web_app_login = app_login  # type: ignore[attr-defined]
            logs: list[str] = []
            ctx = WebContext(core, [p], run_now=lambda _o=None: True, refresh=lambda: [],
                             next_run_text=lambda: "", log=logs.append)
            with mock.patch("app.core.risk.send_pushplus", return_value=(True, "flow-1")) as send:
                r = ctx.dispatch("app_login", {"provider": "stub", "mobile": "13800138000", "code": "123456"})
            self.assertFalse(r["ok"])
            self.assertEqual(r["code"], "214100")
            self.assertEqual(r["challenge"]["id"], "cid")
            self.assertEqual(send.call_count, 1)
            self.assertIn("风控告警", send.call_args.args[1])
            self.assertTrue(any("[风控告警]" in ln for ln in logs), logs)


if __name__ == "__main__":
    unittest.main()
