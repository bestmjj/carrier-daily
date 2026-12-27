"""内置 Web 管理台：浏览器里添加号码、获取短信验证码、登录、查看状态。

只监听在容器内网卡，通过 docker compose 的端口映射暴露成 http://<服务器IP>:8788。
可选 WEB_ACCESS_KEY：设置后所有 API 需要请求头 X-Access-Key（页面会提示输入一次并记住）。
"""

from __future__ import annotations

import json
import re
import traceback
import urllib.error
import urllib.request
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from typing import Any, Callable, Iterable
from urllib.parse import parse_qs, urlsplit

from .. import __version__
from ..providers.base import CarrierProvider
from .config import CoreConfig
from .logbook import LogBook
from .risk import RiskAlerter
from .webpage import INDEX_HTML, LOGIN_CAPTCHA_HTML

PROVIDER_DESC = {
    "unicom": "短信登录一次即可覆盖：签到区 · 任务中心 · 月签 · 通通乡村 · 福利商城九宫格 · 好运开转 等任务",
    "mobile": "wx.10086.cn「签到有礼」：短信登录做网页渠道每日签到；账号行点「App 登录」可再加 App 版签到（本月签到日历 / App 奖品池）",
}
MAX_BODY = 64 * 1024
ACTION_CN = {
    "send": "获取验证码",
    "captcha": "图形验证码校验",
    "login": "短信登录",
    "remove": "删除账号",
    "app_send": "App 获取验证码",
    "app_login": "App 短信登录",
    "pause": "暂停账号",
    "resume": "恢复账号",
}

# 官方登录滑块（风控 214100）组件：只代理固定的官方验证域，供登录弹窗内嵌使用
VERIFY_UPSTREAM = "https://yxfk.market.chinamobile.com:8081/"
VERIFY_ORIGIN = "https://login.10086.cn"
MAX_VERIFY_BYTES = 4 * 1024 * 1024
_VERIFY_API_RE = re.compile(r"mgt/decision-captcha/api/(?:v1|v2|v3)")
_VERIFY_RESOURCE_RE = re.compile(r"[A-Za-z0-9_./-]+")


class _NoRedirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):  # noqa: D401 - 阻止跟随跳转
        return None


_NO_REDIRECT_OPENER = urllib.request.build_opener(_NoRedirect)


