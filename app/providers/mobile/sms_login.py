"""中国移动（wx.10086.cn 微门户「签到有礼」网页渠道）短信登录 + 每日签到。

2026-12 起该活动（qwhdmark/1021122301）只允许「微信内浏览器」渠道（wechat）：
非微信 UA 访问活动页会被 302 到 h.app.coc.10086.cn 的 App 拉端页，网页登录后 singleAuth 也只会返回
"30011"（去 App）；必须用微信 UA 走微信授权短信回退入口，登录后会话渠道为 "wechat"。

协议与流程对照官方登录页当前脚本（mainSignInMin20261219.js）与开源项目 QC514/cmcc_workspace：
  1) GET  https://wx.10086.cn/qwhdsso/login?dlwmh=true&actUrl=<活动页>（微信 UA）
        → /website/bind/bindAccount/new → 302 微信 OAuth（open.weixin.qq.com，redirect_uri 回到 bindAccount/new）
        → 微信环境取 redirect_uri，换回普通 UA 打开，取页面 csrf / reqTmp 与 URL 上 redirectUrl / bindSource
  2) POST /website/bind/sendMsg            {telephone: AES(手机号), riskToken: ""}   (csrf-token / reqTmp 头)
  3) POST /website/bind/bindAccount/new    {telephone, password: AES(验证码), pwdType:"02", checkCtrol:1,
                                            bindSource, sourcePage:"WMH_登录", ys, ysTitle, constId}  (JSON)
  4) POST /website/api/singleAuth?redirectSource=...&redirectUrl=...  (reqTmp 头)  → wmhToken 或 "30011"(去 App)
  5) GET  <redirectUrl>&wmhToken=...（微信 UA）→ 下发活动会话 Cookie（QWHD_SESSION_TOKEN 等）
  6) POST /qwhdhub/api/mark/user/info      → 校验号码与渠道 channel == "wechat"
签到：POST .../info/prizeInfo 查进度；POST .../do/mark 签到；再查 prizeInfo 核实。
AES-128-CBC，PKCS7，输出大写十六进制；响应可能是 JSON，也可能是十六进制密文 / JSON 字符串密文。
"""

from __future__ import annotations

import json
import math
import os
import re
import threading
import time
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any
from urllib.parse import parse_qs, urlencode, urljoin, urlsplit

from Crypto.Cipher import AES
from Crypto.Util.Padding import pad, unpad

ENTRY = "https://wx.10086.cn/qwhdhub/qwhdmark/1021122301"
ORIGIN = "https://wx.10086.cn"
BASE = ORIGIN + "/qwhdhub/api/mark/"
WECHAT_UA = (
    "Mozilla/5.0 (Linux; Android 16; 2210132C; wv) AppleWebKit/537.36 "
    "(KHTML, like Gecko) Version/4.0 Chrome/133.0.6943.143 Mobile Safari/537.36 "
    "MicroMessenger/8.0.63 WeChat/arm64 Weixin NetType/WIFI Language/zh_CN"
)
# 打开「短信绑号页」时用普通浏览器 UA（官方脚本在微信 OAuth 回退后也会切回普通 UA 取登录页）
WEB_UA = (
    "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
    "(KHTML, like Gecko) Chrome/130.0.0.0 Safari/537.36"
)
KEY, IV = b"1234123412ABCDEF", b"ABCDEF1234123412"
READ_PATHS = {"user/info", "info/commonInfo", "info/prizeInfo"}
CHANNEL = "wechat"
APP_ONLY_CODE = "30011"
_CN_TZ = timezone(timedelta(hours=8))


class MobileSmsError(RuntimeError):
    def __init__(self, message: str, code: str = "MOBILE_ERROR", *, retry_after: int = 0,
                 challenge: dict | None = None):
        super().__init__(message)
        self.code = code
        self.retry_after = retry_after
        # APP 登录触发官方滑块（214100）时附带 challenge：{id, app_id}，供网页内嵌官方验证组件
        self.challenge = challenge


# --------------------------------------------------------------------------- 工具


def now_iso() -> str:
    return datetime.now(_CN_TZ).isoformat(timespec="seconds")


