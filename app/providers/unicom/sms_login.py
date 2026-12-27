"""中国联通 App 短信验证码登录 + 登录态保活（ecs_token / token_online）。

协议链路（2026-12 联通 App，对齐开源实现 china-unicom-rs 与 xy1195051907/unicom_login）：
  1) POST https://m.client.10010.com/mobileService/sendRadomNum.htm   下发短信随机码
  2) 若返回图形验证码挑战（ECS1164 / ECS99999 等）：
       在浏览器里完成腾讯验证码（登录网页内置挂件）→
       POST https://loginxhm.10010.com/login-web/v1/chartCaptcha/validateTencentCaptcha
       换 resultToken → 带 resultToken 重发 1)
  3) POST https://m.client.10010.com/mobileService/radomLogin.htm     短信验证码登录
       → token_online + Cookie(JUT / ecs_token / ecs_acc)
  4) POST https://m.client.10010.com/mobileService/onLine.htm
       用 token_online 换新的 ecs_token 并轮换 token_online（之后按间隔重复 4 完成保活）

凭据只保存在 data/state/unicom.json（0600），日志与推送里不打印原文。
"""

from __future__ import annotations

import base64
import json
import os
import secrets
import time
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any

import requests
from Crypto.Cipher import PKCS1_v1_5
from Crypto.PublicKey import RSA

SEND_SMS_URL = "https://m.client.10010.com/mobileService/sendRadomNum.htm"
SMS_LOGIN_URL = "https://m.client.10010.com/mobileService/radomLogin.htm"
ONLINE_URL = "https://m.client.10010.com/mobileService/onLine.htm"
CAPTCHA_VALIDATE_URL = "https://loginxhm.10010.com/login-web/v1/chartCaptcha/validateTencentCaptcha"

TENCENT_CAPTCHA_APP_ID = "195809716"
CLIENT_VERSION = "android@11.0800"
DEVICE_MODEL = "M2007J3SC"
DEVICE_BRAND = "Xiaomi"
DEFAULT_APP_ID = "ChinaunicomMobileBusiness"

# 1024-bit RSA 公钥（PKCS#1 v1.5），联通 App 登录请求用
LOGIN_PUB_DER_B64 = (
    "MIGfMA0GCSqGSIb3DQEBAQUAA4GNADCBiQKBgQDc+CZK9bBA9IU+gZUOc6FUGu7y"
    "O9WpTNB0PzmgFBh96Mg1WrovD1oqZ+eIF4LjvxKXGOdI79JRdve9NPhQo07+uqGQ"
    "gE4imwNnRx7PFtCRryiIEcUoavuNtuRVoBAm6qdB0SrctgaqGfLgKvZHOnwTjyNq"
    "jBUxzMeQlEC2czEMSwIDAQAB"
)
_APP_ID_TAIL = (
    "912d306b5053abf90c7ebbb695887bc870ae0706d573c348539c26c5c0a878641fcc0d3e90acb"
    "9be1e6ef858a59af546f3c826988332376b7d18c8ea2398ee3a9c3db947e2471d32a49612"
)
COOKIE_KEEP = ("JUT", "ecs_token", "ecs_acc")
_CN_TZ = timezone(timedelta(hours=8))


class UnicomSmsError(RuntimeError):
    """短信登录 / 刷新过程中的可读错误。"""


# --------------------------------------------------------------------------- 工具


def now_iso() -> str:
    return datetime.now(_CN_TZ).isoformat(timespec="seconds")


def parse_iso(value: str) -> datetime | None:
    raw = (value or "").strip()
    if not raw:
        return None
    try:
        dt = datetime.fromisoformat(raw.replace("Z", "+00:00"))
    except ValueError:
        return None
    if dt.tzinfo is None:
        dt = dt.replace(tzinfo=_CN_TZ)
    return dt


def generate_app_id() -> str:
    """160 位十六进制 appId（与 App 的 appId 模板同形状）。"""
    digits = [secrets.choice("0123456789") for _ in range(5)]
    out = f"{digits[0]}f{digits[1]}af{digits[2]}{digits[3]}ad{digits[4]}{_APP_ID_TAIL}"
    if len(out) != 160:  # pragma: no cover - 模板长度自检
        raise UnicomSmsError(f"appId 模板长度异常: {len(out)}")
    return out


