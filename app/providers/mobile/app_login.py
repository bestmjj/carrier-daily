"""中国移动 APP（client.app.coc.10086.cn）短信登录协议。

协议依据 QC514/cmcc_workspace 从官方 APK 12.5.6 逆向、并在真实账号上验证过的流程：
 1) POST /biz-orange/DN/init/startInit                  匿名初始化，rspBody.ssv 即 xk
 2) POST /biz-orange/LN/uamrandcode/sendMsgLoginNew     发送短信验证码
 3) POST /biz-orange/LN/uamsmscode/login                提交验证码，Set-Cookie 给出 APP 会话
 4) POST /biz-orange/DN/refreshSession                  会话保活；410000 时用 refreshToken 走 newuamauthlogin

请求/响应体使用 AES-128-CBC（PKCS7 + Base64），外层带 x-qen/x-time/x-nonce/x-token/x-sign/xs 签名头；
手机号用官方 RSA 公钥（leadeon+手机号+时间戳）加密；设备字段为固定的 App 指纹。

风控：登录提交若返回 retCode=214100，官方要求人工完成滑块。此时保存本次登录请求体并抛出带
challenge 的错误，由管理页面内嵌官方滑块组件；用户滑过后带 riskToken + challenge_id 再提交一次原请求。
"""
from __future__ import annotations

import base64
import hashlib
import json
import math
import re
import secrets
import threading
import time
from datetime import datetime, timedelta, timezone
from typing import Any

from Crypto.Cipher import AES, DES3, PKCS1_v1_5
from Crypto.PublicKey import RSA
from Crypto.Util.Padding import pad, unpad

from .sms_login import MobileSmsError, make_session, now_iso

REQUEST_KEY = b"bAIgvwAuA4tbDr9d"
RESPONSE_KEY = b"GS7VelkJl5IT1uwQ"
IV = b"9791027341711819"
REQUEST_KEY_14 = b"tVkdaRWRY0ZkV1Vr"
RESPONSE_KEY_14 = b"RYV0hCV1lV25KYVJ"
IV_14 = b"VjFSQ1ZtVkQxRTlQ"

APP_HOST = "https://client.app.coc.10086.cn"
APP_VERSION = "12.5.6"
APP_ANDROID_RELEASE = "16"
APP_NAME = "中国移动"
APP_PACKAGE = "com.greenpoint.android.mc10086.activity"
APP_AK = "F4AA34B89513F0D087CA0EF11A3277469DC74905"
DEVICE_ID_HEX = "6694594664447"

SEND_SMS_PATH = "/biz-orange/LN/uamrandcode/sendMsgLoginNew"
LOGIN_PATH = "/biz-orange/LN/uamsmscode/login"
INIT_PATH = "/biz-orange/DN/init/startInit"
REFRESH_PATH = "/biz-orange/DN/refreshSession"
AUTH_REFRESH_PATH = "/biz-orange/LN/newuamauthlogin/login"

SMS_COOLDOWN_SECONDS = 60
SMS_VALID_SECONDS = 600
SLIDER_REQUIRED_CODE = "214100"
LOGIN_CAPTCHA_APP_ID = "02aecbb71abe2113e42a602056797e09"
SLIDER_REQUIRED_MESSAGE = "中国移动要求完成官方滑块验证（214100），请在下方完成滑块后继续本次登录。"
LOGIN_REQUIRED_CODES = frozenset({
    "410000", "420000", "400007", "220230", "214265", "214100", "214101", "214102", "233031",
})

_RSA_N = (
    "1057247557430200423228463408900049264147933404503359160366367052305487124943643640671558548765979727"
    "475433887696223224606865602945229802466803466953503135394517304340452359446759459225638688747037314280"
    "573248404810691434588695733599832417715708073174512117168444070387706004977220090797079997276886603036"
    "49771"
)
_RSA_E = 65537
_CLIENT_ID_KEY = bytes((64, 120, 105, 39, 97, 110, 37, 108, 118, 100, 105, 97, 110, 35, 120, 105, 116, 111, 110, 103, 98, 117, 126, 38))


