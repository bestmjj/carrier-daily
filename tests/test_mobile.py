"""中国移动（wx.10086.cn 网页渠道）离线测试：加解密、凭据存储、签到流程（假会话）、provider。"""

from __future__ import annotations

import os
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from app.core.config import load_core_config  # noqa: E402
from app.providers.base import Account, AccountOutcome  # noqa: E402
from app.providers.mobile import MobileProvider, formatting  # noqa: E402
from app.providers.mobile.sms_login import (
    WECHAT_UA,  # noqa: E402
    MobileCredentialStore,
    MobileSmsError,
    MobileSmsLogin,
    MobileWebCheckin,
    _follow,
    _identity,
    _url,
    decrypt,
    encrypt,
)

ENV_BASE = {"CARRIER_DATA_DIR": "", "TZ": "Asia/Shanghai"}


class _FakeResp:
    def __init__(self, status_code: int = 200, payload=None, text: str = "", headers=None):
        self.status_code = status_code
        self._payload = payload
        self.text = text
        self.headers = headers or {}

    def json(self):
        if self._payload is None:
            raise ValueError("no json")
        return self._payload


class _FakeCookies:
    def __init__(self):
        self.store: dict[str, str] = {}

    def set(self, name, value, **_kw):
        self.store[name] = value

    def get_dict(self):
        return dict(self.store)


class _FakeSession:
    def __init__(self, post_fn=None, get_fn=None):
        self.headers: dict[str, str] = {}
        self.cookies = _FakeCookies()
        self._post_fn = post_fn
        self._get_fn = get_fn
        self.calls: list[str] = []
        self.closed = False

    def post(self, url, **kw):
        self.calls.append(url)
        return self._post_fn(url, kw)

    def get(self, url, **kw):
        self.calls.append(url)
        return self._get_fn(url, kw)

    def close(self):
        self.closed = True