def rsa_encrypt(value: str, pub_der_b64: str = LOGIN_PUB_DER_B64) -> str:
    """RSA PKCS#1 v1.5 加密后 Base64（每次随机填充，结果不固定）。"""
    key = RSA.import_key(base64.b64decode(pub_der_b64))
    cipher = PKCS1_v1_5.new(key)
    enc = cipher.encrypt(str(value).encode("utf-8"))
    if not enc:
        raise UnicomSmsError("RSA 加密失败")
    return base64.b64encode(enc).decode("ascii")


def user_agent(mobile: str) -> str:
    return (
        "Mozilla/5.0 (Linux; Android 13; "
        f"{DEVICE_MODEL} Build/TKQ1.220829.002; wv) AppleWebKit/537.36 (KHTML, like Gecko) "
        "Version/4.0 Chrome/107.0.5304.141 Mobile Safari/537.36; "
        f"unicom{{version:{CLIENT_VERSION},desmobile:{mobile}}}; "
        f"devicetype{{deviceBrand:{DEVICE_BRAND},deviceModel:{DEVICE_MODEL}}};{{yw_code:}}"
    )


def local_timestamp() -> str:
    return datetime.now(_CN_TZ).strftime("%Y%m%d%H%M%S")


def _message(payload: dict) -> str:
    for key in ("dsc", "msg", "desc", "rsp_desc"):
        val = payload.get(key)
        if isinstance(val, str) and val.strip():
            return val.strip()
    return ""


def _code(payload: dict) -> str:
    for key in ("code", "rsp_code"):
        val = payload.get(key)
        if val is not None and str(val).strip() != "":
            return str(val).strip()
    return ""


def parse_set_cookie_lines(resp: Any) -> list[str]:
    """尽量从响应对象里取回原始 Set-Cookie 行（requests / 测试假对象都兼容）。"""
    raw = getattr(resp, "raw", None)
    hdrs = getattr(raw, "headers", None)
    if hdrs is not None and hasattr(hdrs, "getlist"):
        try:
            return [v for v in hdrs.getlist("Set-Cookie") if v]
        except Exception:
            pass
    headers = getattr(resp, "headers", None)
    if headers is not None and hasattr(headers, "get_all"):
        try:
            return [v for v in (headers.get_all("Set-Cookie") or []) if v]
        except Exception:
            pass
    if isinstance(headers, dict):
        val = headers.get("Set-Cookie") or headers.get("set-cookie") or []
        return [v for v in (val if isinstance(val, list) else [val]) if v]
    return []


def cookie_jar_from_response(resp: Any, payload: dict | None = None) -> dict[str, str]:
    """Set-Cookie 头 + 响应体里可能出现的 JUT / ecs_token / ecs_acc 合并成 cookie 字典。"""
    jar: dict[str, str] = {}
    for line in parse_set_cookie_lines(resp):
        pair = line.split(";", 1)[0]
        if "=" in pair:
            k, v = pair.split("=", 1)
            if k.strip() and v.strip():
                jar[k.strip()] = v.strip()
    if isinstance(payload, dict):
        for key in COOKIE_KEEP:
            val = payload.get(key)
            if isinstance(val, str) and val.strip():
                v = val.strip()
                if v.startswith(f"{key}="):
                    v = v[len(key) + 1:]
                jar[key] = v
    return jar


def cookie_string(jar: dict[str, str]) -> str:
    """只保留鉴权相关的三个键，顺序固定 JUT / ecs_token / ecs_acc。"""
    return "; ".join(f"{k}={jar[k]}" for k in COOKIE_KEEP if jar.get(k))


def merge_cookie(old_cookie: str, new_jar: dict[str, str]) -> str:
    jar: dict[str, str] = {}
    for kv in (old_cookie or "").split(";"):
        if "=" in kv:
            k, v = kv.split("=", 1)
            jar[k.strip()] = v.strip()
    jar.update({k: v for k, v in new_jar.items() if v})
    return cookie_string(jar)


def mask_mobile(mobile: str) -> str:
    m = (mobile or "").strip()
    return f"{m[:3]}****{m[-4:]}" if len(m) == 11 else (m or "未知号码")


# --------------------------------------------------------------------------- 存储


