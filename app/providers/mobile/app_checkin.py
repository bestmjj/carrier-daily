"""中国移动 APP 身份（channel=app）的「签到有礼」主签到（mark31）。

用 APP 登录 Cookie 走 qwhdsso 的 appTokenLogin 换活动会话：
  GET  活动入口 qwhdmark/1021122301        取页面里的 loginPath（/appTokenLogin?sid=...）
  POST /qwhdsso/appTokenLogin?sid=...      用 APP Cookie 换活动会话（token=JSESSIONID=...; UID=...; ticketID=...）
  POST api/mark/user/info                  核对渠道 channel == "app" 与号码
  POST api/mark/info/commonInfo            服务器时间 sysTime、isMark31
  POST api/mark/mark31/markstatus          本月签到日历（markstatus[] + userinfo.accumulateTimes）
  POST api/mark/mark31/domark {"date":…}   今日签到，随后重新查询确认
"""
from __future__ import annotations

import re
from datetime import datetime, timedelta, timezone

from .app_login import APP_VERSION
from .sms_login import MobileSmsError, make_session

APP_UA = ("Mozilla/5.0 (Linux; Android 16; 2210132C; wv) AppleWebKit/537.36 "
          "(KHTML, like Gecko) Version/4.0 Chrome/145.0.0.0 Mobile Safari/537.36 leadeon/12.5.6")
ENTRY = "https://wx.10086.cn/qwhdhub/qwhdmark/1021122301"
ORIGIN = "https://wx.10086.cn"
BASE = ORIGIN + "/qwhdhub/api/mark/"
READ_PATHS = {"user/info", "info/commonInfo", "mark31/markstatus"}
WRITE_PATHS = {"mark31/domark"}
_CN_TZ = timezone(timedelta(hours=8))

RESULT_MESSAGES = {
    "PRIZE_NO_STOCK": "本场奖品已抢完",
    "NOT_TIME_IN": "当前不在官方活动时间内",
    "PRIZE_LIMIT_DAY": "当天领取次数已用完",
    "PRIZE_LIMIT_WEEK": "本周领取次数已用完",
    "PRIZE_LIMIT_MONTH": "当月领取次数已用完",
    "PRIZE_RESTRIC_LIMIT": "官方领取次数已达上限",
    "WORK_ORDER_RESTRIC_LIMIT": "官方限制本次参与",
    "PRIZE_NO_CONFIG": "签到成功，今天暂无配置奖品",
    "PRIZE_ISSUE_FAILED": "奖品发放暂未完成，请在 APP 核实",
    "NET_ERROR": "官方服务繁忙，本次没有自动重发",
    "TRAFFIC_LIMITED": "当前参与用户太多啦，请稍后重试",
    "GWT_LIMITED": "当前参与用户太多啦，请稍后重试",
}


def _result_message(code: str, fallback: str) -> str:
    return RESULT_MESSAGES.get(code, fallback + "（" + str(code)[:60] + "）")


def _official_url(value: str, base: str = ENTRY) -> str:
    from urllib.parse import urljoin, urlsplit

    if not isinstance(value, str) or not value.strip():
        raise MobileSmsError("活动认证缺少跳转地址", "SSO_REDIRECT")
    try:
        target = urljoin(base, value.strip())
        parts = urlsplit(target)
    except ValueError as exc:
        raise MobileSmsError("活动认证返回了格式无效的跳转地址", "SSO_REDIRECT") from exc
    if parts.scheme == "https" and parts.netloc == "wx.10086.cn":
        return target
    raise MobileSmsError("活动认证返回了不支持的跳转地址（目标不是 wx.10086.cn）", "SSO_REDIRECT")


def _parse_server_time(value) -> datetime | None:
    if value in (None, ""):
        return None
    if isinstance(value, (int, float)) or (isinstance(value, str) and re.fullmatch(r"\d{10,13}", value.strip())):
        try:
            num = float(value)
        except (TypeError, ValueError):
            return None
        if num > 1e11:
            num /= 1000.0
        try:
            return datetime.fromtimestamp(num, _CN_TZ)
        except (OverflowError, OSError, ValueError):
            return None
    if isinstance(value, str):
        text = value.strip()
        for fmt in ("%Y-%m-%d %H:%M:%S", "%Y-%m-%d %H:%M:%S.%f", "%Y/%m/%d %H:%M:%S"):
            try:
                return datetime.strptime(text, fmt).replace(tzinfo=_CN_TZ)
            except ValueError:
                continue
        try:
            dt = datetime.fromisoformat(text.replace("Z", "+00:00"))
            return dt if dt.tzinfo else dt.replace(tzinfo=_CN_TZ)
        except ValueError:
            return None
    return None