class AppLoginError(MobileSmsError):
    """APP 登录/续期错误；login_required=True 表示必须重新短信登录。"""

    def __init__(self, message: str, code: str = "APP_ERROR", *, retry_after: int = 0,
                 challenge: dict | None = None, login_required: bool = False):
        super().__init__(message, code, retry_after=retry_after, challenge=challenge)
        self.login_required = login_required


# --------------------------------------------------------------------------- 加密与签名


def aes_encrypt(text: str, key: bytes = REQUEST_KEY, iv: bytes = IV) -> str:
    cipher = AES.new(key, AES.MODE_CBC, iv)
    return base64.b64encode(cipher.encrypt(pad(text.encode("utf-8"), 16))).decode()


def aes_decrypt(text: str, key: bytes = RESPONSE_KEY, iv: bytes = IV) -> str:
    cipher = AES.new(key, AES.MODE_CBC, iv)
    return unpad(cipher.decrypt(base64.b64decode(text)), 16).decode("utf-8")


def md5(text: str) -> str:
    return hashlib.md5(text.encode("utf-8")).hexdigest()


def client_id(android_id: str, mac: str = "02:00:00:00:00:00") -> str:
    """AppUtils.getClientId：3DES-CBC(固定 key) 加密设备标识。"""
    plain = ("oaid|#$deviceId|#$" + android_id + "|#$" + mac + "|#$null").encode("utf-8")
    cipher = DES3.new(_CLIENT_ID_KEY, DES3.MODE_CBC, b"01234567")
    return base64.b64encode(cipher.encrypt(pad(plain, 8))).decode()


def encrypt_phone(phone: str, now: datetime | None = None) -> str:
    """官方 RSA 公钥加密：base64(RSA_PKCS1_v1_5("leadeon" + 手机号 + YYYYMMDDHHMMSS))。"""
    key = RSA.construct((int(_RSA_N), _RSA_E))
    stamp = (now or datetime.now(timezone(timedelta(hours=8)))).strftime("%Y%m%d%H%M%S")
    return base64.b64encode(PKCS1_v1_5.new(key).encrypt(("leadeon" + phone + stamp).encode("utf-8"))).decode()


def merge_app_cookie(previous: str, headers: list[str]) -> str:
    """合并 Set-Cookie 里的全部键值（保留 APP 的 UID/ticketID 等），仅 JSESSIONID 轮换时也不丢。"""
    parts: dict[str, tuple[str, str]] = {}
    for value in [previous, *headers]:
        for part in (value or "").split(";"):
            key, sep, content = part.strip().partition("=")
            if sep and key and "\r" not in part and "\n" not in part:
                parts[key.lower()] = (key, content)
    return "; ".join(k + "=" + v for k, v in parts.values())


def wire_request(url: str, envelope: dict, *, xk: str = "null", cookie: str = "",
                 millis: int | None = None, nonce: str = "", version: int = 14) -> tuple[str, dict[str, str]]:
    body = json.dumps(envelope, ensure_ascii=False, separators=(",", ":"), sort_keys=True)
    stamp = str(millis if millis is not None else int(time.time() * 1000))
    nonce = nonce or str(secrets.randbelow(90_000_000) + 10_000_000)
    token = aes_encrypt("_".join((xk or "null", _url_path(url), stamp, nonce)))
    session_id = "null"
    for part in cookie.split(";"):
        k, sep, v = part.strip().partition("=")
        if sep and k.lower() == "jsessionid":
            session_id = v.strip()
            break
    headers = {
        "Content-Type": "application/json; charset=utf-8",
        "x-qen": str(version),
        "x-time": stamp,
        "x-nonce": nonce,
        "x-token": token,
        "xs": md5(url + "_" + body + "_Leadeon/SecurityOrganization"),
        "x-sign": md5("_".join((token, stamp, nonce, session_id))),
        "User-Agent": "okhttp/3.14.9 ChinaMobile/" + str(envelope.get("cv", APP_VERSION))
                      + " (Linux; Android " + str(envelope.get("sv", APP_ANDROID_RELEASE)) + "; " + str(envelope.get("sn", "2210132C")) + ")",
    }
    if cookie:
        headers["Cookie"] = cookie
    return (aes_encrypt(body, REQUEST_KEY_14, IV_14) if version == 14 else aes_encrypt(body)), headers