class CredentialStore:
    """data/state/unicom.json：每账号的设备指纹 + 登录态。写入权限 0600。"""

    def __init__(self, path: Path):
        self.path = Path(path)

    # -- 读写 --------------------------------------------------------------
    def _load(self) -> dict:
        try:
            data = json.loads(self.path.read_text(encoding="utf-8"))
        except FileNotFoundError:
            return {"version": 1, "devices": {}, "credentials": {}}
        except Exception:
            return {"version": 1, "devices": {}, "credentials": {}}
        if not isinstance(data, dict):
            return {"version": 1, "devices": {}, "credentials": {}}
        data.setdefault("version", 1)
        data.setdefault("devices", {})
        data.setdefault("credentials", {})
        if not isinstance(data["devices"], dict):
            data["devices"] = {}
        if not isinstance(data["credentials"], dict):
            data["credentials"] = {}
        return data

    def _save(self, data: dict) -> None:
        self.path.parent.mkdir(parents=True, exist_ok=True)
        tmp = self.path.with_suffix(self.path.suffix + f".tmp{os.getpid()}")
        payload = json.dumps(data, ensure_ascii=False, indent=2)
        fd = os.open(str(tmp), os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
        try:
            with os.fdopen(fd, "w", encoding="utf-8") as fh:
                fh.write(payload)
        finally:
            try:
                os.chmod(tmp, 0o600)
            except OSError:
                pass
        os.replace(str(tmp), str(self.path))
        try:
            os.chmod(self.path, 0o600)
        except OSError:
            pass
        try:
            os.chmod(self.path.parent, 0o700)
        except OSError:
            pass

    # -- 设备指纹 ----------------------------------------------------------
    def device(self, mobile: str) -> dict[str, str]:
        """同一账号固定一台「虚拟设备」：重复登录不会越注册越多。"""
        data = self._load()
        dev = data["devices"].get(mobile)
        if not isinstance(dev, dict) or not dev.get("device_id") or not dev.get("app_id"):
            dev = {"device_id": secrets.token_hex(16), "app_id": generate_app_id()}
            data["devices"][mobile] = dev
            self._save(data)
        return dict(dev)

    # -- 登录态 ------------------------------------------------------------
    def get(self, mobile: str) -> dict | None:
        cred = self._load()["credentials"].get(mobile)
        return dict(cred) if isinstance(cred, dict) else None

    def save(self, mobile: str, cred: dict) -> None:
        data = self._load()
        data["credentials"][mobile] = dict(cred)
        self._save(data)

    def drop(self, mobile: str) -> bool:
        data = self._load()
        existed = data["credentials"].pop(mobile, None) is not None
        if existed:
            self._save(data)
        return existed

    def delete_account(self, mobile: str) -> None:
        data = self._load()
        data["credentials"].pop(mobile, None)
        data["devices"].pop(mobile, None)
        self._save(data)

    def accounts(self) -> list[str]:
        return sorted(self._load()["credentials"].keys())


# --------------------------------------------------------------------------- 客户端


@dataclass
class _HttpResult:
    payload: dict
    jar: dict[str, str]


class UnicomSmsClient:
    """联通短信登录与 onLine 刷新（纯 HTTP，无浏览器）。"""

    def __init__(self, timeout: float = 20.0, session: Any | None = None):
        self.timeout = timeout
        self.session = session or requests.Session()

    # -- 底层 --------------------------------------------------------------
    def _post_form(self, url: str, form: dict[str, str], mobile: str, op: str) -> _HttpResult:
        headers = {
            "User-Agent": user_agent(mobile),
            "Content-Type": "application/x-www-form-urlencoded",
            "X-Requested-With": "com.sinovatech.unicom.ui",
        }
        try:
            resp = self.session.post(url, data=form, headers=headers, timeout=self.timeout)
        except Exception as exc:
            raise UnicomSmsError(f"{op} 网络异常：{type(exc).__name__}: {exc}") from exc
        status = int(getattr(resp, "status_code", 200) or 200)
        text = getattr(resp, "text", "") or ""
        if not (200 <= status < 300):
            raise UnicomSmsError(f"{op} 失败：HTTP {status}（可能被风控或网络异常，稍后再试）")
        try:
            payload = resp.json()
        except Exception as exc:
            raise UnicomSmsError(
                f"{op} 返回非 JSON（长度 {len(text)}，可能 IP 被风控或接口变更）：{text[:120]!r}"
            ) from exc
        if not isinstance(payload, dict):
            raise UnicomSmsError(f"{op} 返回结构异常（不是 JSON 对象）")
        jar = cookie_jar_from_response(resp, payload)
        return _HttpResult(payload=payload, jar=jar)

    # -- 1) 发送短信验证码 -------------------------------------------------
    def send_code(self, mobile: str, device: dict[str, str], result_token: str = "") -> dict[str, Any]:
        form = {
            "isFirstInstall": "1",
            "simCount": "1",
            "yw_code": "",
            "deviceOS": "android13",
            "mobile": rsa_encrypt(mobile),
            "netWay": "Wifi",
            "loginCodeLen": "6",
            "deviceId": device["device_id"],
            "deviceCode": device["device_id"],
            "version": CLIENT_VERSION,
            "send_flag": "",
            "resultToken": (result_token or "").strip(),
            "keyVersion": "",
            "provinceChanel": "general",
            "appId": device["app_id"],
            "deviceModel": DEVICE_MODEL,
            "androidId": device["device_id"][:16],
            "deviceBrand": DEVICE_BRAND,
            "timestamp": local_timestamp(),
        }
        res = self._post_form(SEND_SMS_URL, form, mobile, "发送短信验证码")
        code, msg = _code(res.payload), _message(res.payload)
        if code in ("0", "0000") or res.payload.get("status") == "success":
            return {"status": "sent", "message": msg or "验证码已发送", "challenge_mobile": ""}
        if code in ("ECS99998", "ECS99999", "ECS1164") or "ECS1164" in msg or "图形验证码" in msg:
            challenge = str(res.payload.get("mobile") or "").strip()
            if not challenge:
                raise UnicomSmsError(f"需要图形验证码但未返回挑战参数（code={code or '-'} {msg}）")
            return {
                "status": "captcha_required",
                "message": msg or "需要完成图形验证码",
                "challenge_mobile": challenge,
            }
        raise UnicomSmsError(f"发送短信验证码失败：code={code or '-'} {msg}".strip())

    # -- 2) 图形验证码校验 -------------------------------------------------
    def validate_captcha(self, device: dict[str, str], challenge_mobile: str, ticket: str, rand_str: str) -> str:
        if not (challenge_mobile and ticket and rand_str):
            raise UnicomSmsError("图形验证码参数不完整")
        body = {
            "seq": secrets.token_hex(16),
            "captchaType": "10",
            "mobile": challenge_mobile,
            "ticket": ticket,
            "randStr": rand_str,
            "imei": device["device_id"],
        }
        headers = {
            "Content-Type": "application/json",
            "Origin": "https://img.client.10010.com",
            "Referer": "https://img.client.10010.com/loginRisk/index.html",
        }
        try:
            resp = self.session.post(CAPTCHA_VALIDATE_URL, json=body, headers=headers, timeout=self.timeout)
        except Exception as exc:
            raise UnicomSmsError(f"图形验证码校验网络异常：{type(exc).__name__}: {exc}") from exc
        status = int(getattr(resp, "status_code", 200) or 200)
        if not (200 <= status < 300):
            raise UnicomSmsError(f"图形验证码校验失败：HTTP {status}")
        try:
            payload = resp.json()
        except Exception as exc:
            raise UnicomSmsError("图形验证码校验返回非 JSON") from exc
        code, msg = _code(payload or {}), _message(payload or {})
        if code not in ("0", "0000"):
            raise UnicomSmsError(f"图形验证码校验未通过：code={code or '-'} {msg}".strip())
        data = payload.get("data") if isinstance(payload.get("data"), dict) else {}
        token = str((data or {}).get("resultToken") or payload.get("resultToken") or "").strip()
        if not token:
            raise UnicomSmsError("图形验证码校验通过但未返回 resultToken")
        return token

    # -- 3) 短信验证码登录 -------------------------------------------------
    def login(self, mobile: str, device: dict[str, str], sms_code: str) -> dict[str, Any]:
        code_str = (sms_code or "").strip()
        if not (4 <= len(code_str) <= 8 and code_str.isdigit()):
            raise UnicomSmsError("短信验证码应为 4~8 位数字")
        form = {
            "isFirstInstall": "1",
            "simCount": "1",
            "yw_code": "",
            "loginStyle": "0",
            "isRemberPwd": "true",
            "deviceOS": "android13",
            "mobile": rsa_encrypt(mobile),
            "netWay": "Wifi",
            "version": CLIENT_VERSION,
            "deviceId": device["device_id"],
            "password": rsa_encrypt(code_str),
            "keyVersion": "",
            "provinceChanel": "general",
            "appId": device["app_id"],
            "deviceModel": DEVICE_MODEL,
            "androidId": device["device_id"][:16],
            "deviceBrand": DEVICE_BRAND,
            "timestamp": local_timestamp(),
        }
        res = self._post_form(SMS_LOGIN_URL, form, mobile, "短信验证码登录")
        code, msg = _code(res.payload), _message(res.payload)
        if code not in ("0", "0000"):
            hint = "（验证码错误或已过期）" if code in ("1", "2", "3", "1001", "0001") or "验证码" in msg else ""
            raise UnicomSmsError(f"短信登录失败：code={code or '-'} {msg}{hint}".strip())
        token_online = str(res.payload.get("token_online") or res.jar.get("token_online") or "").strip()
        if not token_online:
            raise UnicomSmsError("短信登录成功但响应里没有 token_online")
        app_id = str(res.payload.get("appId") or "").strip() or device["app_id"]
        stamp = now_iso()
        jar = res.jar
        return {
            "mobile": mobile,
            "token_online": token_online,
            "app_id": app_id,
            "cookie": cookie_string(jar),
            "ecs_token": jar.get("ecs_token", ""),
            "device_id": device["device_id"],
            "captured_at": stamp,
            "updated_at": stamp,
            "last_refresh_at": "",
            "invalidat": str(res.payload.get("invalidat") or ""),
        }

    # -- 4) 用 token_online 刷新 ecs_token / 轮换 token_online --------------
    def refresh(self, cred: dict[str, Any]) -> dict[str, Any]:
        token_online = str(cred.get("token_online") or "").strip()
        if not token_online:
            raise UnicomSmsError("缺少 token_online，无法刷新")
        app_id = str(cred.get("app_id") or "").strip() or DEFAULT_APP_ID
        errors: list[str] = []
        for variant in ("iphone", "android"):
            try:
                return self._refresh_once(cred, variant, token_online, app_id)
            except UnicomSmsError as exc:
                errors.append(f"{variant}: {exc}")
        raise UnicomSmsError("刷新登录态失败（" + "；".join(errors) + "）")

    def _refresh_once(self, cred: dict[str, Any], variant: str, token_online: str, app_id: str) -> dict[str, Any]:
        mobile = str(cred.get("mobile") or "")
        device_id = str(cred.get("device_id") or "")
        if variant == "iphone":
            form = {"appId": app_id, "token_online": token_online, "version": "iphone_c@9.0100"}
        else:
            form = {
                "isFirstInstall": "1",
                "netWay": "Wifi",
                "version": "android@11.0000",
                "token_online": token_online,
                "provinceChanel": "general",
                "deviceModel": DEVICE_MODEL,
                "step": "dingshi",
                "androidId": device_id[:16],
                "reqtime": str(int(time.time() * 1000)),
                "appId": app_id,
            }
        res = self._post_form(ONLINE_URL, form, mobile, "刷新登录态")
        code, msg = _code(res.payload), _message(res.payload)
        if code not in ("0", "0000"):
            raise UnicomSmsError(f"code={code or '-'} {msg}".strip())
        jar = res.jar
        new_token = str(res.payload.get("token_online") or jar.get("token_online") or token_online).strip()
        new_cookie = merge_cookie(str(cred.get("cookie") or ""), jar)
        new_ecs = jar.get("ecs_token") or str(cred.get("ecs_token") or "")
        if not new_ecs:
            raise UnicomSmsError("返回成功但没有 ecs_token")
        stamp = now_iso()
        out = dict(cred)
        out.update(
            {
                "mobile": mobile,
                "token_online": new_token,
                "app_id": app_id,
                "cookie": new_cookie,
                "ecs_token": new_ecs,
                "device_id": device_id,
                "updated_at": stamp,
                "last_refresh_at": stamp,
                "refresh_variant": variant,
            }
        )
        invalidat = res.payload.get("invalidat")
        if isinstance(invalidat, str) and invalidat.strip():
            out["invalidat"] = invalidat.strip()
        return out


# --------------------------------------------------------------------------- 供 provider 使用的高层函数


def refresh_due(cred: dict[str, Any], interval_hours: float, now: datetime | None = None) -> bool:
    """登录态是否到了该刷新的时候（默认 12 小时；无时间戳时视为到期）。"""
    if interval_hours <= 0:
        return False
    stamp = parse_iso(str(cred.get("last_refresh_at") or "")) or parse_iso(str(cred.get("updated_at") or ""))
    if stamp is None:
        return True
    now = now or datetime.now(_CN_TZ)
    return (now - stamp) >= timedelta(hours=interval_hours)


def complete_login(
    store: CredentialStore,
    client: UnicomSmsClient,
    mobile: str,
    sms_code: str,
) -> dict[str, Any]:
    """验证码登录并立刻换一次 ecs_token，保存到 store。返回保存后的登录态。"""
    device = store.device(mobile)
    cred = client.login(mobile, device, sms_code)
    try:
        cred = client.refresh(cred)
    except UnicomSmsError:
        # 刷新失败时至少保留登录响应里的 ecs_token；刷新下次运行再试
        if not cred.get("ecs_token"):
            raise
        cred["last_refresh_at"] = ""
    store.save(mobile, cred)
    return cred
