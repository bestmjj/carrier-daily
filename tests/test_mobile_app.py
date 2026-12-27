"""中国移动 APP 身份离线测试：登录协议信封、滑块流程、续期、mark31 签到、provider / 网页动作。"""

from __future__ import annotations

import json
import os
import sys
import tempfile
import threading
import unittest
import urllib.error
import urllib.request
from datetime import datetime, timedelta, timezone
from pathlib import Path
from unittest import mock

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from app.core.config import load_core_config  # noqa: E402
from app.core.webapp import WebContext, make_server  # noqa: E402
from app.providers.base import Account, CarrierProvider  # noqa: E402
from app.providers.mobile import MobileProvider, formatting  # noqa: E402
from app.providers.mobile.app_checkin import ENTRY, MobileAppCheckin  # noqa: E402
from app.providers.mobile.app_login import (  # noqa: E402
    INIT_PATH,
    IV,
    IV_14,
    LOGIN_CAPTCHA_APP_ID,
    REQUEST_KEY,
    REQUEST_KEY_14,
    RESPONSE_KEY_14,
    SLIDER_REQUIRED_CODE,
    AppLoginError,
    AppLoginSession,
    MobileAppLogin,
    aes_decrypt,
    aes_encrypt,
    client_id,
    encrypt_phone,
    md5,
    wire_request,
)
from app.providers.mobile.sms_login import MobileSmsError  # noqa: E402

_CN = timezone(timedelta(hours=8))
CRED = {
    "cookie": "JSESSIONID=abc123; UID=u999; ticketID=NingBo",
    "phone": "13800138000",
    "profile": {"provinceCode": "280", "cityCode": "280", "carrierOperator": "002"},
    "xk": "SSV-1",
}


class _Headers(dict):
    def __init__(self, mapping=None, set_cookie=None):
        super().__init__(mapping or {})
        self._set_cookie = list(set_cookie or [])

    def get_list(self, name):
        if str(name).lower() == "set-cookie":
            return list(self._set_cookie)
        return []


class _Resp:
    def __init__(self, status_code=200, payload=None, text=None, headers=None):
        self.status_code = status_code
        self._payload = payload
        self.text = text if text is not None else (json.dumps(payload, ensure_ascii=False) if payload is not None else "")
        self.headers = headers if headers is not None else _Headers()

    def json(self):
        if self._payload is None:
            raise ValueError("no json")
        return self._payload


def _app_resp(payload, *, set_cookie=None, pen="14", status=200):
    if pen == "14":
        text = aes_encrypt(json.dumps(payload, ensure_ascii=False), RESPONSE_KEY_14, IV_14)
    elif pen == "2":
        text = aes_encrypt(json.dumps(payload, ensure_ascii=False))
    else:
        text = json.dumps(payload, ensure_ascii=False)
    headers = _Headers({"x-pen": pen} if pen else {}, set_cookie=set_cookie)
    return _Resp(status, text=text, headers=headers)


class _AppGateway:
    """按队列返回响应的 APP 网关假会话工厂（_call 每次新建会话）。"""

    def __init__(self, responses):
        self.responses = list(responses)
        self.calls: list[dict] = []
        self.closed = 0

    def factory(self):
        gw = self

        class _S:
            def post(self, url, data=None, headers=None, timeout=None, allow_redirects=None):
                gw.calls.append({"url": url, "data": data, "headers": headers})
                item = gw.responses.pop(0)
                if isinstance(item, Exception):
                    raise item
                return item

            def close(self):
                gw.closed += 1

        return _S()


def _decrypt_body(data) -> dict:
    text = data.decode("utf-8") if isinstance(data, bytes) else str(data)
    return json.loads(aes_decrypt(text, REQUEST_KEY_14, IV_14))


