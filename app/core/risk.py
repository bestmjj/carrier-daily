"""风控识别与告警：识别官方风控/限流信号 → 写日志 + pushplus 告警（独立于常规签到推送）。

识别来源：错误码（214100 滑块、220230、TRAFFIC_LIMITED、USER_LIMITED 等）与错误文案关键词
（风控、限流、操作频繁、限制参与、安全验证等）。同一账号同一风控码在冷却期内只推送一次，避免刷屏。
告警历史保存在 data/risk_alerts.json，管理台账号行据此显示「风控」标记。
"""

from __future__ import annotations

import json
import os
import threading
import time
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any

from .notify import send_pushplus

_CN_TZ = timezone(timedelta(hours=8))
ALERT_COOLDOWN_SECONDS = 1800
MAX_HISTORY = 100

# 官方风控/限流/安全验证相关错误码
RISK_CODES = frozenset({
    "214100",  # APP 登录要求滑块（风控）
    "214101", "214102", "233031", "220230", "214265", "400007", "410000", "420000",
    "TRAFFIC_LIMITED", "GWT_LIMITED", "USER_LIMITED", "WORK_ORDER_RESTRIC_LIMIT",
    "PRIZE_RESTRIC_LIMIT", "2046", "8009",
    "RISK_CONTROL", "ACCOUNT_RISK", "IP_LIMITED", "RATE_LIMITED", "TOO_MANY_REQUESTS",
})
RISK_CODE_FRAGMENTS = ("RISK", "LIMITED", "RESTRIC", "FORBID", "BLOCKED")
RISK_KEYWORDS = (
    "风控", "限流", "操作频繁", "请求频繁", "访问频繁", "环境异常", "账号异常", "账户异常",
    "限制参与", "限制本次参与", "被限制", "安全验证", "滑块验证", "人机验证",
    "risk control", "risk-control", "too many requests",
)


def risk_reason(code: str = "", message: str = "") -> str:
    """若像风控信号则返回可读原因，否则返回空串。"""
    c = str(code or "").strip()
    m = str(message or "").strip()
    if c:
        up = c.upper()
        if c in RISK_CODES or any(f in up for f in RISK_CODE_FRAGMENTS):
            return m or f"官方风控码 {c}"
    if m:
        low = m.lower()
        for kw in RISK_KEYWORDS:
            if kw.lower() in low:
                return m
    return ""


def _mask(mobile: str) -> str:
    m = str(mobile or "").strip()
    return f"{m[:3]}****{m[-4:]}" if len(m) == 11 else (m or "未知号码")


def _iso(ts: float) -> str:
    return datetime.fromtimestamp(ts, _CN_TZ).isoformat(timespec="seconds")


class RiskBook:
    """data/risk_alerts.json 的读写（last 用于冷却与页面标记，history 供排查）。"""

    def __init__(self, path: Path):
        self.path = Path(path)
        self._lock = threading.RLock()

    def _load(self) -> dict:
        try:
            data = json.loads(self.path.read_text(encoding="utf-8"))
        except Exception:
            return {"version": 1, "last": {}, "history": []}
        if (not isinstance(data, dict) or not isinstance(data.get("last"), dict)
                or not isinstance(data.get("history"), list)):
            return {"version": 1, "last": {}, "history": []}
        return data

    def _save(self, data: dict) -> None:
        self.path.parent.mkdir(parents=True, exist_ok=True)
        tmp = self.path.with_suffix(self.path.suffix + f".tmp{os.getpid()}")
        tmp.write_text(json.dumps(data, ensure_ascii=False, indent=2), encoding="utf-8")
        os.replace(str(tmp), str(self.path))

    @staticmethod
    def _key(provider_key: str, mobile: str) -> str:
        return f"{provider_key}|{mobile}"

    def last(self, provider_key: str, mobile: str) -> dict | None:
        with self._lock:
            item = self._load()["last"].get(self._key(provider_key, mobile))
            return dict(item) if isinstance(item, dict) else None

    def record(self, provider_key: str, mobile: str, *, code: str, message: str, source: str,
               pushed: bool, ts: float) -> dict:
        entry = {
            "provider": provider_key,
            "mobile_masked": _mask(mobile),
            "code": str(code or ""),
            "message": str(message or "")[:200],
            "source": str(source or ""),
            "pushed": bool(pushed),
            "time": _iso(ts),
            "ts": float(ts),
        }
        with self._lock:
            data = self._load()
            data["last"][self._key(provider_key, mobile)] = entry
            history = data["history"]
            history.append(entry)
            if len(history) > MAX_HISTORY:
                data["history"] = history[-MAX_HISTORY:]
            self._save(data)
        return dict(entry)

    def clear(self, provider_key: str, mobile: str) -> bool:
        with self._lock:
            data = self._load()
            key = self._key(provider_key, mobile)
            if key not in data["last"]:
                return False
            data["last"].pop(key, None)
            self._save(data)
            return True


