"""编排器核心配置（与具体运营商无关）：数据目录、时区、定时、推送、启用的 provider。"""

from __future__ import annotations

import os
import re
from dataclasses import dataclass, field
from pathlib import Path
from zoneinfo import ZoneInfo

from .env import env_flag

ROOT_DIR = Path(__file__).resolve().parents[2]


@dataclass
class CoreConfig:
    data_dir: Path
    tz_name: str
    tz: ZoneInfo
    run_at: list[tuple[int, int]]
    run_on_start: bool
    push_mode: str  # per-account | summary | off
    pushplus_token: str
    pushplus_topic: str
    pushplus_template: str
    providers: list[str] = field(default_factory=lambda: ["unicom"])
    keepalive_interval_min: int = 30
    log_keep_days: int = 14
    web_host: str = "0.0.0.0"
    web_port: int = 8788
    web_access_key: str = ""


def parse_run_at(raw: str) -> list[tuple[int, int]]:
    out: list[tuple[int, int]] = []
    for part in (raw or "").split(","):
        part = part.strip()
        if not part:
            continue
        m = re.fullmatch(r"(\d{1,2}):(\d{2})", part)
        if not m:
            raise ValueError(f"RUN_AT 格式错误: {part!r}，应形如 08:45 或 08:45,20:10")
        hour, minute = int(m.group(1)), int(m.group(2))
        if not (0 <= hour <= 23 and 0 <= minute <= 59):
            raise ValueError(f"RUN_AT 时间越界: {part!r}")
        out.append((hour, minute))
    if not out:
        raise ValueError("RUN_AT 不能为空，应形如 08:45")
    return sorted(set(out))


def _push_mode() -> str:
    raw = (os.environ.get("PUSH_MODE") or "per-account").strip().lower()
    if raw in ("off", "none", "0", "false", "no"):
        return "off"
    if raw in ("summary", "single", "all", "one"):
        return "summary"
    return "per-account"


def _providers() -> list[str]:
    raw = (os.environ.get("PROVIDERS") or "unicom").strip()
    keys = [k.strip().lower() for k in re.split(r"[,\s]+", raw) if k.strip()]
    if not keys:
        raise ValueError("PROVIDERS 不能为空，例如 PROVIDERS=unicom")
    return list(dict.fromkeys(keys))


def load_core_config() -> CoreConfig:
    data_raw = os.environ.get("CARRIER_DATA_DIR") or os.environ.get("UNICOM_DATA_DIR") or ""
    data_dir = Path(data_raw).resolve() if data_raw.strip() else (ROOT_DIR / "data").resolve()

    tz_name = (os.environ.get("TZ") or "Asia/Shanghai").strip() or "Asia/Shanghai"
    try:
        tz = ZoneInfo(tz_name)
    except Exception as exc:
        raise ValueError(f"TZ={tz_name!r} 不是合法时区（建议 Asia/Shanghai）") from exc

    try:
        keepalive_min = int((os.environ.get("KEEPALIVE_INTERVAL_MIN") or "30").strip() or "30")
    except ValueError as exc:
        raise ValueError("KEEPALIVE_INTERVAL_MIN 不是整数") from exc
    if keepalive_min < 1:
        raise ValueError("KEEPALIVE_INTERVAL_MIN 不能小于 1")

    try:
        web_port = int((os.environ.get("WEB_PORT") or "8788").strip() or "8788")
    except ValueError as exc:
        raise ValueError("WEB_PORT 不是整数") from exc
    if not (1 <= web_port <= 65535):
        raise ValueError("WEB_PORT 应在 1~65535 之间")

    try:
        log_keep_days = int((os.environ.get("LOG_KEEP_DAYS") or "14").strip() or "14")
    except ValueError as exc:
        raise ValueError("LOG_KEEP_DAYS 不是整数") from exc
    if not (1 <= log_keep_days <= 365):
        raise ValueError("LOG_KEEP_DAYS 应在 1~365 之间")

    return CoreConfig(
        data_dir=data_dir,
        tz_name=tz_name,
        tz=tz,
        run_at=parse_run_at(os.environ.get("RUN_AT") or "08:45"),
        run_on_start=env_flag("RUN_ON_START", False),
        push_mode=_push_mode(),
        pushplus_token=(os.environ.get("PUSHPLUS_TOKEN") or "").strip(),
        pushplus_topic=(os.environ.get("PUSHPLUS_TOPIC") or os.environ.get("PUSH_PLUS_USER") or "").strip(),
        pushplus_template=(os.environ.get("PUSHPLUS_TEMPLATE") or "txt").strip() or "txt",
        providers=_providers(),
        keepalive_interval_min=keepalive_min,
        log_keep_days=log_keep_days,
        web_host=(os.environ.get("WEB_HOST") or "0.0.0.0").strip() or "0.0.0.0",
        web_port=web_port,
        web_access_key=(os.environ.get("WEB_ACCESS_KEY") or "").strip(),
    )