class AppCryptoAndWireTests(unittest.TestCase):
    def test_aes_roundtrip(self):
        enc = aes_encrypt("你好 hello", REQUEST_KEY, IV)
        self.assertEqual(aes_decrypt(enc, REQUEST_KEY, IV), "你好 hello")
        enc14 = aes_encrypt("x", REQUEST_KEY_14, IV_14)
        self.assertEqual(aes_decrypt(enc14, REQUEST_KEY_14, IV_14), "x")

    def test_client_id_is_deterministic_and_device_bound(self):
        a = client_id("0123456789abcdef")
        self.assertEqual(a, client_id("0123456789abcdef"))
        self.assertNotEqual(a, client_id("fedcba9876543210"))
        self.assertGreaterEqual(len(a), 40)

    def test_encrypt_phone_pkcs1_randomized_length(self):
        import base64

        stamp = datetime(2026, 12, 27, 11, 0, 0, tzinfo=_CN)
        a = encrypt_phone("13800138000", stamp)
        b = encrypt_phone("13800138000", stamp)
        # RSA PKCS#1 v1.5 加密填充含随机字节：同输入每次密文不同但长度固定
        self.assertNotEqual(a, b)
        self.assertEqual(len(a), 172)  # 1024-bit RSA → 128 字节 → Base64 172 字符
        self.assertEqual(len(base64.b64decode(a)), 128)
        self.assertNotEqual(a, encrypt_phone("13900139000", stamp))
        self.assertNotIn("13800138000", a)

    def test_wire_request_sign_headers(self):
        url = "https://client.app.coc.10086.cn" + INIT_PATH
        env = {"cv": "12.5.6", "sv": "16", "sn": "2210132C", "reqBody": {"a": 1}}
        data, headers = wire_request(url, env, xk="SSV-1", cookie="JSESSIONID=sess1; UID=u",
                                     millis=1798339200000, nonce="12345678")
        body = json.dumps(env, ensure_ascii=False, separators=(",", ":"), sort_keys=True)
        self.assertEqual(_decrypt_body(data), json.loads(body))
        self.assertEqual(headers["xs"], md5(url + "_" + body + "_Leadeon/SecurityOrganization"))
        self.assertEqual(headers["x-time"], "1798339200000")
        self.assertEqual(headers["x-nonce"], "12345678")
        self.assertEqual(headers["x-qen"], "14")
        self.assertEqual(headers["x-sign"], md5("_".join((headers["x-token"], "1798339200000", "12345678", "sess1"))))
        token_plain = aes_decrypt(headers["x-token"], REQUEST_KEY, IV)
        self.assertEqual(token_plain, "SSV-1_" + INIT_PATH + "_1798339200000_12345678")
        self.assertEqual(headers["Cookie"], "JSESSIONID=sess1; UID=u")
        self.assertIn("okhttp/3.14.9 ChinaMobile/12.5.6", headers["User-Agent"])