class RiskAlerter:
    """风控识别后的统一处理：日志 + pushplus 告警（即使常规推送失败/未开启也独立发送）。"""

    def __init__(self, core, log=None, *, clock=time.time, cooldown: int = ALERT_COOLDOWN_SECONDS):
        self.core = core
        self.log = log or (lambda _msg: None)
        self.clock = clock
        self.cooldown = int(cooldown)
        self.book = RiskBook(Path(core.data_dir) / "risk_alerts.json")

    def alert(self, provider_key: str, provider_name: str, mobile: str, code: str = "", message: str = "",
              *, source: str = "") -> dict[str, Any] | None:
        reason = risk_reason(code, message)
        if not reason:
            return None
        now = float(self.clock())
        code = str(code or "").strip() or "RISK"
        masked = _mask(mobile)
        prev = self.book.last(provider_key, mobile)
        suppressed = False
        if prev:
            try:
                elapsed = now - float(prev.get("ts") or 0)
            except (TypeError, ValueError):
                elapsed = self.cooldown
            if prev.get("code") == code and 0 <= elapsed < self.cooldown:
                suppressed = True
        if suppressed:
            self.log(f"[风控告警] {provider_name} {masked} 仍处于风控（{code}）：{reason[:80]}；"
                     f"冷却期内已告警，不重复推送")
            return {"suppressed": True, "pushed": False, "code": code, "message": reason,
                    "provider": provider_key, "mobile_masked": masked, "source": source}

        token = str(getattr(self.core, "pushplus_token", "") or "").strip()
        pushed = False
        detail = ""
        title = f"⚠️ 风控告警 · {provider_name} · {masked}"
        if token:
            topic = str(getattr(self.core, "pushplus_topic", "") or "")
            template = str(getattr(self.core, "pushplus_template", "") or "txt")
            lines = [
                f"⏰ 时间：{_iso(now)}",
                f"📡 运营商：{provider_name}",
                f"👤 账号：{masked}",
                f"🧭 场景：{source or '签到任务'}",
                f"🚫 风控码：{code}",
                f"📝 说明：{reason[:200]}",
                "🛡 建议：如确认被风控，请尽快在管理台对该账号点「暂停」，暂停后不再执行与保活。",
            ]
            pushed, detail = send_pushplus(str(token), title, "\n".join(lines), topic=topic, template=template)
        else:
            detail = "未配置 PUSHPLUS_TOKEN，仅记录日志"

        entry = self.book.record(provider_key, mobile, code=code, message=reason[:200], source=source,
                                 pushed=pushed, ts=now)
        if pushed:
            self.log(f"[风控告警] ⚠️ {provider_name} {masked} 疑似被风控（{source or '签到任务'}，{code}）："
                     f"{reason[:100]}；已通过 pushplus 推送，可在管理台点「暂停」暂停该账号")
        elif token:
            self.log(f"[风控告警] ⚠️ {provider_name} {masked} 疑似被风控（{source or '签到任务'}，{code}）："
                     f"{reason[:100]}；pushplus 推送失败（{detail}）")
        else:
            self.log(f"[风控告警] ⚠️ {provider_name} {masked} 疑似被风控（{source or '签到任务'}，{code}）："
                     f"{reason[:100]}；{detail}")
        return {**entry, "suppressed": False, "pushed": pushed, "detail": detail}