def mask_mobile(mobile: str) -> str:
    m = (mobile or "").strip()
    return f"{m[:3]}****{m[-4:]}" if len(m) == 11 else (m or "未知号码")


def encrypt(value: str) -> str:
    cipher = AES.new(KEY, AES.MODE_CBC, IV)
    return cipher.encrypt(pad(str(value).encode("utf-8"), 16)).hex().upper()


def decrypt(value: str) -> str:
    cipher = AES.new(KEY, AES.MODE_CBC, IV)
    return unpad(cipher.decrypt(bytes.fromhex(value)), 16).decode("utf-8")


def make_session():
    """优先用 curl_cffi 模拟 Chrome TLS 指纹；没装则退回 requests。"""
    try:
        from curl_cffi import requests as cffi_requests  # type: ignore

        return cffi_requests.Session(impersonate="chrome")
    except Exception:
        import requests

        return requests.Session()


def _header(resp: Any, name: str) -> str:
    headers = getattr(resp, "headers", None) or {}
    try:
        val = headers.get(name)
        if val is None:
            val = headers.get(name.lower()) or headers.get(name.title())
        return str(val or "")
    except Exception:
        return ""


def _official_host(host: str) -> bool:
    """中国移动官方域名（含 wx.10086.cn、h.app.coc.10086.cn 等 *.10086.cn 子域）。"""
    h = (host or "").lower().rstrip(".")
    return h == "10086.cn" or h.endswith(".10086.cn")


def _url(value: str, base: str = ENTRY) -> str:
    value = urljoin(base, value)
    parsed = urlsplit(value)
    host = (parsed.hostname or "").lower()
    if parsed.scheme == "https" and _official_host(host) and not parsed.username and not parsed.password:
        return value
    if host == "open.weixin.qq.com":
        raise MobileSmsError(
            f"官方避开了短信登录页、跳到了微信授权（{host}），未取得活动会话", "WECHAT_AUTH_REQUIRED"
        )
    raise MobileSmsError(
        f"官方登录跳转到了非预期地址（{parsed.hostname or parsed.scheme or '未知地址'}），已停止", "LOGIN_ENTRY"
    )


def _follow(client: Any, url: str, max_hops: int = 8, *, sms_fallback: bool = False) -> tuple[Any, str]:
    for _ in range(max_hops):
        url = _url(url)
        resp = client.get(url, timeout=(10, 25), allow_redirects=False)
        if resp.status_code in (301, 302, 303, 307, 308):
            location = urljoin(url, _header(resp, "location"))
            parsed = urlsplit(location)
            if sms_fallback and parsed.scheme == "https" and parsed.netloc == "open.weixin.qq.com":
                # 微信环境入口会先跳官方微信 OAuth，redirect_uri 才是网页短信登录页
                location = _url(parse_qs(parsed.query).get("redirect_uri", [""])[0])
                if urlsplit(location).path != "/website/bind/bindAccount/new":
                    raise MobileSmsError("官方未返回短信登录入口，未发送验证码", "LOGIN_ENTRY")
                client.headers["User-Agent"] = WEB_UA
                sms_fallback = False
            url = _url(location, url)
            continue
        if resp.status_code != 200:
            raise MobileSmsError(f"官方登录入口暂不可用（HTTP {resp.status_code}）", "LOGIN_ENTRY")
        return resp, url
    raise MobileSmsError("官方登录跳转未完成，请重试", "LOGIN_ENTRY")


def _json(resp: Any) -> dict:
    if resp.status_code == 401:
        raise MobileSmsError("该渠道会话已失效，请重新短信登录", "ACTIVITY_LOGIN_REQUIRED")
    if resp.status_code != 200:
        raise MobileSmsError(f"官方服务暂不可用（HTTP {resp.status_code}）", "UPSTREAM_HTTP")
    try:
        try:
            value = resp.json()
        except ValueError:
            raw = (resp.text or "").strip()
            if not re.fullmatch(r"(?:[0-9a-fA-F]{32})+", raw):
                raise
            value = json.loads(decrypt(raw))
        if isinstance(value, str):
            value = json.loads(decrypt(value))
    except (ValueError, TypeError) as exc:
        raise MobileSmsError("官方响应格式变化，请稍后重试", "UPSTREAM_FORMAT") from exc
    if not isinstance(value, dict):
        raise MobileSmsError("官方未返回完整业务结果", "UPSTREAM_FORMAT")
    return value