class AppLoginSessionTests(unittest.TestCase):
    def test_send_sms_then_login_success(self):
        gw = _AppGateway([
            _app_resp({"retCode": "000000", "rspBody": {"ssv": "SSV-1"}}),
            _app_resp({"retCode": "000000", "rspBody": {}}),
            _app_resp(
                {"retCode": "000000", "rspBody": {"provinceCode": "280", "cityCode": "280", "refreshToken": "RT-1"}},
                set_cookie=["JSESSIONID=abc123; Path=/", "UID=u999; Path=/"],
            ),
        ])
        flow = AppLoginSession(session_factory=gw.factory)
        res = flow.send_sms("13800138000")
        self.assertEqual(res["retry_after"], 60)
        self.assertEqual(flow.xk, "SSV-1")
        self.assertEqual(flow.phone, "13800138000")
        env_send = _decrypt_body(gw.calls[1]["data"])
        self.assertEqual(env_send["reqBody"]["cellNum"], "13800138000")
        self.assertEqual(env_send["reqBody"]["pageUrl"], "LL0001")
        self.assertEqual(env_send["appKey"], "00000159")  # /LN/ 接口带 login_component
        self.assertEqual(env_send["xk"], "SSV-1")
        token_plain = aes_decrypt(gw.calls[1]["headers"]["x-token"], REQUEST_KEY, IV)
        self.assertTrue(token_plain.startswith("SSV-1_/biz-orange/LN/uamrandcode/sendMsgLoginNew_"))

        cookie = flow.login("13800138000", "123456")
        self.assertIn("JSESSIONID=abc123", cookie)
        self.assertIn("UID=u999", cookie)
        self.assertTrue(flow.app_authenticated)
        self.assertEqual(flow.user_info["provinceCode"], "280")
        self.assertEqual(flow.refresh_token, "RT-1")
        env_login = _decrypt_body(gw.calls[2]["data"])
        self.assertEqual(env_login["reqBody"]["verifyCode"], "123456")
        self.assertNotIn("13800138000", env_login["reqBody"]["cellNum"])  # RSA 加密后的 base64
        self.assertEqual(flow.export()["cookie"], cookie)

    def test_send_sms_cooldown_and_validation(self):
        gw = _AppGateway([
            _app_resp({"retCode": "000000", "rspBody": {"ssv": "SSV-1"}}),
            _app_resp({"retCode": "000000", "rspBody": {}}),
        ])
        clock = [1000.0]
        flow = AppLoginSession(session_factory=gw.factory, clock=lambda: clock[0])
        with self.assertRaises(AppLoginError) as ctx:
            flow.send_sms("12345")
        self.assertEqual(ctx.exception.code, "PHONE_INVALID")
        flow.send_sms("13800138000")
        clock[0] += 20
        with self.assertRaises(AppLoginError) as ctx:
            flow.send_sms("13800138000")
        self.assertEqual(ctx.exception.code, "SMS_COOLDOWN")
        self.assertEqual(ctx.exception.retry_after, 40)
        self.assertEqual(len(gw.calls), 2)  # 冷却期内不再请求

    def test_login_code_expired(self):
        gw = _AppGateway([
            _app_resp({"retCode": "000000", "rspBody": {"ssv": "SSV-1"}}),
            _app_resp({"retCode": "000000", "rspBody": {}}),
        ])
        clock = [1000.0]
        flow = AppLoginSession(session_factory=gw.factory, clock=lambda: clock[0])
        flow.send_sms("13800138000")
        clock[0] += 601
        with self.assertRaises(AppLoginError) as ctx:
            flow.login("13800138000", "123456")
        self.assertEqual(ctx.exception.code, "SMS_EXPIRED")

    def test_slider_214100_then_risk_token_completes_login(self):
        gw = _AppGateway([
            _app_resp({"retCode": "000000", "rspBody": {"ssv": "SSV-1"}}),
            _app_resp({"retCode": "000000", "rspBody": {}}),
            _app_resp({"retCode": SLIDER_REQUIRED_CODE}),
            _app_resp({"retCode": "000000", "rspBody": {"provinceCode": "280"}},
                      set_cookie=["JSESSIONID=after-slider; UID=u2"]),
        ])
        flow = AppLoginSession(session_factory=gw.factory)
        flow.send_sms("13800138000")
        with self.assertRaises(AppLoginError) as ctx:
            flow.login("13800138000", "111111")
        err = ctx.exception
        self.assertEqual(err.code, SLIDER_REQUIRED_CODE)
        self.assertEqual(err.challenge["app_id"], LOGIN_CAPTCHA_APP_ID)
        challenge_id = err.challenge["id"]
        self.assertTrue(challenge_id)
        # 未带 challenge 直接再提交：仍然要求滑块，且不访问网关
        with self.assertRaises(AppLoginError) as ctx2:
            flow.login("13800138000", "111111")
        self.assertEqual(ctx2.exception.code, SLIDER_REQUIRED_CODE)
        self.assertEqual(len(gw.calls), 3)
        # challenge_id 不匹配：拒绝且不消耗挑战
        with self.assertRaises(AppLoginError) as ctx3:
            flow.login("13800138000", "111111", risk_token="TOK", challenge_id="wrong")
        self.assertEqual(ctx3.exception.code, "CAPTCHA_FLOW_CHANGED")
        self.assertEqual(len(gw.calls), 3)
        cookie = flow.login("13800138000", "111111", risk_token="TOK", challenge_id=challenge_id)
        self.assertIn("JSESSIONID=after-slider", cookie)
        body = _decrypt_body(gw.calls[3]["data"])["reqBody"]
        self.assertEqual(body["riskToken"], "TOK")
        self.assertEqual(body["verifyCode"], "111111")
        self.assertNotIn("13800138000", body["cellNum"])

    def test_bad_code_reports_213010(self):
        gw = _AppGateway([
            _app_resp({"retCode": "000000", "rspBody": {"ssv": "SSV-1"}}),
            _app_resp({"retCode": "000000", "rspBody": {}}),
            _app_resp({"retCode": "213010"}),
        ])
        flow = AppLoginSession(session_factory=gw.factory)
        flow.send_sms("13800138000")
        with self.assertRaises(AppLoginError) as ctx:
            flow.login("13800138000", "000000")
        self.assertEqual(ctx.exception.code, "213010")
        self.assertIn("验证码", str(ctx.exception))

    def test_refresh_success_and_token_auth_fallback(self):
        gw = _AppGateway([
            _app_resp({"retCode": "000000", "rspBody": {"provinceCode": "280"}}),
            _app_resp({"retCode": "410000"}),
            _app_resp({"retCode": "000000", "rspBody": {"refreshToken": "RT-2", "provinceCode": "280"}}),
        ])
        flow = AppLoginSession.from_credential({**CRED, "refresh_token": "RT-1"}, session_factory=gw.factory)
        # 第一次直接成功
        flow.refresh()
        self.assertTrue(gw.calls[0]["url"].endswith("/biz-orange/DN/refreshSession"))
        # 410000 后用 refreshToken 走 newuamauthlogin
        flow.refresh()
        self.assertTrue(gw.calls[2]["url"].endswith("/biz-orange/LN/newuamauthlogin/login"))
        body = _decrypt_body(gw.calls[2]["data"])["reqBody"]
        self.assertEqual(body["refreshToken"], "RT-1")
        self.assertEqual(body["loginType"], "60028")
        self.assertEqual(flow.refresh_token, "RT-2")

    def test_refresh_without_token_requires_relogin(self):
        gw = _AppGateway([_app_resp({"retCode": "410000"})])
        flow = AppLoginSession.from_credential(CRED, session_factory=gw.factory)
        with self.assertRaises(AppLoginError) as ctx:
            flow.refresh()
        self.assertTrue(ctx.exception.login_required)
        gw2 = _AppGateway([])
        empty = AppLoginSession(session_factory=gw2.factory)
        with self.assertRaises(AppLoginError) as ctx2:
            empty.refresh()
        self.assertTrue(ctx2.exception.login_required)

    def test_network_error_is_business_error(self):
        gw = _AppGateway([TimeoutError("boom")])
        flow = AppLoginSession(session_factory=gw.factory)
        with self.assertRaises(AppLoginError) as ctx:
            flow.send_sms("13800138000")
        self.assertEqual(ctx.exception.code, "UPSTREAM_NETWORK")