class WebContext:
    def __init__(
        self,
        core: CoreConfig,
        providers: Iterable[CarrierProvider],
        *,
        run_now: Callable[[set[str] | None], bool],
        refresh: Callable[[], list[str]],
        next_run_text: Callable[[], str],
        log: Callable[[str], None] = lambda _msg: None,
        risk: RiskAlerter | None = None,
    ):
        self.core = core
        self.by_key: dict[str, CarrierProvider] = {p.key: p for p in providers if getattr(p, "login_web", False)}
        self.run_now = run_now
        self.refresh = refresh
        self.next_run_text = next_run_text
        self.log = log
        self.risk = risk or RiskAlerter(core, log)
        self.access_key = str(getattr(core, "web_access_key", "") or "").strip()
        self.logbook = LogBook(core.data_dir, getattr(core, "log_keep_days", 14))

    # ------------------------------------------------------------------ 数据
    def state_payload(self) -> dict[str, Any]:
        provs: list[dict[str, Any]] = []
        for key, p in self.by_key.items():
            try:
                rows = p.web_accounts()
            except Exception as exc:  # noqa: BLE001 - 页面展示不能因单个 provider 失败而整体 500
                self.log(f"[web] provider {key} web_accounts 失败: {type(exc).__name__}: {exc}")
                rows = []
            provs.append({
                "key": key,
                "name": p.name,
                "desc": PROVIDER_DESC.get(key, ""),
                "accounts": rows,
                "logged_in": sum(1 for r in rows if r.get("logged_in")),
                "paused": sum(1 for r in rows if r.get("paused")),
                "risk_count": sum(1 for r in rows if r.get("risk")),
            })
        run_at_text = " / ".join(f"{h:02d}:{m:02d}" for h, m in self.core.run_at)
        try:
            next_text = self.next_run_text()
        except Exception:
            next_text = ""
        return {
            "ok": True,
            "version": __version__,
            "run_at_text": run_at_text,
            "next_run": next_text,
            "push_mode": self.core.push_mode,
            "providers": provs,
        }

    def logs_payload(self, day: str = "", limit: str = "400") -> dict[str, Any]:
        try:
            n = int(limit)
        except (TypeError, ValueError):
            n = 400
        return self.logbook.read(day or None, n)

    def dispatch(self, action: str, payload: dict[str, Any]) -> dict[str, Any]:
        if action == "state":
            return self.state_payload()
        if action == "run":
            provider_key = str(payload.get("provider") or "").strip()
            mobile = str(payload.get("mobile") or "").strip()
            only: set[str] | None = None
            if provider_key or mobile:
                provider = self.by_key.get(provider_key)
                if provider is None:
                    return {"ok": False, "message": "未知运营商"}
                if not mobile:
                    return {"ok": False, "message": "缺少要执行的手机号"}
                acc = next((a for a in provider.accounts if a.mobile == mobile), None)
                if acc is None:
                    return {"ok": False, "message": "未找到该账号，可能已被删除，请刷新页面"}
                if provider.is_paused(mobile):
                    return {"ok": False, "message": f"账号 {acc.index} {acc.masked_mobile} 已暂停，请先点「恢复」后再执行"}
                only = {mobile}
                scope = f"{provider.name} 账号{acc.index} {acc.masked_mobile}"
                started = bool(self.run_now(only))
                return {
                    "ok": True,
                    "started": started,
                    "message": f"已开始执行 {scope}，完成后写入日志" if started
                    else "已有一轮任务正在执行，请等它结束后再试",
                }
            started = bool(self.run_now(None))
            return {
                "ok": True,
                "started": started,
                "message": "已开始执行一轮，完成后按 PUSH_MODE 推送并写入日志" if started
                else "已有一轮任务正在执行，请稍候（完成后会推送）",
            }
        if action == "refresh":
            lines = self.refresh() or []
            return {"ok": True, "lines": [str(x) for x in lines]}
        if action in ("pause", "resume"):
            provider = self.by_key.get(str(payload.get("provider") or ""))
            if provider is None:
                return {"ok": False, "message": "未知运营商"}
            mobile = str(payload.get("mobile") or "").strip()
            acc = next((a for a in provider.accounts if a.mobile == mobile), None)
            if acc is None:
                return {"ok": False, "message": "未找到该账号，可能已被删除，请刷新页面"}
            paused = action == "pause"
            changed = provider.set_paused(mobile, paused)
            if not paused:
                self.risk.book.clear(provider.key, mobile)
            label = f"{provider.name} 账号{acc.index} {acc.masked_mobile}"
            self.log(f"[web] {ACTION_CN[action]}：{label}" + ("" if changed else "（状态未变）"))
            if paused:
                msg = f"已暂停 {label}：后续定时/单账号执行与保活都会跳过，恢复前不再请求该账号"
            else:
                msg = f"已恢复 {label}：下次执行与保活将重新包含该账号"
            return {"ok": True, "message": msg, "paused": paused, "changed": changed}
        if action in ("send", "captcha", "login", "remove", "app_send", "app_login"):
            provider = self.by_key.get(str(payload.get("provider") or ""))
            if provider is None:
                return {"ok": False, "message": "未知运营商"}
            mobile = str(payload.get("mobile") or "").strip()
            if action == "send":
                name = str(payload.get("name") or "").strip()
                result_token = str(payload.get("result_token") or "").strip()
                result = provider.web_send_sms(mobile, name, result_token)  # type: ignore[attr-defined]
            elif action == "captcha":
                fn = getattr(provider, "web_captcha", None)
                if fn is None:
                    return {"ok": False, "message": "该运营商不需要图形验证码"}
                result = fn(
                    mobile,
                    str(payload.get("challenge_mobile") or "").strip(),
                    str(payload.get("ticket") or "").strip(),
                    str(payload.get("randstr") or "").strip(),
                )
            elif action == "login":
                result = provider.web_login(mobile, str(payload.get("code") or "").strip())  # type: ignore[attr-defined]
            elif action == "app_send":
                fn = getattr(provider, "web_app_send_sms", None)
                if fn is None:
                    return {"ok": False, "message": "该运营商不支持 App 登录"}
                result = fn(mobile, str(payload.get("name") or "").strip())
            elif action == "app_login":
                fn = getattr(provider, "web_app_login", None)
                if fn is None:
                    return {"ok": False, "message": "该运营商不支持 App 登录"}
                result = fn(
                    mobile,
                    str(payload.get("code") or "").strip(),
                    str(payload.get("risk_token") or "").strip(),
                    str(payload.get("challenge_id") or "").strip(),
                )
            else:
                result = provider.web_remove_account(mobile)  # type: ignore[attr-defined]
            # 把失败（以及登录/删除成功）写进运行日志，便于事后排查（不含验证码）
            if isinstance(result, dict):
                label = ACTION_CN.get(action, action)
                if not result.get("ok"):
                    self.log(f"[web] {provider.name} {label}未成功：{result.get('message') or '未知原因'}")
                    if action in ("send", "login", "app_send", "app_login", "captcha"):
                        self.risk.alert(
                            provider.key, provider.name, mobile,
                            str(result.get("code") or ""), str(result.get("message") or ""),
                            source=f"管理台·{label}",
                        )
                elif action in ("login", "remove", "app_login"):
                    self.log(f"[web] {provider.name} {label}成功：{result.get('message') or ''}")
                    if action in ("login", "app_login"):
                        # 重新登录成功后清除旧的风控标记（如 214100 滑块已人工通过）
                        self.risk.book.clear(provider.key, mobile)
            return result
        return {"ok": False, "message": f"未知操作: {action[:20]}"}


