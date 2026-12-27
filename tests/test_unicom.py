"""中国联通 provider 离线测试：账号解析、凭据存储、短信登录流程（假客户端）、推送文案。"""

from __future__ import annotations

import os
import sys
import tempfile
import unittest
from datetime import datetime, timedelta, timezone
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from app.core.config import load_core_config  # noqa: E402
from app.providers.base import Account, AccountOutcome  # noqa: E402
from app.providers.unicom import UnicomProvider, formatting  # noqa: E402
from app.providers.unicom.accounts import engine_line, parse_accounts  # noqa: E402
from app.providers.unicom.sms_login import (  # noqa: E402
    CredentialStore,
    UnicomSmsError,
    complete_login,
    refresh_due,
)

BASE_ENV = {"CARRIER_DATA_DIR": "", "TZ": "Asia/Shanghai"}


def _env_patch(extra: dict[str, str]):
    from unittest import mock

    env = dict(BASE_ENV)
    env.update(extra)
    return mock.patch.dict(os.environ, env, clear=True)


class ParseAccountsTests(unittest.TestCase):
    def test_phone_only_is_managed(self):
        accs = parse_accounts("13800138000")
        self.assertEqual(len(accs), 1)
        self.assertEqual(accs[0].mobile, "13800138000")
        self.assertTrue(accs[0].managed)
        self.assertEqual(accs[0].name, "账号1")

    def test_name_prefix_and_literal_newline(self):
        accs = parse_accounts("主号#13800138000\\n13900139000")
        self.assertEqual([(a.index, a.name, a.mobile, a.managed) for a in accs], [
            (1, "主号", "13800138000", True),
            (2, "账号2", "13900139000", True),
        ])

    def test_static_token_forms(self):
        token = "eyJ" + "a" * 30
        accs = parse_accounts(f"{token}\n卡2#13800138000#{token}\necs_token={token}; custId=13900139000")
        self.assertEqual(accs[0].token, token)
        self.assertFalse(accs[0].managed)
        self.assertEqual(accs[0].mobile, "")
        self.assertEqual(accs[1].name, "卡2")
        self.assertEqual(accs[1].mobile, "13800138000")
        self.assertEqual(accs[1].token, token)
        self.assertEqual(accs[2].mobile, "13900139000")
        self.assertEqual(accs[2].token, token)

    def test_password_form_rejected_with_hint(self):
        with self.assertRaises(ValueError) as cm:
            parse_accounts("13800138000:secret123")
        self.assertIn("短信登录", str(cm.exception))
        with self.assertRaises(ValueError):
            parse_accounts("主号#13800138000:secret123")

    def test_garbage_and_empty_rejected(self):
        with self.assertRaises(ValueError):
            parse_accounts("hello world")
        with self.assertRaises(ValueError):
            parse_accounts("   \n  ")

    def test_engine_line(self):
        a = Account(index=1, name="x", mobile="13800138000", managed=True)
        self.assertEqual(engine_line(a, "abc"), "ecs_token=abc; custId=13800138000")
        b = Account(index=2, name="y", managed=True)
        self.assertEqual(engine_line(b, "abc"), "abc")
        self.assertEqual(engine_line(a, ""), "")