class MobileAppLoginFlowTests(unittest.TestCase):
    def test_expired_flow_is_dropped(self):
        gw = _AppGateway([
            _app_resp({"retCode": "000000", "rspBody": {"ssv": "SSV-1"}}),
            _app_resp({"retCode": "000000", "rspBody": {}}),
        ])
        clock = [1000.0]
        manager = MobileAppLogin(session_factory=gw.factory, clock=lambda: clock[0])
        manager.send_sms("13800138000")
        clock[0] += 601
        with self.assertRaises(AppLoginError) as ctx:
            manager.login("13800138000", "123456")
        self.assertEqual(ctx.exception.code, "SMS_EXPIRED")
        self.assertNotIn("13800138000", manager.flows)
        with self.assertRaises(AppLoginError) as ctx2:
            manager.login("13800138000", "123456")
        self.assertEqual(ctx2.exception.code, "SMS_EXPIRED")

    def test_login_success_exports_credential_and_clears_flow(self):
        gw = _AppGateway([
            _app_resp({"retCode": "000000", "rspBody": {"ssv": "SSV-1"}}),
            _app_resp({"retCode": "000000", "rspBody": {}}),
            _app_resp({"retCode": "000000", "rspBody": {"provinceCode": "280"}},
                      set_cookie=["JSESSIONID=done; UID=u"]),
        ])
        manager = MobileAppLogin(session_factory=gw.factory)
        manager.send_sms("13800138000")
        cred = manager.login("13800138000", "123456")
        self.assertIn("JSESSIONID=done", cred["cookie"])
        self.assertEqual(cred["phone"], "13800138000")
        self.assertEqual(cred["profile"]["provinceCode"], "280")
        self.assertIn("saved_at", cred)
        self.assertNotIn("13800138000", manager.flows)


class _WxWorld:
    """模拟 wx.10086.cn 的 APP 身份签到接口。"""

    def __init__(self, *, signed=False, channel="app", is_mark31=True, sso_code="SUCCESS",
                 identity=None, unauthorized=False):
        self.signed = signed
        self.channel = channel
        self.is_mark31 = is_mark31
        self.sso_code = sso_code
        self.identity = identity
        self.unauthorized = unauthorized
        self.now = datetime(2026, 12, 27, 11, 0, tzinfo=_CN)
        self.domark_bodies: list[dict] = []
        self.sso_bodies: list[dict] = []
        self.urls: list[str] = []

    def factory(self):
        world = self

        class _S:
            def __init__(self):
                self.headers = {}
                self.closed = False

            def get(self, url, timeout=None, allow_redirects=None):
                return world.handle("GET", url, None)

            def post(self, url, json=None, headers=None, timeout=None, allow_redirects=None):
                return world.handle("POST", url, json)

            def close(self):
                self.closed = True

        return _S()

    def handle(self, method, url, body):
        self.urls.append(method + " " + url)
        if method == "GET" and url == ENTRY:
            return _Resp(200, text="<html><script>var loginPath = '/appTokenLogin?sid=s1';</script></html>")
        if method == "POST" and url == "https://wx.10086.cn/qwhdsso/appTokenLogin?sid=s1":
            self.sso_bodies.append(body)
            return _Resp(200, payload={"code": self.sso_code, "data": {"url": "https://wx.10086.cn/qwhdsso/redirect?sid=r1"}})
        if method == "GET" and url == "https://wx.10086.cn/qwhdsso/redirect?sid=r1":
            return _Resp(200, text="ok")
        if self.unauthorized:
            return _Resp(401, payload=None, text="")
        if url.endswith("/user/info"):
            data = self.identity or {"mobile": "", "nickName": "138****8000", "channel": self.channel}
            return _Resp(200, payload={"code": "SUCCESS", "data": data})
        if url.endswith("/info/commonInfo"):
            return _Resp(200, payload={"code": "SUCCESS", "data": {
                "isMark31": self.is_mark31, "sysTime": int(self.now.timestamp() * 1000)}})
        if url.endswith("/mark31/markstatus"):
            status = "1" if self.signed else "0"
            return _Resp(200, payload={"code": "SUCCESS", "data": {
                "markstatus": [{"date": "20261227", "status": status}],
                "userinfo": {"accumulateTimes": 5 if self.signed else 4},
            }})
        if url.endswith("/mark31/domark"):
            self.domark_bodies.append(body)
            self.signed = True
            return _Resp(200, payload={"code": "SUCCESS", "status": "SUCCESS",
                                       "data": {"markPrize": {"name": "1元话费券"}}})
        raise AssertionError(f"unexpected request: {method} {url}")