class _Handler(BaseHTTPRequestHandler):
    server_version = "CarrierDailyWeb/1.0"
    ctx: WebContext = None  # type: ignore[assignment]

    # ------------------------------------------------------------------ 基础
    def log_message(self, fmt: str, *args: Any) -> None:  # noqa: A003 - 静默默认访问日志
        return None

    def _send(self, status: int, body: bytes, ctype: str, extra: dict[str, str] | None = None,
              *, frame: str = "DENY", csp: str = "") -> None:
        self.send_response(status)
        self.send_header("Content-Type", ctype)
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Cache-Control", "no-store")
        self.send_header("X-Content-Type-Options", "nosniff")
        self.send_header("X-Frame-Options", frame)
        self.send_header("Referrer-Policy", "no-referrer")
        if csp:
            self.send_header("Content-Security-Policy", csp)
        for k, v in (extra or {}).items():
            self.send_header(k, v)
        self.end_headers()
        try:
            self.wfile.write(body)
        except (BrokenPipeError, ConnectionResetError):
            pass

    def _json(self, status: int, data: dict[str, Any]) -> None:
        body = json.dumps(data, ensure_ascii=False).encode("utf-8")
        self._send(status, body, "application/json; charset=utf-8")

    def _authorized(self, query: dict[str, list[str]]) -> bool:
        key = self.ctx.access_key
        if not key:
            return True
        got = (self.headers.get("X-Access-Key") or "").strip()
        if not got:
            got = (query.get("key") or [""])[0].strip()
        return got == key

    # ------------------------------------------------------------------ GET
    def do_GET(self) -> None:  # noqa: N802
        parts = urlsplit(self.path)
        path = parts.path
        query = parse_qs(parts.query)
        if path in ("/", "/index.html"):
            self._send(200, INDEX_HTML.encode("utf-8"), "text/html; charset=utf-8")
            return
        if path == "/login-captcha.html":
            # 登录弹窗内嵌的官方滑块承载页（同源 iframe，允许被本页嵌套）
            self._send(200, LOGIN_CAPTCHA_HTML.encode("utf-8"), "text/html; charset=utf-8",
                       frame="SAMEORIGIN", csp="frame-ancestors 'self'")
            return
        if path.startswith("/login-verification/"):
            self._proxy_verification(path[len("/login-verification/"):], parts.query)
            return
        if path == "/api/state":
            if not self._authorized(query):
                self._json(401, {"ok": False, "message": "需要访问口令"})
                return
            try:
                self._json(200, self.ctx.dispatch("state", {}))
            except Exception as exc:  # noqa: BLE001
                self._fail("state", exc)
            return
        if path == "/api/logs":
            if not self._authorized(query):
                self._json(401, {"ok": False, "message": "需要访问口令"})
                return
            try:
                day = (query.get("day") or [""])[0].strip()
                limit = (query.get("limit") or ["400"])[0].strip()
                self._json(200, self.ctx.logs_payload(day, limit))
            except Exception as exc:  # noqa: BLE001
                self._fail("logs", exc)
            return
        if path == "/favicon.ico":
            self._send(204, b"", "image/x-icon")
            return
        self._json(404, {"ok": False, "message": "未找到"})

    # ------------------------------------------------------------------ 登录滑块代理
    def _same_origin(self, origin: str) -> bool:
        host = (self.headers.get("Host") or "").strip()
        return bool(host) and origin in (f"http://{host}", f"https://{host}")

    def _proxy_verification(self, resource: str, query: str) -> None:
        """把登录弹窗里的官方滑块组件请求转发到固定官方验证域（不携带本地 Cookie）。"""
        if (not _VERIFY_RESOURCE_RE.fullmatch(resource or "")
                or any(part in ("", ".", "..") for part in resource.split("/"))):
            self._json(404, {"ok": False, "message": "验证资源地址无效"})
            return
        origin = (self.headers.get("Origin") or "").strip()
        if origin and not self._same_origin(origin):
            self._json(403, {"ok": False, "message": "拒绝跨站调用"})
            return
        is_captcha = resource.startswith("mgt/decision-captcha/")
        is_device = resource == "mgt/decision-engine/udid/m1"
        is_api = bool(_VERIFY_API_RE.fullmatch(resource))
        if not (is_captcha or is_device):
            self._json(404, {"ok": False, "message": "不支持的验证资源"})
            return
        if is_api and self.command != "POST":
            self._json(405, {"ok": False, "message": "验证资源不支持此请求方式"})
            return
        if is_device and self.command not in ("GET", "POST"):
            self._json(405, {"ok": False, "message": "验证资源不支持此请求方式"})
            return
        headers = {
            "Origin": VERIFY_ORIGIN,
            "Referer": VERIFY_ORIGIN + "/",
            "User-Agent": self.headers.get("User-Agent") or "",
        }
        for name in ("Content-Type", "Accept"):
            if self.headers.get(name):
                headers[name] = self.headers[name]
        if is_device:
            for name in ("appId", "param"):
                if self.headers.get(name):
                    headers[name] = self.headers[name]
        body = None
        if self.command == "POST":
            try:
                length = int(self.headers.get("Content-Length") or 0)
            except ValueError:
                length = 0
            if length < 0 or length > MAX_VERIFY_BYTES:
                self._json(413, {"ok": False, "message": "验证请求过大"})
                return
            body = self.rfile.read(length) if length else b""
        url = VERIFY_UPSTREAM + resource + ("?" + query if query else "")
        req = urllib.request.Request(url, data=body, method=self.command, headers=headers)
        try:
            with _NO_REDIRECT_OPENER.open(req, timeout=20) as resp:
                status = int(resp.status)
                ctype = resp.headers.get("Content-Type") or "application/octet-stream"
                data = resp.read(MAX_VERIFY_BYTES + 1)
        except urllib.error.HTTPError as exc:
            status = int(exc.code)
            ctype = (exc.headers.get("Content-Type") if exc.headers else "") or "application/json"
            try:
                data = exc.read(MAX_VERIFY_BYTES + 1)
            except Exception:  # noqa: BLE001
                data = b""
        except Exception as exc:  # noqa: BLE001
            self._json(502, {"ok": False, "message": f"连接官方验证服务失败：{type(exc).__name__}"})
            return
        if 300 <= status < 400:
            self._json(502, {"ok": False, "message": "官方验证服务返回了不支持的跳转"})
            return
        if len(data) > MAX_VERIFY_BYTES:
            self._json(502, {"ok": False, "message": "官方验证服务响应超出允许大小"})
            return
        self._send(status, data, ctype)

    # ------------------------------------------------------------------ POST
    def do_POST(self) -> None:  # noqa: N802
        parts = urlsplit(self.path)
        query = parse_qs(parts.query)
        path = parts.path
        if path.startswith("/login-verification/"):
            # 滑块组件从 iframe 里直接 POST 官方验证接口，不走 /api/ 访问口令
            self._proxy_verification(path[len("/login-verification/"):], parts.query)
            return
        if not path.startswith("/api/"):
            self._json(404, {"ok": False, "message": "未找到"})
            return
        if not self._authorized(query):
            self._json(401, {"ok": False, "message": "需要访问口令"})
            return
        action = path[len("/api/"):].strip("/")
        if action not in ("send", "captcha", "login", "remove", "run", "refresh", "app_send", "app_login",
                          "pause", "resume"):
            self._json(404, {"ok": False, "message": "未找到"})
            return
        try:
            length = int(self.headers.get("Content-Length") or 0)
        except ValueError:
            length = 0
        if length < 0 or length > MAX_BODY:
            self._json(413, {"ok": False, "message": "请求体过大"})
            return
        raw = self.rfile.read(length) if length else b""
        payload: dict[str, Any] = {}
        if raw:
            try:
                parsed = json.loads(raw.decode("utf-8"))
            except (ValueError, UnicodeDecodeError):
                self._json(400, {"ok": False, "message": "请求格式应为 JSON"})
                return
            if not isinstance(parsed, dict):
                self._json(400, {"ok": False, "message": "请求格式应为 JSON 对象"})
                return
            payload = parsed
        if "mobile" in payload and not isinstance(payload["mobile"], str):
            payload["mobile"] = str(payload["mobile"])
        try:
            result = self.ctx.dispatch(action, payload)
        except Exception as exc:  # noqa: BLE001
            self._fail(action, exc)
            return
        self._json(200, result if isinstance(result, dict) else {"ok": bool(result)})

    def _fail(self, action: str, exc: Exception) -> None:
        self.ctx.log(f"[web] /api/{action} 处理异常: {type(exc).__name__}: {exc}\n{traceback.format_exc()}")
        try:
            self._json(500, {"ok": False, "message": f"服务端异常：{type(exc).__name__}，请查看容器日志"})
        except Exception:
            pass


class _Server(ThreadingHTTPServer):
    daemon_threads = True
    allow_reuse_address = True


def make_server(ctx: WebContext, host: str = "0.0.0.0", port: int = 8788) -> ThreadingHTTPServer:
    handler = type("CarrierDailyHandler", (_Handler,), {"ctx": ctx})
    return _Server((host, int(port)), handler)
