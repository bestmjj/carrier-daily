"""运行日志落盘：data/logs/YYYY-MM-DD.log，按天切分、自动清理过期文件、供管理台读取。"""

from __future__ import annotations

import re
import threading
from datetime import date, timedelta
from pathlib import Path
from typing import Any

DAY_RE = re.compile(r"^\d{4}-\d{2}-\d{2}\.log$")
READ_TAIL_BYTES = 1024 * 1024  # 单次最多读文件末尾 1MB，避免日志过大拖慢页面
MAX_READ_LINES = 2000


class LogBook:
    def __init__(self, data_dir: Path, keep_days: int = 14):
        self.dir = Path(data_dir) / "logs"
        self.keep_days = max(1, int(keep_days))
        self._lock = threading.Lock()
        self._pruned_day: date | None = None

    # ------------------------------------------------------------------ 写入
    def write(self, line: str, day: date | None = None) -> None:
        """追加一行到当日日志文件。写失败静默忽略（stdout 仍有输出，不影响主流程）。"""
        day = day or date.today()
        with self._lock:
            try:
                if self._pruned_day != day:
                    self.dir.mkdir(parents=True, exist_ok=True)
                    self._prune(day)
                    self._pruned_day = day
                with (self.dir / f"{day.isoformat()}.log").open("a", encoding="utf-8") as fh:
                    fh.write(line.rstrip("\n") + "\n")
            except OSError:
                pass

    def _prune(self, today: date) -> None:
        cutoff = today - timedelta(days=self.keep_days - 1)
        try:
            entries = list(self.dir.iterdir())
        except OSError:
            return
        for p in entries:
            if not p.is_file() or not DAY_RE.match(p.name):
                continue
            try:
                d = date.fromisoformat(p.stem)
            except ValueError:
                continue
            if d < cutoff:
                try:
                    p.unlink()
                except OSError:
                    pass

    # ------------------------------------------------------------------ 读取
    def days(self) -> list[str]:
        """有日志的日期，最新在前。"""
        try:
            names = [p.stem for p in self.dir.iterdir() if p.is_file() and DAY_RE.match(p.name)]
        except OSError:
            names = []
        return sorted(names, reverse=True)

    def read(self, day: str | None = None, limit: int = 400) -> dict[str, Any]:
        """返回某日（默认最新一天）日志末尾 limit 行，以及可选日期列表。"""
        available = self.days()
        chosen = day if day in available else (available[0] if available else "")
        lines: list[str] = []
        all_lines: list[str] = []
        if chosen:
            path = self.dir / f"{chosen}.log"
            try:
                size = path.stat().st_size
                with path.open("rb") as fh:
                    if size > READ_TAIL_BYTES:
                        fh.seek(size - READ_TAIL_BYTES)
                        fh.readline()  # 丢弃可能被截断的首行
                    raw = fh.read()
                all_lines = raw.decode("utf-8", errors="replace").splitlines()
                try:
                    n = max(1, min(int(limit), MAX_READ_LINES))
                except (TypeError, ValueError):
                    n = 400
                lines = all_lines[-n:]
            except OSError:
                pass
        return {
            "ok": True,
            "day": chosen,
            "days": available,
            "total": len(all_lines) if chosen else 0,
            "lines": lines,
            "dir": str(self.dir),
        }