class MobileAppCheckinTests(unittest.TestCase):
    def test_already_signed(self):
        world = _WxWorld(signed=True)
        checkin = MobileAppCheckin(session_factory=world.factory)
        st = checkin.signin(CRED, "13800138000")
        self.assertEqual(st["result"], "already")
        self.assertEqual(st["month_count"], 5)
        self.assertEqual(world.domark_bodies, [])
        sso = world.sso_bodies[0]
        self.assertEqual(sso["token"], CRED["cookie"])
        self.assertEqual(sso["userCheckId"], format(int("13800138000"), "x"))
        self.assertEqual(sso["appVersionCode"], "12.5.6")
        self.assertEqual(sso["provinceCode"], "280")

    def test_signin_success_and_verify(self):
        world = _WxWorld(signed=False)
        checkin = MobileAppCheckin(session_factory=world.factory)
        st = checkin.signin(CRED, "13800138000")
        self.assertEqual(st["result"], "ok")
        self.assertEqual(st["prize"], "1元话费券")
        self.assertEqual(st["month_count"], 5)
        self.assertTrue(st["today_signed"])
        self.assertEqual(world.domark_bodies, [{"date": "20261227"}])
        self.assertEqual(world.urls[-3:], [
            "POST https://wx.10086.cn/qwhdhub/api/mark/mark31/domark",
            "POST https://wx.10086.cn/qwhdhub/api/mark/info/commonInfo",
            "POST https://wx.10086.cn/qwhdhub/api/mark/mark31/markstatus",
        ])

    def test_status_query(self):
        world = _WxWorld(signed=False)
        checkin = MobileAppCheckin(session_factory=world.factory)
        st = checkin.status(CRED, "13800138000")
        self.assertFalse(st["today_signed"])
        self.assertEqual(st["month_count"], 4)
        self.assertEqual(world.domark_bodies, [])

    def test_wrong_channel_or_account_rejected(self):
        world = _WxWorld(channel="wechat")
        with self.assertRaises(MobileSmsError) as ctx:
            MobileAppCheckin(session_factory=world.factory).status(CRED, "13800138000")
        self.assertEqual(ctx.exception.code, "CHANNEL_MISMATCH")
        other = _WxWorld(identity={"mobile": "", "nickName": "139****0000", "channel": "app"})
        with self.assertRaises(MobileSmsError) as ctx2:
            MobileAppCheckin(session_factory=other.factory).status(CRED, "13800138000")
        self.assertEqual(ctx2.exception.code, "ACCOUNT_MISMATCH")

    def test_sso_failure_and_unauthorized(self):
        world = _WxWorld(sso_code="FAILED")
        with self.assertRaises(MobileSmsError) as ctx:
            MobileAppCheckin(session_factory=world.factory).status(CRED, "13800138000")
        self.assertEqual(ctx.exception.code, "APP_SSO_FAILED")
        gone = _WxWorld(unauthorized=True)
        with self.assertRaises(MobileSmsError) as ctx2:
            MobileAppCheckin(session_factory=gone.factory).status(CRED, "13800138000")
        self.assertEqual(ctx2.exception.code, "ACTIVITY_LOGIN_REQUIRED")

    def test_missing_cookie_rejected_before_network(self):
        world = _WxWorld()
        with self.assertRaises(MobileSmsError) as ctx:
            MobileAppCheckin(session_factory=world.factory).status({"phone": "13800138000"}, "13800138000")
        self.assertEqual(ctx.exception.code, "APP_LOGIN_REQUIRED")
        self.assertEqual(world.urls, [])


def _make_provider(tmp: str, **extra: str) -> MobileProvider:
    env = {"CARRIER_DATA_DIR": tmp, "TZ": "Asia/Shanghai", **extra}
    with mock.patch.dict(os.environ, env, clear=True):
        provider = MobileProvider(load_core_config())
        provider.load()
    return provider