class CredentialStoreTests(unittest.TestCase):
    def test_device_is_stable_and_credentials_roundtrip(self):
        with tempfile.TemporaryDirectory() as tmp:
            store = CredentialStore(Path(tmp) / "state" / "unicom.json")
            d1 = store.device("13800138000")
            d2 = store.device("13800138000")
            self.assertEqual(d1, d2)
            self.assertEqual(len(d1["device_id"]), 32)
            self.assertEqual(len(d1["app_id"]), 160)
            self.assertIsNone(store.get("13800138000"))
            store.save("13800138000", {"token_online": "t", "ecs_token": "e"})
            self.assertEqual(store.get("13800138000")["ecs_token"], "e")
            self.assertTrue(store.drop("13800138000"))
            self.assertFalse(store.drop("13800138000"))
            store.save("13800138000", {"token_online": "t"})
            store.delete_account("13800138000")
            self.assertIsNone(store.get("13800138000"))
            # 设备指纹也被删除，下次会重新生成
            self.assertNotEqual(store.device("13800138000")["device_id"], "")
            path = Path(tmp) / "state" / "unicom.json"
            if os.name == "posix":
                self.assertEqual(path.stat().st_mode & 0o777, 0o600)

    def test_corrupt_store_is_empty(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "unicom.json"
            path.write_text("not json", encoding="utf-8")
            store = CredentialStore(path)
            self.assertIsNone(store.get("13800138000"))
            self.assertEqual(store.accounts(), [])


class RefreshDueTests(unittest.TestCase):
    def test_refresh_due(self):
        now = datetime(2026, 12, 27, 12, 0, tzinfo=timezone(timedelta(hours=8)))
        self.assertFalse(refresh_due({"last_refresh_at": now.isoformat()}, 12, now))
        old = (now - timedelta(hours=13)).isoformat()
        self.assertTrue(refresh_due({"last_refresh_at": old}, 12, now))
        self.assertTrue(refresh_due({}, 12, now))
        self.assertFalse(refresh_due({"last_refresh_at": old}, 0, now))
        # 没有 last_refresh_at 时退回 updated_at
        self.assertTrue(refresh_due({"updated_at": old}, 12, now))


class _FakeClient:
    def __init__(self, cred: dict, refresh_result: dict | None = None, refresh_error: Exception | None = None):
        self.cred = cred
        self.refresh_result = refresh_result
        self.refresh_error = refresh_error
        self.calls: list[tuple] = []

    def login(self, mobile, device, sms_code):
        self.calls.append(("login", mobile, device["device_id"], sms_code))
        return dict(self.cred)

    def refresh(self, cred):
        self.calls.append(("refresh", cred.get("mobile")))
        if self.refresh_error:
            raise self.refresh_error
        return dict(self.refresh_result or cred)


class CompleteLoginTests(unittest.TestCase):
    def _store(self, tmp: str) -> CredentialStore:
        return CredentialStore(Path(tmp) / "state" / "unicom.json")

    def test_complete_login_saves_refreshed_cred(self):
        with tempfile.TemporaryDirectory() as tmp:
            store = self._store(tmp)
            client = _FakeClient(
                {"mobile": "13800138000", "token_online": "t1", "ecs_token": "e1"},
                refresh_result={"mobile": "13800138000", "token_online": "t2", "ecs_token": "e2", "last_refresh_at": "x"},
            )
            cred = complete_login(store, client, "13800138000", "123456")
            self.assertEqual(cred["ecs_token"], "e2")
            self.assertEqual(store.get("13800138000")["token_online"], "t2")
            self.assertEqual(client.calls[0][0], "login")
            self.assertEqual(client.calls[1], ("refresh", "13800138000"))

    def test_refresh_failure_keeps_ecs_token(self):
        with tempfile.TemporaryDirectory() as tmp:
            store = self._store(tmp)
            client = _FakeClient(
                {"mobile": "13800138000", "token_online": "t1", "ecs_token": "e1"},
                refresh_error=UnicomSmsError("network"),
            )
            cred = complete_login(store, client, "13800138000", "123456")
            self.assertEqual(cred["ecs_token"], "e1")
            self.assertEqual(cred["last_refresh_at"], "")
            self.assertIsNotNone(store.get("13800138000"))

    def test_refresh_failure_without_ecs_token_raises(self):
        with tempfile.TemporaryDirectory() as tmp:
            store = self._store(tmp)
            client = _FakeClient(
                {"mobile": "13800138000", "token_online": "t1", "ecs_token": ""},
                refresh_error=UnicomSmsError("network"),
            )
            with self.assertRaises(UnicomSmsError):
                complete_login(store, client, "13800138000", "123456")
            self.assertIsNone(store.get("13800138000"))


def _make_provider(tmp: str, **extra: str) -> UnicomProvider:
    with _env_patch({"CARRIER_DATA_DIR": tmp, **extra}):
        provider = UnicomProvider(load_core_config())
        provider.load()
    return provider


class UnicomProviderTests(unittest.TestCase):
    def test_run_without_login_marks_need_login(self):
        with tempfile.TemporaryDirectory() as tmp:
            provider = _make_provider(tmp, UNICOM_ACCOUNTS="13800138000")
            outcomes, notes = provider.run(lambda _m: None)
            self.assertEqual(len(outcomes), 1)
            self.assertEqual(outcomes[0].res["status"], "need_login")
            self.assertEqual(notes, [])

    def test_book_accounts_merged_with_env(self):
        with tempfile.TemporaryDirectory() as tmp:
            provider = _make_provider(tmp, UNICOM_ACCOUNTS="13800138000")
            provider.book.add("unicom", "13900139000", "副卡")
            provider.book.add("unicom", "13800138000", "已在env")
            accs = provider.accounts
            self.assertEqual([a.mobile for a in accs], ["13800138000", "13900139000"])
            self.assertEqual(accs[1].name, "副卡")
            rows = provider.web_accounts()
            self.assertEqual([r["source"] for r in rows], ["env", "web"])
            self.assertFalse(any(r["logged_in"] for r in rows))

    def test_web_validation_and_dispatch(self):
        with tempfile.TemporaryDirectory() as tmp:
            provider = _make_provider(tmp, UNICOM_ACCOUNTS="13800138000")
            self.assertFalse(provider.web_send_sms("12345")["ok"])
            self.assertIn("请先获取短信验证码", provider.web_login("13800138000", "123456")["message"])
            self.assertFalse(provider.web_captcha("13800138000", "", "", "")["ok"])
            self.assertFalse(provider.web_remove_account("13800138000")["ok"])  # 写在 env 里不能删
            r = provider.web_remove_account("13900139000")
            self.assertFalse(r["ok"])

    def test_refresh_all_without_credentials(self):
        with tempfile.TemporaryDirectory() as tmp:
            provider = _make_provider(tmp, UNICOM_ACCOUNTS="13800138000")
            lines = provider.refresh_all(lambda _m: None)
            self.assertEqual(len(lines), 1)
            self.assertIn("尚未短信登录", lines[0])


class FormattingTests(unittest.TestCase):
    def _make_outcome(self, status: str, **res_extra) -> AccountOutcome:
        res = {"status": status, "streak": 3, "tasksDone": 5, "signGain": 0.1, "taskGain": 0.01,
               "coupon": 4.86, "points": 741, "msg": ""}
        res.update(res_extra)
        return AccountOutcome(
            account=Account(index=1, name="主号", mobile="13800138000", managed=True),
            res=res,
            logs=["签到区-话费红包: 本次运行增加 0.11元", "已注入 ecs_token（跳过）", "归属地: 北京"],
        )

    def test_account_summary(self):
        s = formatting.account_summary(self._make_outcome("ok").res)
        self.assertIn("签到成功", s)
        self.assertIn("连签 3 天", s)
        self.assertIn("本次 +0.11 元", s)
        self.assertIn("积分 741", s)
        s2 = formatting.account_summary(self._make_outcome("need_login", msg="token 失效").res)
        self.assertIn("需短信登录", s2)
        self.assertIn("原因：token 失效", s2)

    def test_build_account_content_filters_noise_and_adds_hint(self):
        out = self._make_outcome("ok")
        text = formatting.build_account_content(out, "2026-12-27 08:45")
        self.assertIn("中国联通 · 每日任务  2026-12-27 08:45", text)
        self.assertIn("账号1 · 主号  138****8000", text)
        self.assertIn("话费红包", text)
        self.assertNotIn("已注入 ecs_token", text)
        self.assertNotIn("归属地", text)
        dead = formatting.build_account_content(self._make_outcome("need_login", msg="失效"), "t")
        self.assertIn("管理页面", dead)

    def test_summary_and_title(self):
        outs = [self._make_outcome("ok"), self._make_outcome("need_login", msg="失效")]
        title, content = formatting.build_summary_content(outs, "2026-12-27 08:45", "1.2.0")
        self.assertEqual(title, "中国联通 v1.2.0 每日任务 1/2 - pushplus(推送加)")
        self.assertIn("正常 1/2", content)
        self.assertIn("━━━ 账号1 · 主号  138****8000 ━━━", content)
        self.assertEqual(
            formatting.account_title(outs[0].account, "1.2.0"),
            "中国联通 v1.2.0 账号1 - pushplus(推送加)",
        )


if __name__ == "__main__":
    unittest.main()
