"""data/paused.json：按运营商分组记录被手动暂停的账号（暂停后跳过执行、保活与校验）。"""

from __future__ import annotations

import json
import os
import re
import threading
from pathlib import Path

PHONE_RE = re.compile(r"^1[3-9]\d{9}$")


class PauseBook:
    def __init__(self, path: Path):
        self.path = Path(path)
        self._lock = threading.RLock()

    def _load(self) -> dict:
        try:
            data = json.loads(self.path.read_text(encoding="utf-8"))
        except Exception:
            return {"version": 1, "paused": {}}
        if not isinstance(data, dict) or not isinstance(data.get("paused"), dict):
            return {"version": 1, "paused": {}}
        return data

    def _save(self, data: dict) -> None:
        self.path.parent.mkdir(parents=True, exist_ok=True)
        tmp = self.path.with_suffix(self.path.suffix + f".tmp{os.getpid()}")
        tmp.write_text(json.dumps(data, ensure_ascii=False, indent=2), encoding="utf-8")
        os.replace(str(tmp), str(self.path))

    def paused_set(self, provider_key: str) -> set[str]:
        with self._lock:
            items = self._load()["paused"].get(provider_key)
            if not isinstance(items, list):
                return set()
            return {str(m) for m in items if PHONE_RE.match(str(m))}

    def is_paused(self, provider_key: str, mobile: str) -> bool:
        return str(mobile) in self.paused_set(provider_key)

    def set_paused(self, provider_key: str, mobile: str, paused: bool) -> bool:
        """设置暂停状态，返回是否有变化。"""
        mobile = (mobile or "").strip()
        if not PHONE_RE.match(mobile):
            raise ValueError("手机号应为 11 位中国大陆手机号")
        with self._lock:
            data = self._load()
            current = data["paused"].get(provider_key)
            items = [str(m) for m in current if PHONE_RE.match(str(m))] if isinstance(current, list) else []
            exists = mobile in items
            if paused and not exists:
                items.append(mobile)
                data["paused"][provider_key] = items
                self._save(data)
                return True
            if not paused and exists:
                items = [m for m in items if m != mobile]
                data["paused"][provider_key] = items
                self._save(data)
                return True
            return False