def _identity(data: Any, mobile: str, expected_channel: str = CHANNEL) -> dict:
    if not isinstance(data, dict):
        raise MobileSmsError("未取得该渠道身份，请重新登录", "UPSTREAM_FORMAT")
    got, nick = str(data.get("mobile") or ""), data.get("nickName")
    masked = mobile[:3] + "****" + mobile[-4:]
    if re.fullmatch(r"1[3-9]\d{9}", got):
        same = got == mobile
    else:
        same = (bool(got) and got == masked) or (bool(nick) and str(nick) == masked)
    if not same:
        raise MobileSmsError("官方返回的号码与当前账号不一致，未保存登录", "ACCOUNT_MISMATCH")
    if data.get("channel") != expected_channel:
        raise MobileSmsError(
            f"官方返回登录渠道 {str(data.get('channel') or '未知')[:40]}，与当前渠道（{expected_channel}）不一致，未保存", "CHANNEL_MISMATCH"
        )
    return data


def session_cookies(client: Any) -> dict[str, str]:
    try:
        data = client.cookies.get_dict()
        if isinstance(data, dict):
            return {str(k): str(v) for k, v in data.items()}
    except Exception:
        pass
    return {}


def new_client(cookies: dict[str, str], session_factory=make_session, user_agent: str = WECHAT_UA):
    client = session_factory()
    client.headers.update({"User-Agent": user_agent, "Origin": ORIGIN, "Referer": ENTRY})
    for name, value in (cookies or {}).items():
        if not name or not value:
            continue
        try:
            client.cookies.set(name, value, domain=".10086.cn", path="/")
        except Exception:
            try:
                client.cookies.set(name, value)
            except Exception:
                pass
    return client


# --------------------------------------------------------------------------- 凭据存储