class MobileAppProviderTests(unittest.TestCase):
    def test_app_send_and_login_save_identity(self):
        with tempfile.TemporaryDirectory() as tmp:
            p = _make_provider(tmp, MOBILE_ACCOUNTS="13800138000")
            self.assertFalse(p.web_app_send_sms("123")["ok"])
            with mock.patch.object(p.app_login, "send_sms", return_value={"message": "验证码已发送"}):
                r = p.web_app_send_sms("13800138000", "")
            self.assertTrue(r["ok"])
            with mock.patch.object(p.app_login, "login", return_value={**CRED, "saved_at": "t"}):
                r2 = p.web_app_login("13800138000", "123456")
            self.assertTrue(r2["ok"])
            self.assertIn("App 登录成功", r2["message"])
            rows = p.web_accounts()
            self.assertTrue(rows[0]["app_logged_in"])
            self.assertFalse(rows[0]["logged_in"])
            self.assertIn("App 身份 1 个", p.status_lines()[0])
            checks = dict((msg, ok) for ok, msg in p.check_lines())
            self.assertTrue(checks["[移动] App 身份: 1/1 已登录"])

    def test_app_login_slider_challenge_returned(self):
        with tempfile.TemporaryDirectory() as tmp:
            p = _make_provider(tmp, MOBILE_ACCOUNTS="13800138000")
            err = AppLoginError("要求滑块", SLIDER_REQUIRED_CODE, challenge={"id": "c1", "app_id": LOGIN_CAPTCHA_APP_ID})
            with mock.patch.object(p.app_login, "login", side_effect=err):
                out = p.web_app_login("13800138000", "123456")
            self.assertFalse(out["ok"])
            self.assertEqual(out["code"], "214100")
            self.assertEqual(out["challenge"], {"id": "c1", "app_id": LOGIN_CAPTCHA_APP_ID})

    def test_run_with_only_app_identity(self):
        with tempfile.TemporaryDirectory() as tmp:
            p = _make_provider(tmp, MOBILE_ACCOUNTS="13800138000")
            p.app_store.save("13800138000", {**CRED, "saved_at": "t"})
            with mock.patch.object(p.app_checkin, "signin", return_value={
                "result": "ok", "today_signed": True, "month_count": 5,
                "prize": "1元话费券", "prize_note": "",
            }):
                outcomes, _ = p.run(lambda _m: None)
            res = outcomes[0].res
            self.assertEqual(res["status"], "ok")
            self.assertEqual(res["app"]["prize"], "1元话费券")
            lines = p.detail_lines(outcomes[0])
            self.assertIn("📱 App 版签到成功，奖品 1元话费券 · 本月 5 天", lines)
            _title, content = p.compose(outcomes, "2026-12-27 08:45")[0]
            self.assertIn("📱 App 版签到成功，奖品 1元话费券 · 本月 5 天", content)

    def test_run_with_web_and_app_identity(self):
        with tempfile.TemporaryDirectory() as tmp:
            p = _make_provider(tmp, MOBILE_ACCOUNTS="13800138000")
            p.store.save("13800138000", {"cookies": {"QWHD_SESSION_TOKEN": "x"}, "saved_at": "t"})
            p.app_store.save("13800138000", {**CRED, "saved_at": "t"})
            web_state = {"result": "already", "today_signed": True, "marked_times": 1,
                         "total_times": 3, "cycle_complete": False, "prizes": []}
            app_state = {"result": "already", "today_signed": True, "month_count": 5, "prize": "", "prize_note": ""}
            with mock.patch.object(p.checkin, "signin", return_value=web_state), \
                 mock.patch.object(p.app_checkin, "signin", return_value=app_state):
                outcomes, _ = p.run(lambda _m: None)
            res = outcomes[0].res
            self.assertEqual(res["status"], "already")
            self.assertEqual(res["app"]["status"], "already")
            lines = p.detail_lines(outcomes[0])
            self.assertIn("今日已签到，无需重复", lines)
            self.assertIn("📱 App 版今日已签 · 本月 5 天", lines)

    def test_run_app_identity_invalid_marks_need_login(self):
        with tempfile.TemporaryDirectory() as tmp:
            p = _make_provider(tmp, MOBILE_ACCOUNTS="13800138000")
            p.app_store.save("13800138000", {**CRED, "saved_at": "t"})
            with mock.patch.object(p.app_checkin, "signin",
                                   side_effect=MobileSmsError("活动会话未建立", "ACTIVITY_LOGIN_REQUIRED")):
                outcomes, _ = p.run(lambda _m: None)
            self.assertEqual(outcomes[0].res["status"], "need_login")
            self.assertEqual(outcomes[0].res["app"]["status"], "need_login")
            text = formatting.build_account_content(outcomes[0], "2026-12-27 08:45")
            self.assertIn("App 身份已失效", text)

    def test_web_session_expired_but_app_ok_stays_ok(self):
        with tempfile.TemporaryDirectory() as tmp:
            p = _make_provider(tmp, MOBILE_ACCOUNTS="13800138000")
            p.store.save("13800138000", {"cookies": {"QWHD_SESSION_TOKEN": "old"}, "saved_at": "t"})
            p.app_store.save("13800138000", {**CRED, "saved_at": "t"})
            app_state = {"result": "ok", "today_signed": True, "month_count": 1,
                         "prize": "", "prize_note": "今日奖品未发放或已抢完"}
            with mock.patch.object(p.checkin, "signin",
                                   side_effect=MobileSmsError("该渠道会话已失效", "ACTIVITY_LOGIN_REQUIRED")), \
                 mock.patch.object(p.app_checkin, "signin", return_value=app_state):
                outcomes, _ = p.run(lambda _m: None)
            res = outcomes[0].res
            self.assertEqual(res["status"], "ok")
            self.assertEqual(res["web_status"], "need_login")
            self.assertEqual(res["app"]["status"], "ok")
            lines = p.detail_lines(outcomes[0])
            self.assertIn("网页渠道会话已失效（App 版照常执行；如需网页版奖品请在管理页面点「去登录」）", lines)
            _title, content = p.compose(outcomes, "2026-12-27 11:44")[0]
            self.assertIn("✅ 签到成功", content)
            self.assertNotIn("🔐 需短信登录", content)
            self.assertIn("📱 App 版签到成功（今日奖品未发放或已抢完） · 本月 1 天", content)

    def test_remove_account_clears_app_identity(self):
        with tempfile.TemporaryDirectory() as tmp:
            p = _make_provider(tmp, MOBILE_ACCOUNTS="13900139000")
            p.app_store.save("13800138000", {**CRED, "saved_at": "t"})
            self.assertFalse(p.web_remove_account("13900139000")["ok"])  # env 里的不能删
            self.assertTrue(p.web_remove_account("13800138000")["ok"])
            self.assertIsNone(p.app_store.get("13800138000"))

    def test_refresh_all_reports_app_identity(self):
        with tempfile.TemporaryDirectory() as tmp:
            p = _make_provider(tmp, MOBILE_ACCOUNTS="13800138000")
            p.app_store.save("13800138000", {**CRED, "saved_at": "t"})
            with mock.patch.object(p.app_checkin, "status", return_value={"today_signed": True, "month_count": 6}):
                lines = p.refresh_all(lambda _m: None)
            self.assertTrue(any("App 身份有效" in ln and "本月 6 天" in ln for ln in lines), lines)

    def test_keepalive_refreshes_stale_app_session(self):
        with tempfile.TemporaryDirectory() as tmp:
            p = _make_provider(tmp, MOBILE_ACCOUNTS="13800138000")
            p.app_store.save("13800138000", {**CRED, "saved_at": "t", "refreshed_at": 0})
            logs: list[str] = []
            new_cred = {**CRED, "cookie": "JSESSIONID=new; UID=u", "refreshed_at": 9e9}
            with mock.patch.object(AppLoginSession, "refresh", return_value="JSESSIONID=new; UID=u"), \
                 mock.patch.object(AppLoginSession, "export", return_value=new_cred):
                p.keepalive(logs.append)
            self.assertIn("JSESSIONID=new", p.app_store.get("13800138000")["cookie"])
            self.assertTrue(any("App 会话已续期" in ln for ln in logs), logs)

    def test_app_lines_formatting(self):
        self.assertEqual(formatting.app_lines({}), [])
        self.assertEqual(
            formatting.app_lines({"app": {"status": "need_login", "msg": "x"}}),
            ["📱 App 身份已失效：请到管理页面点「App 登录」重新验证"],
        )
        self.assertEqual(
            formatting.app_lines({"app": {"status": "fail", "msg": "网络错误"}}),
            ["📱 App 版签到异常：网络错误"],
        )
        self.assertEqual(
            formatting.app_lines({"app": {"status": "ok", "prize": "", "prize_note": "今日奖品未发放或已抢完", "month_count": 7}}),
            ["📱 App 版签到成功（今日奖品未发放或已抢完） · 本月 7 天"],
        )