def _url_path(url: str) -> str:
    m = re.match(r"^https?://[^/]+(/.*)?$", url or "")
    return (m.group(1) if m and m.group(1) else "/")


def _header(resp: Any, name: str) -> str:
    headers = getattr(resp, "headers", None) or {}
    try:
        val = headers.get(name)
        if val is None:
            val = headers.get(name.lower()) or headers.get(name.title())
        return str(val or "")
    except Exception:
        return ""


def _set_cookies(resp: Any) -> list[str]:
    headers = getattr(resp, "headers", None)
    if headers is None:
        return []
    try:
        got = headers.get_list("set-cookie")  # curl_cffi / urllib3
        if got:
            return [str(x) for x in got]
    except Exception:
        pass
    try:
        raw = headers.get("set-cookie")
    except Exception:
        raw = None
    return [str(raw)] if raw else []


# --------------------------------------------------------------------------- 会话


class AppLoginSession:
    """一个号码的 APP 短信登录流程（初始化 → 发码 → 提交验证码，可续期）。"""

    def __init__(self, *, session_factory=make_session, clock=time.monotonic,
                 device_id: str = "", xk: str = "null", cookie: str = "", phone: str = "",
                 refresh_token: str = "", validity_term: str | int = "", profile: dict | None = None,
                 refreshed_at: float = 0):
        self.session_factory = session_factory
        self.clock = clock
        self.device_id = (device_id or secrets.token_hex(8))[:16]
        self.xk = xk or "null"
        self.cookie = cookie or ""
        self.phone = phone or ""
        self.refresh_token = refresh_token or ""
        self.validity_term = validity_term or ""
        self.user_info: dict[str, Any] = dict(profile or {})
        self.app_authenticated = bool(self.cookie and self.phone)
        self.sms_sent_at = 0.0
        self.slider_required = False
        self.slider_challenge_id = ""
        self.slider_login_body: dict[str, Any] = {}
        self.initialized_at = 0.0
        self.refreshed_at = float(refreshed_at or 0)

    # ---- 信封
    def envelope(self, body: dict, *, login_component: bool = False) -> dict:
        authenticated = self.app_authenticated and bool(self.phone)
        value = {
            "ak": APP_AK, "cid": client_id(self.device_id), "ctid": client_id(self.device_id),
            "city": str(self.user_info.get("cityCode") or "") if authenticated else "",
            "prov": str(self.user_info.get("provinceCode") or "") if authenticated else "",
            "cv": APP_VERSION, "en": "0", "imei": "", "nt": "3",
            "packageName": APP_PACKAGE, "reqBody": body, "sb": "Xiaomi", "sn": "2210132C",
            "sp": "1080x2250", "st": "1", "sv": APP_ANDROID_RELEASE,
            "t": md5(self.cookie) if self.cookie else "",
            "tel": self.phone if authenticated else "99999999999", "xc": "A2081", "xk": self.xk,
        }
        if login_component:
            value.update(appKey="00000159", baseFrameVersion="0.0.1",
                         componentID="BI2021SA000055", componentVersion="2.0.0")
        return value

    def _call(self, path: str, body: dict) -> dict:
        url = APP_HOST + path
        data, headers = wire_request(url, self.envelope(body, login_component="/LN/" in path),
                                     xk=self.xk, cookie=self.cookie)
        client = self.session_factory()
        try:
            try:
                resp = client.post(url, data=data.encode("utf-8"), headers=headers, timeout=(10, 25),
                                   allow_redirects=False)
            except Exception as exc:  # noqa: BLE001 - 网络异常统一转成业务错误
                raise AppLoginError(f"连接中国移动 APP 网关失败：{type(exc).__name__}", "UPSTREAM_NETWORK") from exc
            status = int(getattr(resp, "status_code", 0) or 0)
            text = str(getattr(resp, "text", "") or "")
            pen = _header(resp, "x-pen")
            cookies = _set_cookies(resp)
        finally:
            try:
                client.close()
            except Exception:
                pass
        if status != 200:
            raise AppLoginError(f"中国移动 APP 网关返回 HTTP {status}", "UPSTREAM_HTTP")
        try:
            if pen == "2":
                text = aes_decrypt(text)
            elif pen == "14":
                text = aes_decrypt(text, RESPONSE_KEY_14, IV_14)
            value = json.loads(text)
        except (ValueError, TypeError) as exc:
            raise AppLoginError("中国移动 APP 网关响应无法解析", "UPSTREAM_FORMAT") from exc
        if not isinstance(value, dict):
            raise AppLoginError("中国移动 APP 网关响应格式不正确", "UPSTREAM_FORMAT")
        if cookies and str(value.get("retCode")) == "000000":
            self.cookie = merge_app_cookie(self.cookie, cookies)
        return value

    # ---- 响应
    def _capture_profile(self, value: dict) -> None:
        profile = value.get("rspBody") or {}
        if isinstance(profile, str):
            try:
                profile = json.loads(profile)
            except ValueError:
                profile = {}
        if not isinstance(profile, dict):
            return
        for key in ("provinceCode", "cityCode", "carrierOperator"):
            if key in profile:
                self.user_info[key] = profile[key]
        if profile.get("refreshToken"):
            self.refresh_token = str(profile["refreshToken"])
        if profile.get("validityTerm"):
            self.validity_term = str(profile["validityTerm"])
        if profile.get("cookie") and "JSESSIONID=" in str(profile["cookie"]):
            self.cookie = merge_app_cookie(self.cookie, [str(profile["cookie"])])

    @staticmethod
    def _require_success(value: dict, action: str) -> None:
        code = str(value.get("retCode", "unknown"))
        if code == "000000":
            return
        safe = code if re.fullmatch(r"[A-Za-z0-9_-]{1,32}", code) else "unknown"
        if code == "213010" and action == "登录":
            raise AppLoginError("短信验证码校验未通过（213010），请核对最近收到的验证码", safe)
        if code == SLIDER_REQUIRED_CODE:
            if action == "登录":
                raise AppLoginError(SLIDER_REQUIRED_MESSAGE, safe)
            raise AppLoginError(f"中国移动{action}要求额外安全验证（214100），本次操作未完成，请稍后重试", safe)
        if code in ("214101", "214102"):
            raise AppLoginError(f"中国移动 APP {action}未通过（{safe}），请稍后重试或在官方 APP 核对账号提示", safe)
        raise AppLoginError(f"中国移动{action}未通过（{safe}）", safe)

    # ---- 初始化
    def _initialization_body(self) -> dict:
        return {
            "ssk": client_id(self.device_id), "imei": "", "provinceCode": "", "cityCode": "",
            "channelCode": "A2081", "pkgName": APP_PACKAGE, "appName": APP_NAME,
            "androidId": self.device_id[:16], "oaid": "", "supportAppStore": 1, "supportDeepLink": 1,
            "supportQuickApp": 1, "mac": "00:00:00:00:00:00", "deviceType": "1",
            "deviceWidth": "1080", "deviceHeight": "2400", "density": "440", "deviceId": DEVICE_ID_HEX,
            "appVersion": APP_VERSION, "cellNums": "99999999999", "cellNum": "99999999999",
            "reqNumber": "1", "networkType": "3", "preloadNetworkType": "2", "recordFrequency": [],
        }

    def initialize(self) -> None:
        authenticated_cookie = self.cookie if self.app_authenticated else ""
        try:
            value = self._call(INIT_PATH, self._initialization_body())
        finally:
            if authenticated_cookie:
                self.cookie = authenticated_cookie
            elif not self.app_authenticated:
                self.cookie = ""
        self._require_success(value, "初始化")
        body = value.get("rspBody") or {}
        if isinstance(body, str):
            try:
                body = json.loads(body)
            except ValueError:
                body = {}
        if isinstance(body, dict) and body.get("ssv"):
            self.xk = str(body["ssv"])
        if not self.xk or self.xk == "null":
            raise AppLoginError("登录初始化缺少凭据，请稍后重试", "INIT_NO_XK")
        self.initialized_at = self.clock()

    # ---- 验证码
    def send_sms(self, phone: str) -> dict:
        if not re.fullmatch(r"1[3-9]\d{9}", phone or ""):
            raise AppLoginError("请输入正确的 11 位手机号", "PHONE_INVALID")
        now = self.clock()
        if self.sms_sent_at and now - self.sms_sent_at < SMS_COOLDOWN_SECONDS:
            wait = math.ceil(SMS_COOLDOWN_SECONDS - (now - self.sms_sent_at))
            raise AppLoginError(f"验证码已发送，请 {wait} 秒后再试", "SMS_COOLDOWN", retry_after=wait)
        if phone != self.phone or self.app_authenticated:
            self.cookie = ""
        self.app_authenticated = False
        self.phone = ""
        self.slider_required = False
        self.slider_challenge_id = ""
        self.slider_login_body = {}
        if not self.initialized_at or now - self.initialized_at > 600:
            self.initialize()
        # 记录发送时刻：网络超时也可能已下发短信，不自动重发
        self.sms_sent_at = now
        value = self._call(SEND_SMS_PATH, {"cellNum": phone, "pageUrl": "LL0001", "channelId": "1"})
        self._require_success(value, "发送验证码")
        self.phone = phone
        return {"retry_after": SMS_COOLDOWN_SECONDS, "message": "验证码已发送，请输入本次短信验证码"}

    def slider_challenge(self) -> dict | None:
        if self.slider_challenge_id and self.clock() - self.sms_sent_at < SMS_VALID_SECONDS:
            return {"id": self.slider_challenge_id, "app_id": LOGIN_CAPTCHA_APP_ID}
        return None

    def login(self, phone: str, code: str, *, risk_token: str = "", challenge_id: str = "") -> str:
        if not self.phone or phone != self.phone:
            raise AppLoginError("请先获取短信验证码（验证码 10 分钟内有效）", "SMS_EXPIRED")
        if self.app_authenticated and self.cookie:
            return self.cookie
        if self.clock() - self.sms_sent_at >= SMS_VALID_SECONDS:
            self.phone = ""
            self.slider_challenge_id = ""
            self.slider_login_body = {}
            raise AppLoginError("验证码已超过 10 分钟，请重新获取", "SMS_EXPIRED")
        if risk_token:
            if not self.slider_challenge_id or challenge_id != self.slider_challenge_id:
                raise AppLoginError("这次滑块验证已失效，请重新获取验证码后再试", "CAPTCHA_FLOW_CHANGED")
            body = {**self.slider_login_body, "riskToken": risk_token}
            # 先消费再提交：超时也不能重放
            self.slider_challenge_id = ""
            self.slider_login_body = {}
        else:
            if self.slider_required:
                if self.slider_challenge_id:
                    raise AppLoginError(SLIDER_REQUIRED_MESSAGE, SLIDER_REQUIRED_CODE, challenge=self.slider_challenge())
                raise AppLoginError("本次滑块登录已停止，请重新获取验证码后再试", SLIDER_REQUIRED_CODE)
            code = (code or "").strip()
            if not re.fullmatch(r"\d{6}", code):
                raise AppLoginError("请输入 6 位短信验证码", "SMS_INVALID")
            body = {"cellNum": encrypt_phone(phone), "verifyCode": code, "imei": "",
                    "sendSmsFlag": "0", "devToken": "", "pageUrl": "LL0001", "channelId": "1"}
        try:
            value = self._call(LOGIN_PATH, body)
        except AppLoginError as exc:
            if risk_token:
                raise AppLoginError("验证后的登录结果未确认，已停止重复提交；请稍后重新获取验证码再登录",
                                    "LOGIN_RESULT_UNKNOWN") from exc
            raise exc
        self.slider_required = str(value.get("retCode")) == SLIDER_REQUIRED_CODE
        if self.slider_required:
            if not risk_token:
                self.slider_challenge_id = secrets.token_urlsafe(24)
                self.slider_login_body = body
                raise AppLoginError(SLIDER_REQUIRED_MESSAGE, SLIDER_REQUIRED_CODE, challenge=self.slider_challenge())
            raise AppLoginError("官方未通过本次滑块验证，已停止继续提交；请重新获取验证码后再试", SLIDER_REQUIRED_CODE)
        self._require_success(value, "登录")
        if not self.cookie or "JSESSIONID=" not in self.cookie:
            if risk_token:
                self.slider_required = True
                raise AppLoginError("官方已处理验证后的登录，但未返回可核对的 APP 会话，已停止重复提交",
                                    "LOGIN_RESULT_UNKNOWN")
            raise AppLoginError("登录响应缺少 APP 会话，无法保存 App 身份", "COOKIE_MISSING")
        self.app_authenticated = True
        self._capture_profile(value)
        self.refreshed_at = time.time()
        return self.cookie

    # ---- 续期
    def refresh(self) -> str:
        if not self.cookie or not self.phone or "JSESSIONID=" not in self.cookie:
            raise AppLoginError("缺少 APP 登录态，请重新短信登录", "APP_LOGIN_REQUIRED", login_required=True)
        if not self.xk or self.xk == "null":
            self.initialize()
        value = self._call(REFRESH_PATH, {"cellNum": self.phone})
        code = str(value.get("retCode", "unknown"))
        if code == "410000" or code == "420000":
            if self.refresh_token:
                value = self._call(AUTH_REFRESH_PATH, {
                    "cellNum": encrypt_phone(self.phone), "imei": "", "devToken": "", "sendSmsFlag": "0",
                    "loginType": "80028" if "sessiontype=" in self.cookie.lower() else "60028",
                    "refreshToken": self.refresh_token, "pageUrl": "ZF10000", "channelId": "1",
                    "reqSource": "appStart",
                })
                code = str(value.get("retCode", "unknown"))
        if code != "000000":
            required = code in LOGIN_REQUIRED_CODES
            message = "APP 会话已过期，请重新短信登录" if required else "APP 会话续期暂未完成，稍后会自动重试"
            raise AppLoginError(f"{message}（{code}）", code, login_required=required)
        self._capture_profile(value)
        self.refreshed_at = time.time()
        self.app_authenticated = True
        return self.cookie

    # ---- 序列化
    def export(self) -> dict:
        return {
            "phone": self.phone, "cookie": self.cookie, "xk": self.xk, "device_id": self.device_id,
            "refresh_token": self.refresh_token, "validity_term": self.validity_term,
            "profile": dict(self.user_info), "refreshed_at": self.refreshed_at,
        }

    @classmethod
    def from_credential(cls, cred: dict, *, session_factory=make_session, clock=time.monotonic) -> "AppLoginSession":
        return cls(
            session_factory=session_factory, clock=clock,
            device_id=str(cred.get("device_id") or ""), xk=str(cred.get("xk") or "null"),
            cookie=str(cred.get("cookie") or ""), phone=str(cred.get("phone") or ""),
            refresh_token=str(cred.get("refresh_token") or ""),
            validity_term=cred.get("validity_term") or "",
            profile=dict(cred.get("profile") or {}), refreshed_at=float(cred.get("refreshed_at") or 0),
        )