class MobileCredentialStore:
    """data/state/mobile.json：每账号的 wx.10086.cn 活动会话 Cookie。写入权限 0600。"""

    def __init__(self, path: Path):
        self.path = Path(path)
        self._lock = threading.RLock()

    def _load(self) -> dict:
        try:
            data = json.loads(self.path.read_text(encoding="utf-8"))
        except Exception:
            return {"version": 1, "credentials": {}}
        if not isinstance(data, dict) or not isinstance(data.get("credentials"), dict):
            return {"version": 1, "credentials": {}}
        return data

    def _save(self, data: dict) -> None:
        self.path.parent.mkdir(parents=True, exist_ok=True)
        tmp = self.path.with_suffix(self.path.suffix + f".tmp{os.getpid()}")
        fd = os.open(str(tmp), os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
        try:
            with os.fdopen(fd, "w", encoding="utf-8") as fh:
                fh.write(json.dumps(data, ensure_ascii=False, indent=2))
        finally:
            try:
                os.chmod(tmp, 0o600)
            except OSError:
                pass
        os.replace(str(tmp), str(self.path))
        try:
            os.chmod(self.path, 0o600)
            os.chmod(self.path.parent, 0o700)
        except OSError:
            pass

    def get(self, mobile: str) -> dict | None:
        with self._lock:
            cred = self._load()["credentials"].get(mobile)
            return dict(cred) if isinstance(cred, dict) else None

    def save(self, mobile: str, cred: dict) -> None:
        with self._lock:
            data = self._load()
            data["credentials"][mobile] = dict(cred)
            self._save(data)

    def delete(self, mobile: str) -> bool:
        with self._lock:
            data = self._load()
            existed = data["credentials"].pop(mobile, None) is not None
            if existed:
                self._save(data)
            return existed

    def accounts(self) -> list[str]:
        with self._lock:
            return sorted(self._load()["credentials"].keys())


# --------------------------------------------------------------------------- 短信登录


class MobileSmsLogin:
    """网页渠道短信验证码登录（每个号码一个登录流，60 秒冷却，10 分钟有效）。"""

    def __init__(self, *, session_factory=make_session, clock=time.monotonic, channel: str = CHANNEL,
                 user_agent: str = WECHAT_UA):
        self.session_factory = session_factory
        self.clock = clock
        self.channel = channel
        self.user_agent = user_agent
        self.lock = threading.RLock()
        self.flows: dict[str, dict] = {}

    def _begin(self, mobile: str) -> dict:
        client = self.session_factory()
        client.headers.update({"User-Agent": self.user_agent, "Referer": ENTRY, "Origin": ORIGIN})
        try:
            resp, url = _follow(
                client,
                ORIGIN + "/qwhdsso/login?" + urlencode({"dlwmh": "true", "actUrl": ENTRY}),
                sms_fallback=self.channel == "wechat",
            )
            text = resp.text or ""
            csrf = re.search(r"\bcsrf\s*=\s*['\"]([^'\"]+)['\"]", text)
            template = re.search(r"\breqTmp\s*=\s*['\"]([^'\"]+)['\"]", text)
            params = parse_qs(urlsplit(url).query)
            redirect = (params.get("redirectUrl") or [""])[0]
            if not csrf or not template or params.get("redirectSource") != ["SSO_YQS"] or not redirect:
                raise MobileSmsError("官方网页登录规则已变化，未发送验证码", "LOGIN_ENTRY")
            redirect = _url(redirect)
            if urlsplit(redirect).path != "/qwhdsso/redirect":
                raise MobileSmsError("官方登录返回了其他活动入口，未发送验证码", "LOGIN_ENTRY")
            bind_source = (params.get("bindSource") or [""])[0]
            if not bind_source and params.get("activityId"):
                bind_source = "A" + params["activityId"][0]
            return {
                "client": client,
                "mobile": mobile,
                "headers": {"csrf-token": csrf.group(1), "reqTmp": template.group(1)},
                "redirect": redirect,
                "bind_source": bind_source,
                "created_at": self.clock(),
                "sent_at": None,
                "sms_sent": False,
            }
        except BaseException:
            try:
                client.close()
            except Exception:
                pass
            raise

    def _drop_flow(self, mobile: str) -> None:
        flow = self.flows.pop(mobile, None)
        if flow:
            try:
                flow["client"].close()
            except Exception:
                pass

    def send_sms(self, mobile: str) -> dict:
        with self.lock:
            now = self.clock()
            flow = self.flows.get(mobile)
            if flow and flow["sent_at"] is not None and now - flow["sent_at"] < 60:
                wait = math.ceil(60 - (now - flow["sent_at"]))
                raise MobileSmsError(f"验证码已发送，请 {wait} 秒后再试", "SMS_COOLDOWN", retry_after=wait)
            if flow is None or now - flow["created_at"] >= 600:
                if flow:
                    try:
                        flow["client"].close()
                    except Exception:
                        pass
                flow = self._begin(mobile)
                self.flows[mobile] = flow
            flow["sent_at"] = now
            try:
                resp = flow["client"].post(
                    ORIGIN + "/website/bind/sendMsg",
                    data={"telephone": encrypt(mobile), "riskToken": ""},
                    headers=flow["headers"],
                    timeout=(10, 25),
                    allow_redirects=False,
                )
                value = _json(resp)
            except MobileSmsError:
                raise
            except Exception as exc:
                raise MobileSmsError(f"发送验证码请求失败：{type(exc).__name__}", "UPSTREAM_NETWORK") from exc
            if str(value.get("status")) != "0":
                code = str(value.get("status") or "SMS_FAILED")
                raise MobileSmsError(f"官方未允许发送验证码（{code}），请稍后再试", code)
            flow["sms_sent"] = True
            return {"retry_after": 60, "message": "验证码已发送，请输入本次短信验证码"}

    def login(self, mobile: str, code: str) -> dict:
        code = (code or "").strip()
        if not re.fullmatch(r"\d{6}", code):
            raise MobileSmsError("请输入 6 位短信验证码", "SMS_INVALID")
        with self.lock:
            flow = self.flows.get(mobile)
            now = self.clock()
            if not flow or not flow["sms_sent"] or now - flow["created_at"] >= 600:
                raise MobileSmsError("请先获取短信验证码（验证码 10 分钟内有效）", "SMS_EXPIRED")
            client = flow["client"]
            try:
                resp = client.post(
                    ORIGIN + "/website/bind/bindAccount/new",
                    json={
                        "telephone": encrypt(mobile),
                        "password": encrypt(code),
                        "pwdType": "02",
                        "checkCtrol": 1,
                        "bindSource": flow["bind_source"],
                        "sourcePage": "WMH_登录",
                        "ys": "",
                        "ysTitle": "",
                        "constId": "",
                    },
                    headers=flow["headers"],
                    timeout=(10, 25),
                    allow_redirects=False,
                )
                value = _json(resp)
                if str(value.get("status")) != "0":
                    c = str(value.get("status") or "LOGIN_FAILED")
                    msg = {
                        "6002": "验证码已过期，请重新获取",
                        "6001": "验证码有误，请核对后输入",
                        "6005": "验证码有误，请核对后输入",
                        "6006": "验证码错误次数过多，请重新获取",
                        "2046": "官方已锁定该号码，请勿反复尝试",
                        "8009": "官方已锁定该号码，请勿反复尝试",
                    }.get(c, f"该渠道登录未完成（{c}）")
                    raise MobileSmsError(msg, c)
                resp = client.post(
                    ORIGIN + "/website/api/singleAuth",
                    params={"redirectSource": "SSO_YQS", "redirectUrl": flow["redirect"]},
                    headers={"reqTmp": flow["headers"]["reqTmp"]},
                    timeout=(10, 25),
                    allow_redirects=False,
                )
                if resp.status_code != 200:
                    raise MobileSmsError(f"网页登录完成，但活动换票未完成（HTTP {resp.status_code}），请重新登录", "SSO_FAILED")
                token = (resp.text or "").strip()
                if token.startswith('"'):
                    token = json.loads(token)
                if token == APP_ONLY_CODE:
                    raise MobileSmsError(
                        "官方把本次登录引到中国移动 App（30011），网页渠道未签发活动会话；请稍后重试",
                        "APP_ONLY",
                    )
                if not isinstance(token, str) or not token or token.startswith(("<", "{", "[")):
                    raise MobileSmsError("官方未返回活动换票令牌", "SSO_FAILED")
                client.headers["User-Agent"] = self.user_agent
                landing_error = ""
                try:
                    _follow(client, flow["redirect"] + "&" + urlencode({"wmhToken": token}))
                except MobileSmsError as exc:
                    # 落地页再跳微信授权 / 第三方域名，不代表活动会话没下发；不跟随，改用 user/info 核对身份
                    landing_error = str(exc)
                except Exception as exc:  # noqa: BLE001 - 落地页网络异常同样以 user/info 结果为准
                    landing_error = f"连接活动页失败（{type(exc).__name__}）"
                try:
                    info = _json(
                        client.post(
                            BASE + "user/info",
                            json={},
                            headers={"Content-Type": "application/json;charset=UTF-8", "login-check": "1"},
                            timeout=(10, 25),
                            allow_redirects=False,
                        )
                    )
                    if info.get("code") != "SUCCESS":
                        raise MobileSmsError("该渠道认证未完成，请重新登录", "ACTIVITY_LOGIN_REQUIRED")
                    _identity(info.get("data"), mobile, self.channel)
                except MobileSmsError as exc:
                    if landing_error:
                        raise MobileSmsError(
                            f"短信验证已通过，但进入活动页跳转异常：{landing_error}；且活动会话未取得（{exc}），请重试",
                            exc.code or "LOGIN_ENTRY",
                        ) from exc
                    raise
            except MobileSmsError:
                raise
            except Exception as exc:
                raise MobileSmsError(f"连接官方登录服务失败：{type(exc).__name__}", "UPSTREAM_NETWORK") from exc
            cookies = session_cookies(client)
            if not cookies:
                raise MobileSmsError("登录成功但未取得会话 Cookie，请重试", "COOKIE_MISSING")
            try:
                client.close()
            except Exception:
                pass
            self.flows.pop(mobile, None)
            return {"mobile": mobile, "cookies": cookies, "saved_at": now_iso(), "channel": self.channel}

    def forget(self, mobile: str) -> None:
        with self.lock:
            self._drop_flow(mobile)


# --------------------------------------------------------------------------- 签到


class MobileWebCheckin:
    def __init__(self, session_factory=make_session, channel: str = CHANNEL, user_agent: str = WECHAT_UA):
        self.session_factory = session_factory
        self.channel = channel
        self.user_agent = user_agent

    def _post(self, client: Any, path: str) -> dict:
        if path not in READ_PATHS | {"do/mark"}:
            raise ValueError("Unsupported web check-in request")
        resp = client.post(
            BASE + path,
            json={},
            headers={
                "Content-Type": "application/json;charset=UTF-8",
                "x-requested-with": "XMLHttpRequest",
                "login-check": "1",
            },
            timeout=(10, 25),
            allow_redirects=False,
        )
        value = _json(resp)
        if value.get("code") == "GOTO_LOGIN":
            raise MobileSmsError("该渠道会话已失效，请在管理页面重新短信登录", "ACTIVITY_LOGIN_REQUIRED")
        if value.get("code") != "SUCCESS":
            code = str(value.get("status") or value.get("code") or "UPSTREAM_FAILED")
            msg = {
                "PRIZE_NO_CONFIG": "签到成功，官方未配置今日奖品",
                "USER_LIMITED": "官方限制该号码参与",
                "NOT_TIME_IN": "当前不在该渠道的活动时间内",
                "PRIZE_LIMIT_DAY": "今日领取次数已用完，请核实今日签到记录",
            }.get(code, f"官方暂未允许此操作（{code[:40]}）")
            raise MobileSmsError(msg, code)
        return value.get("data") or {}

    def _inspect(self, client: Any, mobile: str) -> dict:
        _identity(self._post(client, "user/info"), mobile, self.channel)
        progress = self._post(client, "info/prizeInfo")
        if not isinstance(progress, dict) or "todayMarked" not in progress:
            raise MobileSmsError("官方未返回完整的签到进度", "PROGRESS_MISSING")
        today = bool(progress.get("todayMarked"))
        try:
            marked = int(progress.get("markedTimes") or 0)
            total = int(progress.get("totalMarkTimes") or 0)
        except (TypeError, ValueError):
            raise MobileSmsError("官方签到进度格式异常", "PROGRESS_MISSING")
        prizes: list[dict] = []
        for item in progress.get("prizes") or []:
            if isinstance(item, dict):
                prizes.append({
                    "name": str(item.get("name") or item.get("prizeName") or "")[:80],
                    "status": str(item.get("status") or "")[:40],
                })
        return {
            "today_signed": today,
            "marked_times": marked,
            "total_times": total,
            "cycle_complete": total > 0 and marked >= total,
            "prizes": prizes,
        }

    def status(self, cookies: dict[str, str], mobile: str) -> dict:
        client = new_client(cookies, self.session_factory, self.user_agent)
        try:
            return self._inspect(client, mobile)
        finally:
            try:
                client.close()
            except Exception:
                pass

    def signin(self, cookies: dict[str, str], mobile: str) -> dict:
        client = new_client(cookies, self.session_factory, self.user_agent)
        try:
            state = self._inspect(client, mobile)
            if state["today_signed"] or state["cycle_complete"]:
                state["result"] = "already"
                return state
            self._post(client, "do/mark")
            try:
                state = self._inspect(client, mobile)
            except MobileSmsError as exc:
                raise MobileSmsError("签到已提交，但核实进度失败，不会重复提交", "RESULT_UNCERTAIN") from exc
            if not state["today_signed"]:
                raise MobileSmsError("签到已提交，官方进度尚未更新，不会重复提交", "RESULT_UNCERTAIN")
            state["result"] = "ok"
            return state
        finally:
            try:
                client.close()
            except Exception:
                pass
