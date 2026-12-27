"""调度时间计算（与 provider 无关）。"""

from __future__ import annotations

from datetime import datetime, timedelta


def next_run(now: datetime, run_at: list[tuple[int, int]]) -> datetime:
    """返回严格晚于 now 的下一个执行时刻。"""
    best: datetime | None = None
    for hour, minute in run_at:
        cand = now.replace(hour=hour, minute=minute, second=0, microsecond=0)
        if cand <= now:
            cand = cand + timedelta(days=1)
        if best is None or cand < best:
            best = cand
    if best is None:
        raise ValueError("run_at 为空")
    return best