class MobileAppLogin:
    """管理每个号码的 APP 短信登录流程（同一号码一个进行中的流程，60 秒冷却、验证码 10 分钟有效）。"""

    def __init__(self, *, session_factory=make_session, clock=time.monotonic):
        self.session_factory = session_factory
        self.clock = clock
        self.lock = threading.RLock()
        self.flows: dict[str, AppLoginSession] = {}

    def _flow(self, mobile: str) -> AppLoginSession:
        flow = self.flows.get(mobile)
        if flow is not None and not flow.app_authenticated and flow.sms_sent_at \
                and self.clock() - flow.sms_sent_at >= SMS_VALID_SECONDS:
            flow = None
        if flow is None:
            flow = AppLoginSession(session_factory=self.session_factory, clock=self.clock)
            self.flows[mobile] = flow
        return flow

    def send_sms(self, mobile: str) -> dict:
        with self.lock:
            return self._flow(mobile).send_sms(mobile)

    def login(self, mobile: str, code: str, *, risk_token: str = "", challenge_id: str = "") -> dict:
        with self.lock:
            flow = self.flows.get(mobile)
            if flow is None:
                raise AppLoginError("请先获取短信验证码（验证码 10 分钟内有效）", "SMS_EXPIRED")
            try:
                flow.login(mobile, code, risk_token=risk_token, challenge_id=challenge_id)
            except AppLoginError as exc:
                if exc.code == "SMS_EXPIRED":
                    self.flows.pop(mobile, None)
                raise
            cred = flow.export()
            cred["saved_at"] = now_iso()
            self.flows.pop(mobile, None)
            return cred

    def forget(self, mobile: str) -> None:
        with self.lock:
            self.flows.pop(mobile, None)
