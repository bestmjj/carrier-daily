"""环境变量小工具（统一 0/off/false/no 视为关闭）。"""

from __future__ import annotations

import os


def env_flag(name: str, default: bool, env: dict[str, str] | None = None) -> bool:
    raw = (env if env is not None else os.environ).get(name)
    if raw is None or not str(raw).strip():
        return default
    return str(raw).strip().lower() not in ("0", "off", "false", "no", "n")


def env_int(name: str, default: int, minimum: int = 1, env: dict[str, str] | None = None) -> int:
    raw = str((env if env is not None else os.environ).get(name) or "").strip()
    if not raw:
        return default
    try:
        value = int(raw)
    except ValueError as exc:
        raise ValueError(f"{name}={raw!r} 不是整数") from exc
    if value < minimum:
        raise ValueError(f"{name}={raw!r} 不能小于 {minimum}")
    return value


def env_float(name: str, default: float, minimum: float = 0.0, env: dict[str, str] | None = None) -> float:
    raw = str((env if env is not None else os.environ).get(name) or "").strip()
    if not raw:
        return default
    try:
        value = float(raw)
    except ValueError as exc:
        raise ValueError(f"{name}={raw!r} 不是数字") from exc
    if value < minimum:
        raise ValueError(f"{name}={raw!r} 不能小于 {minimum}")
    return value
