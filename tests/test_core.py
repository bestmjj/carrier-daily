"""核心层离线测试：配置解析、调度、账号名单、Runner 落盘（不发真实请求）。"""

from __future__ import annotations

import json
import os
import sys
import tempfile
import unittest
from datetime import datetime
from pathlib import Path
from unittest import mock

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from app.core.accounts_book import AccountBook  # noqa: E402
from app.core.config import load_core_config, parse_run_at  # noqa: E402
from app.core.env import env_flag, env_float, env_int  # noqa: E402
from app.core.scheduling import next_run  # noqa: E402
from app.main import Runner  # noqa: E402
from app.providers.base import Account, AccountOutcome, CarrierProvider  # noqa: E402


def make_core(tmp: str, **extra: str):
    env = {"CARRIER_DATA_DIR": tmp, "TZ": "Asia/Shanghai"}
    env.update(extra)
    with mock.patch.dict(os.environ, env, clear=True):
        return load_core_config()


class EnvConfigTests(unittest.TestCase):
    def test_parse_run_at_sorted_unique(self):
        self.assertEqual(parse_run_at("20:10, 08:45,08:45"), [(8, 45), (20, 10)])
        self.assertEqual(parse_run_at("0:05"), [(0, 5)])

    def test_parse_run_at_rejects_bad(self):
        for raw in ("", "8点", "25:00", "08:60", "08:45,abc"):
            with self.assertRaises(ValueError):
                parse_run_at(raw)

    def test_env_helpers(self):
        env = {"A": "on", "B": "off", "C": "12", "D": "1.5", "E": ""}
        self.assertTrue(env_flag("A", False, env))
        self.assertFalse(env_flag("B", True, env))
        self.assertTrue(env_flag("E", True, env))
        self.assertTrue(env_flag("MISSING", True, env))
        self.assertEqual(env_int("C", 3, 1, env), 12)
        self.assertAlmostEqual(env_float("D", 1.0, 0.0, env), 1.5)
        with self.assertRaises(ValueError):
            env_int("C", 3, 20, env)
        self.assertEqual(env_int("E", 3, 20, env), 3)  # 空值直接用默认值

    def test_core_config_defaults_and_providers(self):
        from app.providers import build_providers

        with tempfile.TemporaryDirectory() as tmp:
            core = make_core(tmp, PROVIDERS="unicom, mobile ,unicom", WEB_PORT="8899", WEB_ACCESS_KEY="k")
            self.assertEqual(core.providers, ["unicom", "mobile"])
            self.assertEqual(core.web_port, 8899)
            self.assertEqual(core.web_access_key, "k")
            self.assertEqual(core.run_at, [(8, 45)])
            self.assertEqual(core.keepalive_interval_min, 30)
            with self.assertRaises(ValueError):
                build_providers(make_core(tmp, PROVIDERS="unknown", UNICOM_ACCOUNTS="13800138000"))
            with self.assertRaises(ValueError):
                make_core(tmp, TZ="Mars/Olympus")
            with self.assertRaises(ValueError):
                make_core(tmp, WEB_PORT="0")
            # 两家一起启用时可以正常构建
            both = build_providers(make_core(tmp, PROVIDERS="unicom,mobile", UNICOM_ACCOUNTS="13800138000", MOBILE_ACCOUNTS="13900139000"))
            self.assertEqual([p.key for p in both], ["unicom", "mobile"])


class SchedulingTests(unittest.TestCase):
    def test_next_run_before_and_after(self):
        run_at = [(8, 45), (20, 10)]
        self.assertEqual(next_run(datetime(2026, 12, 27, 7, 0), run_at), datetime(2026, 12, 27, 8, 45))
        self.assertEqual(next_run(datetime(2026, 12, 27, 8, 45), run_at), datetime(2026, 12, 27, 20, 10))
        self.assertEqual(next_run(datetime(2026, 12, 27, 21, 0), run_at), datetime(2026, 12, 28, 8, 45))