class _AppStubProvider(CarrierProvider):
    key = "mobile"
    name = "中国移动"
    login_web = True

    def load(self):
        self._accounts = [Account(index=1, name="主卡", mobile="13800138000", managed=True)]
        self.calls: list[tuple] = []

    def run(self, log, only=None):
        raise AssertionError("not used")

    def compose(self, outcomes, stamp):
        return []

    def web_accounts(self):
        return [{"mobile": "13800138000", "mobile_masked": "138****8000", "name": "主卡",
                 "managed": True, "source": "web", "logged_in": False, "updated_at": "",
                 "login_hint": "", "app_logged_in": True, "app_updated_at": "t"}]

    def web_send_sms(self, mobile, name="", result_token=""):
        raise AssertionError("not used")

    def web_login(self, mobile, code):
        raise AssertionError("not used")

    def web_remove_account(self, mobile):
        return {"ok": True, "message": "已删除"}

    def web_app_send_sms(self, mobile, name=""):
        self.calls.append(("app_send", mobile, name))
        return {"ok": True, "status": "sent", "message": "验证码已发送", "retry_after": 60}

    def web_app_login(self, mobile, code, risk_token="", challenge_id=""):
        self.calls.append(("app_login", mobile, code, risk_token, challenge_id))
        if risk_token:
            return {"ok": True, "message": "App 登录成功"}
        return {"ok": False, "code": "214100", "message": "要求滑块", "challenge": {"id": "cid", "app_id": LOGIN_CAPTCHA_APP_ID}}


class AppWebActionTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        env = {"CARRIER_DATA_DIR": self.tmp.name, "TZ": "Asia/Shanghai", "WEB_ACCESS_KEY": ""}
        with mock.patch.dict(os.environ, env, clear=True):
            self.core = load_core_config()
        self.provider = _AppStubProvider(self.core)
        self.provider.load()
        self.logs: list[str] = []
        self.ctx = WebContext(self.core, [self.provider], run_now=lambda _o: True,
                              refresh=lambda: [], next_run_text=lambda: "", log=self.logs.append)

    def tearDown(self):
        self.tmp.cleanup()

    def test_dispatch_app_send_and_login_with_slider(self):
        r = self.ctx.dispatch("app_send", {"provider": "mobile", "mobile": "13800138000", "name": "主卡"})
        self.assertTrue(r["ok"])
        self.assertEqual(self.provider.calls[-1], ("app_send", "13800138000", "主卡"))
        r2 = self.ctx.dispatch("app_login", {"provider": "mobile", "mobile": "13800138000", "code": "123456"})
        self.assertFalse(r2["ok"])
        self.assertEqual(r2["code"], "214100")
        self.assertEqual(r2["challenge"]["id"], "cid")
        self.assertTrue(any("App 短信登录未成功" in ln for ln in self.logs))
        r3 = self.ctx.dispatch("app_login", {"provider": "mobile", "mobile": "13800138000",
                                             "code": "123456", "risk_token": "TOK", "challenge_id": "cid"})
        self.assertTrue(r3["ok"])
        self.assertEqual(self.provider.calls[-1], ("app_login", "13800138000", "123456", "TOK", "cid"))
        self.assertTrue(any("App 短信登录成功" in ln for ln in self.logs))


class CaptchaPageTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        env = {"CARRIER_DATA_DIR": self.tmp.name, "TZ": "Asia/Shanghai", "WEB_ACCESS_KEY": ""}
        with mock.patch.dict(os.environ, env, clear=True):
            self.core = load_core_config()
        provider = _AppStubProvider(self.core)
        provider.load()
        ctx = WebContext(self.core, [provider], run_now=lambda _o: True, refresh=lambda: [],
                         next_run_text=lambda: "")
        self.server = make_server(ctx, "127.0.0.1", 0)
        self.base = f"http://127.0.0.1:{self.server.server_address[1]}"
        self.thread = threading.Thread(target=self.server.serve_forever, kwargs={"poll_interval": 0.05}, daemon=True)
        self.thread.start()

    def tearDown(self):
        self.server.shutdown()
        self.server.server_close()
        self.tmp.cleanup()

    def test_captcha_page_is_framable_and_proxy_rejects_foreign_resources(self):
        with urllib.request.urlopen(self.base + "/login-captcha.html", timeout=5) as resp:
            html = resp.read().decode("utf-8")
            self.assertEqual(resp.status, 200)
            self.assertIn("frame-ancestors 'self'", resp.headers.get("Content-Security-Policy", ""))
            self.assertEqual(resp.headers.get("X-Frame-Options"), "SAMEORIGIN")
        self.assertIn("app-login-captcha-success", html)
        self.assertIn("/login-verification/mgt/", html)
        with self.assertRaises(urllib.error.HTTPError) as ctx:
            urllib.request.urlopen(self.base + "/login-verification/wallet/udid/c1", timeout=5)
        self.assertEqual(ctx.exception.code, 404)
        req = urllib.request.Request(self.base + "/login-verification/mgt/decision-captcha/api/v1",
                                     data=b"a=1", method="POST", headers={"Origin": "https://evil.example"})
        with self.assertRaises(urllib.error.HTTPError) as ctx2:
            urllib.request.urlopen(req, timeout=5)
        self.assertEqual(ctx2.exception.code, 403)


if __name__ == "__main__":
    unittest.main()