class MobileAppCheckin:
    """APP 身份的签到有礼：status() 只读查询；signin() 查询 + 今日未签时提交 domark 并复核。"""

    def __init__(self, session_factory=make_session):
        self.session_factory = session_factory

    # ------------------------------------------------------------------ 会话
    def _client(self):
        client = self.session_factory()
        client.headers.update({"User-Agent": APP_UA, "Origin": ORIGIN, "Referer": ENTRY})
        return client

    def _follow(self, client, url: str, *, source: str = "活动认证", max_hops: int = 8):
        url = _official_url(url)
        for _ in range(max_hops):
            try:
                resp = client.get(url, timeout=(10, 25), allow_redirects=False)
            except Exception as exc:  # noqa: BLE001
                raise MobileSmsError(f"连接活动服务失败：{type(exc).__name__}", "UPSTREAM_NETWORK") from exc
            if resp.status_code in (301, 302, 303, 307, 308):
                url = _official_url(resp.headers.get("location", ""), url)
                continue
            if resp.status_code != 200:
                raise MobileSmsError(f"{source} HTTP {resp.status_code}", "UPSTREAM_HTTP")
            return resp
        raise MobileSmsError(f"{source}跳转次数过多", "SSO_REDIRECT")

    def _post_raw(self, client, path: str, body: dict | None = None) -> dict:
        if path not in READ_PATHS | WRITE_PATHS:
            raise ValueError("Unsupported app check-in request")
        headers = {
            "Content-Type": "application/json;charset=UTF-8",
            "x-requested-with": "XMLHttpRequest",
            "login-check": "1",
        }
        try:
            resp = client.post(BASE + path, json=body or {}, headers=headers, timeout=(10, 25),
                               allow_redirects=False)
        except Exception as exc:  # noqa: BLE001
            raise MobileSmsError(f"请求中断：{type(exc).__name__}", "UPSTREAM_NETWORK") from exc
        if resp.status_code == 401:
            raise MobileSmsError("活动会话未建立或已失效，请重新完成 App 登录", "ACTIVITY_LOGIN_REQUIRED")
        if resp.status_code != 200:
            raise MobileSmsError(f"官方服务暂不可用（HTTP {resp.status_code}）", "UPSTREAM_HTTP")
        try:
            value = resp.json()
        except ValueError as exc:
            raise MobileSmsError("官方响应格式异常", "UPSTREAM_FORMAT") from exc
        if not isinstance(value, dict):
            raise MobileSmsError("官方响应格式异常", "UPSTREAM_FORMAT")
        return value

    def _post(self, client, path: str, body: dict | None = None) -> dict:
        value = self._post_raw(client, path, body)
        code = value.get("code")
        if code == "GOTO_LOGIN":
            raise MobileSmsError("活动会话未建立或已失效，请重新完成 App 登录", "ACTIVITY_LOGIN_REQUIRED")
        if code != "SUCCESS":
            status = str(value.get("status") or code or "UPSTREAM_FAILED")
            raise MobileSmsError(_result_message(status, "官方暂未允许此操作"), status)
        return value.get("data") or {}

    def _authenticate(self, client, cred: dict, mobile: str) -> dict:
        cookie = str(cred.get("cookie") or "")
        phone = str(cred.get("phone") or mobile or "")
        if not cookie or "JSESSIONID=" not in cookie:
            raise MobileSmsError("缺少 APP 登录态，请重新完成 App 登录", "APP_LOGIN_REQUIRED")
        if not re.fullmatch(r"1[3-9]\d{9}", phone):
            raise MobileSmsError("APP 登录手机号无效，请重新完成 App 登录", "APP_LOGIN_REQUIRED")
        page = self._follow(client, ENTRY, source="活动入口")
        match = re.search(r"var\s+loginPath\s*=\s*['\"]([^'\"]+)['\"]", page.text or "")
        if not match or not match.group(1).startswith("/appTokenLogin?sid="):
            raise MobileSmsError("签到活动未返回 APP 登录入口，请稍后重试", "APP_SSO_ENTRY")
        profile = cred.get("profile") if isinstance(cred.get("profile"), dict) else {}
        try:
            resp = client.post(
                _official_url("/qwhdsso" + match.group(1)),
                json={
                    "jwtToken": None, "token": cookie,
                    "provinceCode": str(profile.get("provinceCode", "")),
                    "cityCode": str(profile.get("cityCode", "")),
                    "userCheckId": format(int(phone), "x"),
                    "carrierOperator": str(profile.get("carrierOperator") or "002"),
                    "appVersionCode": APP_VERSION, "took": 0,
                },
                timeout=(10, 25), allow_redirects=False,
            )
        except MobileSmsError:
            raise
        except Exception as exc:  # noqa: BLE001
            raise MobileSmsError(f"连接活动服务失败：{type(exc).__name__}", "UPSTREAM_NETWORK") from exc
        if resp.status_code != 200:
            raise MobileSmsError(f"APP 活动认证 HTTP {resp.status_code}", "APP_SSO_HTTP")
        try:
            sso = resp.json()
        except ValueError as exc:
            raise MobileSmsError("APP 活动认证响应格式无效", "APP_SSO_FORMAT") from exc
        if not isinstance(sso, dict) or sso.get("code") != "SUCCESS":
            code = str((sso or {}).get("code") or "UNKNOWN")[:24] if isinstance(sso, dict) else "UNKNOWN"
            raise MobileSmsError(f"APP 活动认证未通过（{code}）", "APP_SSO_FAILED")
        payload = sso.get("data")
        if not isinstance(payload, dict) or not isinstance(payload.get("url"), str):
            raise MobileSmsError("APP 活动认证响应格式无效", "APP_SSO_FORMAT")
        self._follow(client, payload["url"], source="APP 换票回调")
        identity = self._post(client, "user/info", {"appVersion": APP_VERSION, "miniVersion": ""})
        if not isinstance(identity, dict):
            raise MobileSmsError("签到活动身份响应格式无效", "UPSTREAM_FORMAT")
        mobile_field = str(identity.get("mobile") or "")
        masked = phone[:3] + "****" + phone[-4:]
        if re.fullmatch(r"1[3-9]\d{9}", mobile_field):
            same_phone = mobile_field == phone
        else:
            same_phone = identity.get("nickName") == masked
        if not same_phone:
            raise MobileSmsError("APP 活动身份与当前号码不一致，请重新完成 App 登录", "ACCOUNT_MISMATCH")
        if identity.get("channel") != "app":
            raise MobileSmsError("官方返回的渠道不是 App 身份，请重新完成 App 登录", "CHANNEL_MISMATCH")
        return identity

    # ------------------------------------------------------------------ 业务
    def _inspect(self, client) -> dict:
        common = self._post(client, "info/commonInfo")
        if not isinstance(common, dict):
            raise MobileSmsError("未取得官方签到配置", "UPSTREAM_FORMAT")
        if common.get("isMark31") not in (True, 1, "1"):
            raise MobileSmsError("当前 App 账号未开放本月签到日历（isMark31=false）", "ACTIVITY_UNAVAILABLE")
        now = _parse_server_time(common.get("sysTime"))
        if now is None:
            raise MobileSmsError("未取得官方服务器时间，本次未提交", "SERVER_TIME_MISSING")
        month = self._post(client, "mark31/markstatus")
        if (not isinstance(month, dict) or not isinstance(month.get("markstatus"), list)
                or not isinstance(month.get("userinfo"), dict)):
            raise MobileSmsError("未取得本月签到记录", "UPSTREAM_FORMAT")
        today = now.strftime("%Y%m%d")
        day = next((item for item in month["markstatus"]
                    if isinstance(item, dict) and str(item.get("date")) == today), None)
        if day is None or str(day.get("status")) not in ("0", "1"):
            raise MobileSmsError("未取得今天的签到状态，本次未提交", "TODAY_STATE_MISSING")
        signed = str(day.get("status")) == "1"
        raw_count = month["userinfo"].get("accumulateTimes")
        try:
            count = int(raw_count) if raw_count is not None else None
        except (TypeError, ValueError):
            count = None
        return {"today_signed": signed, "month_count": count, "today": today, "server_time": now.isoformat()}

    def status(self, cred: dict, mobile: str = "") -> dict:
        client = self._client()
        try:
            self._authenticate(client, cred, mobile)
            return self._inspect(client)
        finally:
            try:
                client.close()
            except Exception:
                pass

    def signin(self, cred: dict, mobile: str = "") -> dict:
        client = self._client()
        try:
            self._authenticate(client, cred, mobile)
            state = self._inspect(client)
            if state["today_signed"]:
                return {**state, "result": "already", "prize": "", "prize_note": ""}
            response = self._post_raw(client, "mark31/domark", {"date": state["today"]})
            after = self._inspect(client)
            if after["today_signed"]:
                data = response.get("data") if isinstance(response.get("data"), dict) else {}
                prize = data.get("markPrize") if isinstance(data.get("markPrize"), dict) else {}
                name = str(prize.get("name") or prize.get("prizeName") or "")[:60]
                status = str(response.get("status") or response.get("code") or "")
                note = "今日奖品未发放或已抢完" if status in ("PRIZE_NO_CONFIG", "PRIZE_NO_STOCK") else ""
                return {**after, "result": "ok", "prize": name, "prize_note": note}
            code = str(response.get("status") or response.get("code") or "UNKNOWN")
            safe = code if re.fullmatch(r"[A-Za-z0-9_]{1,40}", code) else "SIGN_FAILED"
            raise MobileSmsError(_result_message(code, "官方尚未确认签到成功"), safe)
        finally:
            try:
                client.close()
            except Exception:
                pass