class AccountBookTests(unittest.TestCase):
    def test_add_list_remove(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "data" / "accounts.json"
            book = AccountBook(path)
            self.assertEqual(book.list("unicom"), [])
            with self.assertRaises(ValueError):
                book.add("unicom", "12345")
            r = book.add("unicom", "13800138000", "主号")
            self.assertFalse(r["existed"])
            self.assertTrue(book.add("unicom", "13800138000", "")["existed"])
            book.add("unicom", "13900139000")
            book.add("mobile", "13700137000", "移动卡")
            self.assertEqual(book.list("unicom"), [
                {"mobile": "13800138000", "name": "主号"},
                {"mobile": "13900139000", "name": ""},
            ])
            self.assertEqual(book.list("mobile"), [{"mobile": "13700137000", "name": "移动卡"}])
            # 更新备注
            book.add("unicom", "13800138000", "新备注")
            self.assertEqual(book.list("unicom")[0]["name"], "新备注")
            self.assertTrue(book.remove("unicom", "13900139000"))
            self.assertFalse(book.remove("unicom", "13900139000"))
            self.assertEqual([x["mobile"] for x in book.list("unicom")], ["13800138000"])
            # 持久化、不含凭据字段
            data = json.loads(path.read_text(encoding="utf-8"))
            self.assertEqual(set(data["accounts"]["unicom"][0].keys()), {"mobile", "name"})
            if os.name == "posix":
                self.assertEqual(path.stat().st_mode & 0o777, 0o600)

    def test_corrupt_file_treated_as_empty(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "accounts.json"
            path.write_text("{not json", encoding="utf-8")
            self.assertEqual(AccountBook(path).list("unicom"), [])


class _StubProvider(CarrierProvider):
    key = "stub"
    name = "测试运营商"
    login_web = True

    def load(self):
        self._accounts = [Account(index=1, name="账号1", mobile="13800138000", managed=True)]

    def run(self, log, only=None):
        self.last_only = only
        return [AccountOutcome(account=self._accounts[0], res={"status": "ok", "msg": ""}, logs=["行1"])], ["提示1"]

    def compose(self, outcomes, stamp):
        return [(f"标题 {o.account.index}", f"正文 {stamp} {o.res['status']}") for o in outcomes]

    def compose_summary(self, outcomes, stamp):
        return ("汇总标题", f"汇总 {len(outcomes)}")

    def web_accounts(self):
        return [{"mobile": "13800138000", "mobile_masked": "138****8000", "name": "账号1", "logged_in": True}]

    def web_send_sms(self, mobile, name="", result_token=""):
        return {"ok": True, "status": "sent", "message": f"sent {mobile} {name} {result_token}"}

    def web_login(self, mobile, code):
        return {"ok": code == "123456", "message": "ok" if code == "123456" else "bad code"}

    def web_remove_account(self, mobile):
        return {"ok": True, "message": "removed"}


class RunnerTests(unittest.TestCase):
    def test_round_off_mode_writes_result(self):
        with tempfile.TemporaryDirectory() as tmp:
            core = make_core(tmp, PUSH_MODE="off")
            provider = _StubProvider(core)
            provider.load()
            runner = Runner(core, [provider])
            self.assertTrue(runner.run_round("test", wait=True))
            doc = json.loads((core.data_dir / "last_result.json").read_text(encoding="utf-8"))
            self.assertEqual(doc["trigger"], "test")
            p = doc["providers"]["stub"]
            self.assertEqual(p["notes"], ["提示1"])
            o = p["outcomes"][0]
            self.assertEqual(o["status"], "ok")
            self.assertEqual(o["mobile_masked"], "138****8000")
            self.assertEqual(o["logs"], ["行1"])
            self.assertEqual(doc["push"], [])

    def test_round_sends_per_account_push(self):
        with tempfile.TemporaryDirectory() as tmp:
            core = make_core(tmp, PUSH_MODE="per-account", PUSHPLUS_TOKEN="tok")
            provider = _StubProvider(core)
            provider.load()
            runner = Runner(core, [provider])
            calls = []

            def fake_send(token, title, content, **kw):
                calls.append((token, title, content))
                return True, "seq1"

            with mock.patch("app.main.send_pushplus", side_effect=fake_send):
                runner.run_round("test")
            self.assertEqual(len(calls), 1)
            self.assertEqual(calls[0][0], "tok")
            self.assertTrue(calls[0][1].startswith("标题 1"))
            pushed = json.loads((core.data_dir / "last_push.json").read_text(encoding="utf-8"))
            self.assertTrue(pushed["results"][0]["ok"])

    def test_round_summary_mode(self):
        with tempfile.TemporaryDirectory() as tmp:
            core = make_core(tmp, PUSH_MODE="summary", PUSHPLUS_TOKEN="tok")
            provider = _StubProvider(core)
            provider.load()
            runner = Runner(core, [provider])
            calls = []
            with mock.patch("app.main.send_pushplus", side_effect=lambda *a, **k: (calls.append(a) or (True, "x"))):
                runner.run_round("test")
            self.assertEqual([c[1] for c in calls], ["汇总标题"])

    def test_round_without_token_skips_push(self):
        with tempfile.TemporaryDirectory() as tmp:
            core = make_core(tmp, PUSH_MODE="per-account", PUSHPLUS_TOKEN="")
            provider = _StubProvider(core)
            provider.load()
            runner = Runner(core, [provider])
            with mock.patch("app.main.send_pushplus") as m:
                runner.run_round("test")
                m.assert_not_called()

    def test_provider_exception_isolated(self):
        class Bad(_StubProvider):
            key = "bad"
            name = "坏运营商"

            def run(self, log, only=None):
                raise RuntimeError("炸了")

        with tempfile.TemporaryDirectory() as tmp:
            core = make_core(tmp, PUSH_MODE="off")
            bad = Bad(core)
            bad.load()
            good = _StubProvider(core)
            good.load()
            runner = Runner(core, [bad, good])
            runner.run_round("test")
            doc = json.loads((core.data_dir / "last_result.json").read_text(encoding="utf-8"))
            self.assertIn("炸了", doc["providers"]["bad"]["notes"][0])
            self.assertEqual(doc["providers"]["bad"]["outcomes"], [])
            # 第二个 provider 仍正常执行
            self.assertEqual(len(doc["providers"]["stub"]["outcomes"]), 1)

    def test_round_only_selected_account(self):
        with tempfile.TemporaryDirectory() as tmp:
            core = make_core(tmp, PUSH_MODE="off")
            first = _StubProvider(core)
            first.load()
            other = _StubProvider(core)
            other.key = "other"
            other.load()
            other._accounts = [Account(index=1, name="账号1", mobile="13900139000", managed=True)]
            runner = Runner(core, [first, other])
            self.assertTrue(runner.run_round("web", wait=True, only={"13900139000"}))
            doc = json.loads((core.data_dir / "last_result.json").read_text(encoding="utf-8"))
            self.assertEqual(doc["only"], ["13900139000"])
            self.assertNotIn("stub", doc["providers"])
            self.assertIn("other", doc["providers"])
            self.assertEqual(other.last_only, {"13900139000"})
            self.assertFalse(hasattr(first, "last_only"))
            log_text = "".join(p.read_text(encoding="utf-8") for p in (core.data_dir / "logs").glob("*.log"))
            self.assertIn("账号：139****9000", log_text)
            self.assertIn("--- 测试运营商（other）---", log_text)
            # 全量执行时传 only=None
            runner.run_round("web", wait=True)
            self.assertIsNone(first.last_only)

    def test_round_only_unknown_account_logs_note(self):
        with tempfile.TemporaryDirectory() as tmp:
            core = make_core(tmp, PUSH_MODE="off")
            provider = _StubProvider(core)
            provider.load()
            runner = Runner(core, [provider])
            self.assertTrue(runner.run_round("web", wait=True, only={"13700137000"}))
            doc = json.loads((core.data_dir / "last_result.json").read_text(encoding="utf-8"))
            self.assertEqual(doc["providers"], {})
            log_text = "".join(p.read_text(encoding="utf-8") for p in (core.data_dir / "logs").glob("*.log"))
            self.assertIn("指定账号不在当前账号名单中", log_text)


if __name__ == "__main__":
    unittest.main()