class CryptoAndStoreTests(unittest.TestCase):
    def test_encrypt_decrypt_roundtrip(self):
        ct = encrypt("13800138000")
        self.assertEqual(ct, encrypt("13800138000"))
        self.assertEqual(len(ct), 32)
        self.assertEqual(ct, ct.upper())
        self.assertEqual(decrypt(ct), "13800138000")
        self.assertEqual(decrypt(encrypt("123456")), "123456")

    def test_credential_store_roundtrip(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "state" / "mobile.json"
            store = MobileCredentialStore(path)
            self.assertIsNone(store.get("13800138000"))
            store.save("13800138000", {"cookies": {"QWHD_SESSION_TOKEN": "x"}, "saved_at": "2026-12-27T09:00:00+08:00"})
            self.assertEqual(store.get("13800138000")["cookies"]["QWHD_SESSION_TOKEN"], "x")
            self.assertEqual(store.accounts(), ["13800138000"])
            self.assertTrue(store.delete("13800138000"))
            self.assertFalse(store.delete("13800138000"))
            path.write_text("broken", encoding="utf-8")
            self.assertIsNone(store.get("13800138000"))

    def test_identity_checks(self):
        good = {"mobile": "13800138000", "channel": "wechat"}
        self.assertEqual(_identity(good, "13800138000"), good)
        with self.assertRaises(MobileSmsError) as cm:
            _identity({"mobile": "13900139000", "channel": "wechat"}, "13800138000")
        self.assertEqual(cm.exception.code, "ACCOUNT_MISMATCH")
        with self.assertRaises(MobileSmsError) as cm:
            _identity({"mobile": "13800138000", "channel": "app"}, "13800138000")
        self.assertEqual(cm.exception.code, "CHANNEL_MISMATCH")
        # 昵称脱敏形式也认可
        self.assertEqual(_identity({"nickName": "138****8000", "channel": "wechat"}, "13800138000")["channel"], "wechat")
        with self.assertRaises(MobileSmsError):
            _identity("oops", "13800138000")


class SmsLoginFlowTests(unittest.TestCase):
    def test_login_validation_before_network(self):
        sms = MobileSmsLogin()
        with self.assertRaises(MobileSmsError) as cm:
            sms.login("13800138000", "12ab")
        self.assertEqual(cm.exception.code, "SMS_INVALID")
        with self.assertRaises(MobileSmsError) as cm:
            sms.login("13800138000", "123456")
        self.assertEqual(cm.exception.code, "SMS_EXPIRED")

    def test_send_sms_cooldown(self):
        def post_fn(url, kw):  # pragma: no cover - 不会被调用
            raise AssertionError("冷却期内不应发请求")

        sms = MobileSmsLogin(session_factory=lambda: _FakeSession(post_fn=post_fn), clock=lambda: 100.0)
        sms.flows["13800138000"] = {"client": _FakeSession(post_fn=post_fn), "sent_at": 100.0}
        with self.assertRaises(MobileSmsError) as cm:
            sms.send_sms("13800138000")
        self.assertEqual(cm.exception.code, "SMS_COOLDOWN")
        self.assertEqual(cm.exception.retry_after, 60)

    def test_begin_detects_login_page_change(self):
        def get_fn(url, kw):
            return _FakeResp(200, text="<html>nothing here</html>")

        sms = MobileSmsLogin(session_factory=lambda: _FakeSession(get_fn=get_fn))
        with self.assertRaises(MobileSmsError) as cm:
            sms.send_sms("13800138000")
        self.assertEqual(cm.exception.code, "LOGIN_ENTRY")

    def test_begin_rejects_foreign_redirect_host(self):
        def get_fn(url, kw):
            return _FakeResp(
                200,
                text='<script>var csrf = "abc"; var reqTmp = "xyz";</script>',
            )

        sms = MobileSmsLogin(session_factory=lambda: _FakeSession(get_fn=get_fn))
        # 构造 redirectUrl 指向非 wx.10086.cn 的登录页（_follow 后会校验域名）
        with mock.patch(
            "app.providers.mobile.sms_login._follow",
            return_value=(_FakeResp(200, text='csrf = "a"; reqTmp = "b";'), "https://wx.10086.cn/qwhdsso/login?redirectSource=SSO_YQS&redirectUrl=https%3A%2F%2Fevil.example%2Fx&bindSource=B1"),
        ):
            with self.assertRaises(MobileSmsError) as cm:
                sms._begin("13800138000")
            self.assertEqual(cm.exception.code, "LOGIN_ENTRY")


    def test_redirect_host_validation_reports_host(self):
        with self.assertRaises(MobileSmsError) as cm:
            _url("https://h5.example.com/landing")
        self.assertEqual(cm.exception.code, "LOGIN_ENTRY")
        self.assertIn("h5.example.com", str(cm.exception))
        with self.assertRaises(MobileSmsError) as cm:
            _url("https://open.weixin.qq.com/connect/oauth2/authorize?appid=x")
        self.assertEqual(cm.exception.code, "WECHAT_AUTH_REQUIRED")
        self.assertEqual(_url("https://wx.10086.cn/qwhdsso/redirect?sid=1"), "https://wx.10086.cn/qwhdsso/redirect?sid=1")
        # 官方其他业务子域（如活动落地页 h.app.coc.10086.cn）放行
        self.assertEqual(_url("https://h.app.coc.10086.cn/xh5/index"), "https://h.app.coc.10086.cn/xh5/index")
        for bad in ("https://evil10086.cn/x", "https://10086.cn.evil.com/x", "http://h.app.coc.10086.cn/x", "https://u:p@wx.10086.cn/x"):
            with self.assertRaises(MobileSmsError) as cm:
                _url(bad)
            self.assertEqual(cm.exception.code, "LOGIN_ENTRY", bad)

    def test_follow_wechat_oauth_sms_fallback(self):
        from urllib.parse import quote

        oauth = "https://open.weixin.qq.com/connect/oauth2/authorize?appid=wx&redirect_uri=" + quote(
            "https://wx.10086.cn/website/bind/bindAccount/new?redirectSource=SSO_YQS", safe=""
        ) + "&response_type=code"

        def get_fn(url, kw):
            if "/qwhdsso/login" in url:
                return _FakeResp(302, headers={"Location": oauth})
            if url.startswith("https://wx.10086.cn/website/bind/bindAccount/new"):
                return _FakeResp(200, text="<html>bind</html>")
            raise AssertionError("unexpected " + url)

        client = _FakeSession(get_fn=get_fn)
        resp, final = _follow(client, "https://wx.10086.cn/qwhdsso/login?dlwmh=true", sms_fallback=True)
        self.assertEqual(resp.status_code, 200)
        self.assertTrue(final.startswith("https://wx.10086.cn/website/bind/bindAccount/new"))
        # 非 wechat 渠道不跟随微信授权跳转
        with self.assertRaises(MobileSmsError) as cm:
            _follow(_FakeSession(get_fn=get_fn), "https://wx.10086.cn/qwhdsso/login?dlwmh=true")
        self.assertEqual(cm.exception.code, "WECHAT_AUTH_REQUIRED")


    def test_wechat_channel_login_end_to_end(self):
        """默认（微信）渠道：微信 UA 进登录页 → 微信 OAuth 回退到绑号页 → 短信登录 → user/info 渠道 wechat。"""
        from urllib.parse import quote

        mobile = "18300009585"
        bind_uri = (
            "https://wx.10086.cn/website/bind/bindAccount/new?redirectSource=SSO_YQS&bindSource=A1021010101"
            "&redirectUrl=" + quote("https://wx.10086.cn/qwhdsso/redirect?sid=abc", safe="")
        )
        oauth = "https://open.weixin.qq.com/connect/oauth2/authorize?appid=wx43a850f87498127d&redirect_uri=" + quote(bind_uri, safe="")
        seen: dict[str, str] = {}
        state = {"client": None}

        def ua() -> str:
            return str(state["client"].headers.get("User-Agent", ""))

        def get_fn(url, kw):
            if "/qwhdsso/login" in url:
                self.assertIn("MicroMessenger", ua())
                return _FakeResp(302, headers={"Location": bind_uri})
            if url.startswith("https://wx.10086.cn/website/bind/bindAccount/new"):
                if "MicroMessenger" in ua():
                    seen["bind_ua_wechat"] = ua()
                    return _FakeResp(302, headers={"Location": oauth})
                seen["bind_ua_plain"] = ua()
                return _FakeResp(200, text='<script>var csrf = "C1"; var reqTmp = "R1";</script>')
            if url.startswith("https://wx.10086.cn/qwhdsso/redirect"):
                self.assertIn("MicroMessenger", ua())
                self.assertEqual(kw["allow_redirects"], False)
                return _FakeResp(302, headers={"Location": "https://h.app.coc.10086.cn/activity/zx/transit/landing"})
            if url.startswith("https://h.app.coc.10086.cn/"):
                self.assertIn("MicroMessenger", ua())
                return _FakeResp(200, text="<html>h5</html>")
            raise AssertionError("unexpected GET " + url)

        def post_fn(url, kw):
            if url.endswith("/website/bind/sendMsg"):
                self.assertEqual(kw["headers"].get("csrf-token"), "C1")
                self.assertEqual(kw["data"]["telephone"], encrypt(mobile))
                return _FakeResp(200, payload={"status": "0"})
            if url.endswith("/website/bind/bindAccount/new"):
                self.assertEqual(kw["json"]["pwdType"], "02")
                self.assertEqual(kw["json"]["bindSource"], "A1021010101")
                self.assertEqual(kw["json"]["sourcePage"], "WMH_登录")
                return _FakeResp(200, payload={"status": "0"})
            if url.endswith("/website/api/singleAuth"):
                # 官方页面脚本 singleAuth 只带 reqTmp 头
                self.assertEqual(kw["headers"], {"reqTmp": "R1"})
                self.assertEqual(kw["params"], {"redirectSource": "SSO_YQS",
                                                "redirectUrl": "https://wx.10086.cn/qwhdsso/redirect?sid=abc"})
                return _FakeResp(200, text='"TOKEN123"')
            if url.endswith("/api/mark/user/info"):
                self.assertIn("MicroMessenger", ua())
                state["client"].cookies.store["QWHD_SESSION_TOKEN"] = "session"
                return _FakeResp(200, payload={"code": "SUCCESS", "data": {"mobile": mobile, "channel": "wechat"}})
            raise AssertionError("unexpected POST " + url)

        def factory():
            client = _FakeSession(post_fn=post_fn, get_fn=get_fn)
            state["client"] = client
            return client

        sms = MobileSmsLogin(session_factory=factory, clock=lambda: 100.0)
        self.assertIn("MicroMessenger", WECHAT_UA)
        sms.send_sms(mobile)
        self.assertIn("bind_ua_wechat", seen)  # 微信 UA 先被 302 到微信 OAuth
        cred = sms.login(mobile, "886544")
        self.assertEqual(cred["cookies"], {"QWHD_SESSION_TOKEN": "session"})
        self.assertEqual(cred["channel"], "wechat")
        self.assertIn("bind_ua_plain", seen)  # 回退后以普通浏览器 UA 打开绑号页
        self.assertNotIn("MicroMessenger", seen["bind_ua_plain"])

    def test_login_app_only_code_30011_is_rejected(self):
        mobile = "18300009585"
        bind_url = (
            "https://wx.10086.cn/website/bind/bindAccount/new?redirectSource=SSO_YQS&bindSource=A1021010101"
            "&redirectUrl=https%3A%2F%2Fwx.10086.cn%2Fqwhdsso%2Fredirect%3Fsid%3Dabc"
        )
        followed: list[str] = []

        def get_fn(url, kw):
            if "/qwhdsso/login" in url:
                return _FakeResp(302, headers={"Location": bind_url})
            if url.startswith("https://wx.10086.cn/website/bind/bindAccount/new"):
                return _FakeResp(200, text='csrf = "C1"; reqTmp = "R1";')
            followed.append(url)
            raise AssertionError(url)

        def post_fn(url, kw):
            if url.endswith("/website/bind/sendMsg"):
                return _FakeResp(200, payload={"status": "0"})
            if url.endswith("/website/bind/bindAccount/new"):
                return _FakeResp(200, payload={"status": "0"})
            if url.endswith("/website/api/singleAuth"):
                return _FakeResp(200, text="30011")
            raise AssertionError(url)

        sms = MobileSmsLogin(session_factory=lambda: _FakeSession(post_fn=post_fn, get_fn=get_fn), clock=lambda: 100.0)
        sms.send_sms(mobile)
        with self.assertRaises(MobileSmsError) as cm:
            sms.login(mobile, "123456")
        self.assertEqual(cm.exception.code, "APP_ONLY")
        self.assertIn("30011", str(cm.exception))
        self.assertEqual(followed, [])  # 不会拿 30011 当 wmhToken 去跳转

    def test_login_tolerates_wechat_oauth_landing_redirect(self):
        from urllib.parse import quote

        mobile = "18300009585"
        bind_url = (
            "https://wx.10086.cn/website/bind/bindAccount/new?redirectSource=SSO_YQS&bindSource=B1&redirectUrl="
            + quote("https://wx.10086.cn/qwhdsso/redirect?sid=abc", safe="")
        )
        oauth = "https://open.weixin.qq.com/connect/oauth2/authorize?appid=wx&redirect_uri=" + quote(
            "https://wx.10086.cn/qwhdmark/landing", safe=""
        )
        calls: list[str] = []
        state = {"client": None}

        def get_fn(url, kw):
            calls.append("GET " + url)
            if "/qwhdsso/login" in url:
                return _FakeResp(302, headers={"Location": bind_url})
            if url.startswith("https://wx.10086.cn/website/bind/bindAccount/new"):
                return _FakeResp(200, text='<script>var csrf = "C1"; var reqTmp = "R1";</script>')
            if url.startswith("https://wx.10086.cn/qwhdsso/redirect"):
                return _FakeResp(302, headers={"Location": oauth})
            raise AssertionError("unexpected GET " + url)

        def post_fn(url, kw):
            calls.append("POST " + url)
            if url.endswith("/website/bind/sendMsg"):
                return _FakeResp(200, payload={"status": "0"})
            if url.endswith("/website/bind/bindAccount/new"):
                self.assertEqual(kw["json"]["pwdType"], "02")
                self.assertEqual(kw["json"]["telephone"], encrypt(mobile))
                return _FakeResp(200, payload={"status": "0"})
            if url.endswith("/website/api/singleAuth"):
                self.assertEqual(kw["params"]["redirectSource"], "SSO_YQS")
                return _FakeResp(200, text='"TOKEN123"')
            if url.endswith("/api/mark/user/info"):
                state["client"].cookies.store["QWHD_SESSION_TOKEN"] = "session"
                return _FakeResp(200, payload={"code": "SUCCESS", "data": {"mobile": mobile, "channel": "wechat"}})
            raise AssertionError("unexpected POST " + url)

        def factory():
            client = _FakeSession(post_fn=post_fn, get_fn=get_fn)
            state["client"] = client
            return client

        sms = MobileSmsLogin(session_factory=factory, clock=lambda: 100.0)
        sms.send_sms(mobile)
        cred = sms.login(mobile, "886544")
        self.assertEqual(cred["cookies"], {"QWHD_SESSION_TOKEN": "session"})
        self.assertEqual(cred["mobile"], mobile)
        self.assertNotIn(mobile, sms.flows)
        self.assertTrue(any("/website/api/singleAuth" in c for c in calls))

    def test_login_reports_unexpected_landing_host(self):
        mobile = "18300009585"
        bind_url = (
            "https://wx.10086.cn/website/bind/bindAccount/new?redirectSource=SSO_YQS&bindSource=B1&redirectUrl="
            + "https%3A%2F%2Fwx.10086.cn%2Fqwhdsso%2Fredirect%3Fsid%3Dabc"
        )

        def get_fn(url, kw):
            if "/qwhdsso/login" in url:
                return _FakeResp(302, headers={"Location": bind_url})
            if url.startswith("https://wx.10086.cn/website/bind/bindAccount/new"):
                return _FakeResp(200, text='csrf = "C1"; reqTmp = "R1";')
            if url.startswith("https://wx.10086.cn/qwhdsso/redirect"):
                return _FakeResp(302, headers={"Location": "https://wap.example.com/odd"})
            raise AssertionError(url)

        def post_fn(url, kw):
            if url.endswith("/website/bind/sendMsg"):
                return _FakeResp(200, payload={"status": "0"})
            if url.endswith("/website/bind/bindAccount/new"):
                return _FakeResp(200, payload={"status": "0"})
            if url.endswith("/website/api/singleAuth"):
                return _FakeResp(200, text="TOKEN")
            if url.endswith("/api/mark/user/info"):
                return _FakeResp(200, payload={"code": "GOTO_LOGIN", "data": {}})
            raise AssertionError(url)

        sms = MobileSmsLogin(session_factory=lambda: _FakeSession(post_fn=post_fn, get_fn=get_fn), clock=lambda: 100.0)
        sms.send_sms(mobile)
        with self.assertRaises(MobileSmsError) as cm:
            sms.login(mobile, "123456")
        # 非官方域名不跟随；以 user/info 核对结果为准，并把跳转异常一起说明
        self.assertEqual(cm.exception.code, "ACTIVITY_LOGIN_REQUIRED")
        self.assertIn("进入活动页跳转异常", str(cm.exception))
        self.assertIn("wap.example.com", str(cm.exception))
        self.assertIn("活动会话未取得", str(cm.exception))

    def test_login_follows_mobile_official_coc_landing(self):
        from urllib.parse import quote

        mobile = "18300009585"
        bind_url = (
            "https://wx.10086.cn/website/bind/bindAccount/new?redirectSource=SSO_YQS&bindSource=B1&redirectUrl="
            + quote("https://wx.10086.cn/qwhdsso/redirect?sid=abc", safe="")
        )
        calls: list[str] = []
        state = {"client": None}

        def get_fn(url, kw):
            calls.append("GET " + url)
            if "/qwhdsso/login" in url:
                return _FakeResp(302, headers={"Location": bind_url})
            if url.startswith("https://wx.10086.cn/website/bind/bindAccount/new"):
                return _FakeResp(200, text='<script>var csrf = "C1"; var reqTmp = "R1";</script>')
            if url.startswith("https://wx.10086.cn/qwhdsso/redirect"):
                return _FakeResp(302, headers={"Location": "https://h.app.coc.10086.cn/xh5/index?sid=abc"})
            if url.startswith("https://h.app.coc.10086.cn/"):
                self.assertEqual(kw["allow_redirects"], False)
                return _FakeResp(200, text="<html>h5</html>", headers={"Set-Cookie": "H5=1"})
            raise AssertionError("unexpected GET " + url)

        def post_fn(url, kw):
            calls.append("POST " + url)
            if url.endswith("/website/bind/sendMsg"):
                return _FakeResp(200, payload={"status": "0"})
            if url.endswith("/website/bind/bindAccount/new"):
                return _FakeResp(200, payload={"status": "0"})
            if url.endswith("/website/api/singleAuth"):
                return _FakeResp(200, text='"TOKEN123"')
            if url.endswith("/api/mark/user/info"):
                state["client"].cookies.store["QWHD_SESSION_TOKEN"] = "session"
                return _FakeResp(200, payload={"code": "SUCCESS", "data": {"mobile": mobile, "channel": "wechat"}})
            raise AssertionError("unexpected POST " + url)

        def factory():
            client = _FakeSession(post_fn=post_fn, get_fn=get_fn)
            state["client"] = client
            return client

        sms = MobileSmsLogin(session_factory=factory, clock=lambda: 100.0)
        sms.send_sms(mobile)
        cred = sms.login(mobile, "886544")
        self.assertEqual(cred["cookies"], {"QWHD_SESSION_TOKEN": "session"})
        self.assertTrue(any("h.app.coc.10086.cn" in c for c in calls), calls)

    def test_login_wechat_redirect_not_saved_when_session_missing(self):
        from urllib.parse import quote

        mobile = "18300009585"
        bind_url = (
            "https://wx.10086.cn/website/bind/bindAccount/new?redirectSource=SSO_YQS&bindSource=B1&redirectUrl="
            + quote("https://wx.10086.cn/qwhdsso/redirect?sid=abc", safe="")
        )
        oauth = "https://open.weixin.qq.com/connect/oauth2/authorize?appid=wx&redirect_uri=" + quote(
            "https://wx.10086.cn/qwhdmark/landing", safe=""
        )

        def get_fn(url, kw):
            if "/qwhdsso/login" in url:
                return _FakeResp(302, headers={"Location": bind_url})
            if url.startswith("https://wx.10086.cn/website/bind/bindAccount/new"):
                return _FakeResp(200, text='csrf = "C1"; reqTmp = "R1";')
            if url.startswith("https://wx.10086.cn/qwhdsso/redirect"):
                return _FakeResp(302, headers={"Location": oauth})
            raise AssertionError(url)

        def post_fn(url, kw):
            if url.endswith("/website/bind/sendMsg"):
                return _FakeResp(200, payload={"status": "0"})
            if url.endswith("/website/bind/bindAccount/new"):
                return _FakeResp(200, payload={"status": "0"})
            if url.endswith("/website/api/singleAuth"):
                return _FakeResp(200, text="TOKEN")
            if url.endswith("/api/mark/user/info"):
                return _FakeResp(200, payload={"code": "GOTO_LOGIN", "data": {}})
            raise AssertionError(url)

        sms = MobileSmsLogin(session_factory=lambda: _FakeSession(post_fn=post_fn, get_fn=get_fn), clock=lambda: 100.0)
        sms.send_sms(mobile)
        with self.assertRaises(MobileSmsError) as cm:
            sms.login(mobile, "123456")
        self.assertEqual(cm.exception.code, "ACTIVITY_LOGIN_REQUIRED")
        self.assertIn("open.weixin.qq.com", str(cm.exception))


class WebCheckinTests(unittest.TestCase):
    def _make(self, info=None, progress_seq=None, mark_code="SUCCESS"):
        counter = {"prize": 0, "mark": 0}
        progress_seq = list(progress_seq or [])

        def post_fn(url, kw):
            if url.endswith("user/info"):
                return _FakeResp(200, payload={"code": "SUCCESS", "data": info or {"mobile": "13800138000", "channel": "wechat"}})
            if url.endswith("info/prizeInfo"):
                idx = min(counter["prize"], len(progress_seq) - 1)
                counter["prize"] += 1
                return _FakeResp(200, payload={"code": "SUCCESS", "data": progress_seq[idx]})
            if url.endswith("do/mark"):
                counter["mark"] += 1
                return _FakeResp(200, payload={"code": mark_code, "data": {}, "status": mark_code})
            raise AssertionError("unexpected url " + url)

        self.counter = counter
        checkin = MobileWebCheckin(session_factory=lambda: _FakeSession(post_fn=post_fn))
        return checkin

    def test_already_signed(self):
        before = {"todayMarked": True, "markedTimes": 3, "totalMarkTimes": 7, "prizes": [{"name": "1元话费券", "status": "已领取"}]}
        checkin = self._make(progress_seq=[before])
        state = checkin.signin({"QWHD_SESSION_TOKEN": "x"}, "13800138000")
        self.assertEqual(state["result"], "already")
        self.assertEqual(state["marked_times"], 3)
        self.assertEqual(self.counter["mark"], 0)
        self.assertEqual(state["prizes"], [{"name": "1元话费券", "status": "已领取"}])

    def test_signin_success_verifies_progress(self):
        before = {"todayMarked": False, "markedTimes": 2, "totalMarkTimes": 7, "prizes": []}
        after = {"todayMarked": True, "markedTimes": 3, "totalMarkTimes": 7, "prizes": []}
        checkin = self._make(progress_seq=[before, after])
        state = checkin.signin({"QWHD_SESSION_TOKEN": "x"}, "13800138000")
        self.assertEqual(state["result"], "ok")
        self.assertEqual(state["marked_times"], 3)
        self.assertEqual(self.counter["mark"], 1)

    def test_signin_result_uncertain_never_resubmits(self):
        before = {"todayMarked": False, "markedTimes": 2, "totalMarkTimes": 7, "prizes": []}
        checkin = self._make(progress_seq=[before, before])
        with self.assertRaises(MobileSmsError) as cm:
            checkin.signin({"QWHD_SESSION_TOKEN": "x"}, "13800138000")
        self.assertEqual(cm.exception.code, "RESULT_UNCERTAIN")
        self.assertEqual(self.counter["mark"], 1)

    def test_goto_login_means_relogin(self):
        def post_fn(url, kw):
            return _FakeResp(200, payload={"code": "GOTO_LOGIN"})

        checkin = MobileWebCheckin(session_factory=lambda: _FakeSession(post_fn=post_fn))
        with self.assertRaises(MobileSmsError) as cm:
            checkin.signin({"QWHD_SESSION_TOKEN": "x"}, "13800138000")
        self.assertEqual(cm.exception.code, "ACTIVITY_LOGIN_REQUIRED")

    def test_wrong_account_channel_detected(self):
        checkin = self._make(info={"mobile": "13800138000", "channel": "other"})
        with self.assertRaises(MobileSmsError) as cm:
            checkin.status({"QWHD_SESSION_TOKEN": "x"}, "13800138000")
        self.assertEqual(cm.exception.code, "CHANNEL_MISMATCH")

    def test_cycle_complete_treated_as_already(self):
        done = {"todayMarked": False, "markedTimes": 7, "totalMarkTimes": 7, "prizes": []}
        checkin = self._make(progress_seq=[done])
        state = checkin.signin({"QWHD_SESSION_TOKEN": "x"}, "13800138000")
        self.assertEqual(state["result"], "already")
        self.assertTrue(state["cycle_complete"])
        self.assertEqual(self.counter["mark"], 0)


def _make_provider(tmp: str, **extra: str) -> MobileProvider:
    env = dict(ENV_BASE)
    env.update({"CARRIER_DATA_DIR": tmp, **extra})
    with mock.patch.dict(os.environ, env, clear=True):
        provider = MobileProvider(load_core_config())
        provider.load()
    return provider


class MobileProviderTests(unittest.TestCase):
    def test_run_without_login_marks_need_login(self):
        with tempfile.TemporaryDirectory() as tmp:
            p = _make_provider(tmp, MOBILE_ACCOUNTS="13800138000")
            outcomes, notes = p.run(lambda _m: None)
            self.assertEqual(len(outcomes), 1)
            self.assertEqual(outcomes[0].res["status"], "need_login")
            self.assertEqual(notes, [])

    def test_env_accounts_reject_bad_value(self):
        with tempfile.TemporaryDirectory() as tmp:
            with self.assertRaises(ValueError):
                _make_provider(tmp, MOBILE_ACCOUNTS="13800138000,abc")

    def test_accounts_merge_and_sources(self):
        with tempfile.TemporaryDirectory() as tmp:
            p = _make_provider(tmp, MOBILE_ACCOUNTS="13800138000")
            p.book.add("mobile", "13900139000", "副卡")
            p.book.add("mobile", "13800138000", "忽略")
            accs = p.accounts
            self.assertEqual([(a.index, a.mobile, a.name) for a in accs], [
                (1, "13800138000", "账号1"),
                (2, "13900139000", "副卡"),
            ])
            rows = p.web_accounts()
            self.assertEqual([r["source"] for r in rows], ["env", "web"])
            self.assertFalse(any(r["logged_in"] for r in rows))

    def test_run_ok_and_already(self):
        with tempfile.TemporaryDirectory() as tmp:
            p = _make_provider(tmp, MOBILE_ACCOUNTS="13800138000")
            p.store.save("13800138000", {"cookies": {"QWHD_SESSION_TOKEN": "x"}, "saved_at": "t"})
            with mock.patch.object(p.checkin, "signin", return_value={
                "result": "ok", "today_signed": True, "marked_times": 3, "total_times": 7,
                "cycle_complete": False, "prizes": [],
            }):
                outcomes, _ = p.run(lambda _m: None)
            self.assertEqual(outcomes[0].res["status"], "ok")
            self.assertEqual(outcomes[0].res["markedTimes"], 3)
            with mock.patch.object(p.checkin, "signin", side_effect=MobileSmsError("会话失效", "ACTIVITY_LOGIN_REQUIRED")):
                outcomes, _ = p.run(lambda _m: None)
            self.assertEqual(outcomes[0].res["status"], "need_login")

    def test_web_validation(self):
        with tempfile.TemporaryDirectory() as tmp:
            p = _make_provider(tmp, MOBILE_ACCOUNTS="13800138000")
            self.assertFalse(p.web_send_sms("123")["ok"])
            r = p.web_login("13800138000", "123")
            self.assertFalse(r["ok"])
            self.assertIn("6 位", r["message"])
            self.assertFalse(p.web_remove_account("13800138000")["ok"])  # env 里的不能删
            self.assertFalse(p.web_remove_account("13900139000")["ok"])
            self.assertEqual(p.cli_login("abc"), 2)

    def test_refresh_all(self):
        with tempfile.TemporaryDirectory() as tmp:
            p = _make_provider(tmp, MOBILE_ACCOUNTS="13800138000,13900139000")
            p.store.save("13800138000", {"cookies": {"QWHD_SESSION_TOKEN": "x"}, "saved_at": "t"})
            with mock.patch.object(p.checkin, "status", return_value={
                "today_signed": True, "marked_times": 3, "total_times": 7, "cycle_complete": False, "prizes": [],
            }):
                lines = p.refresh_all(lambda _m: None)
            self.assertEqual(len(lines), 2)
            self.assertIn("会话有效", lines[0])
            self.assertIn("尚未短信登录", lines[1])


class MobileFormattingTests(unittest.TestCase):
    def test_account_and_summary(self):
        acc = Account(index=1, name="主卡", mobile="13800138000", managed=True)
        o = AccountOutcome(account=acc, res={
            "status": "ok", "markedTimes": 3, "totalMarkTimes": 7, "prizes": [{"name": "1元话费券", "status": "待领取"}],
        }, logs=["今日签到成功"])
        s = formatting.account_summary(o.res)
        self.assertIn("签到成功", s)
        self.assertIn("本周期 3/7 次", s)
        text = formatting.build_account_content(o, "2026-12-27 08:45")
        self.assertIn("中国移动 · 每日签到  2026-12-27 08:45", text)
        self.assertIn("账号1 · 主卡  138****8000", text)
        self.assertIn("1元话费券（待领取）", text)
        self.assertEqual(formatting.account_title(acc, "1.2.0"), "中国移动 v1.2.0 账号1 - pushplus(推送加)")

        need = AccountOutcome(account=acc, res={"status": "need_login", "msg": "会话失效"})
        title, content = formatting.build_summary_content([o, need], "2026-12-27 08:45", "1.2.0")
        self.assertEqual(title, "中国移动 v1.2.0 每日任务 1/2 - pushplus(推送加)")
        self.assertIn("原因：会话失效", content)
        self.assertIn("管理页面", content)


if __name__ == "__main__":
    unittest.main()
