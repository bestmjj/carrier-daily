"""data/accounts.json：通过网页添加的账号名单（按运营商分组，不含凭据）。"""

from __future__ import annotations

import json
import os
import re
import threading
from pathlib import Path

PHONE_RE = re.compile(r"^1[3-9]\d{9}$")


class AccountBook:
    def __init__(self, path: Path):
        self.path = Path(path)
        self._lock = threading.RLock()

    def _load(self) -> dict:
        try:
            data = json.loads(self.path.read_text(encoding="utf-8"))
        except FileNotFoundError:
            return {"version": 1, "accounts": {}}
        except Exception:
            return {"version": 1, "accounts": {}}
        if not isinstance(data, dict) or not isinstance(data.get("accounts"), dict):
            return {"version": 1, "accounts": {}}
        return data

    def _save(self, data: dict) -> None:
        self.path.parent.mkdir(parents=True, exist_ok=True)
        tmp = self.path.with_suffix(self.path.suffix + f".tmp{os.getpid()}")
        tmp.write_text(json.dumps(data, ensure_ascii=False, indent=2), encoding="utf-8")
        try:
            os.chmod(tmp, 0o600)
        except OSError:
            pass
        os.replace(str(tmp), str(self.path))
        try:
            os.chmod(self.path, 0o600)
        except OSError:
            pass

    def list(self, provider_key: str) -> list[dict]:
        with self._lock:
            items = self._load()["accounts"].get(provider_key)
            out: list[dict] = []
            for item in items if isinstance(items, list) else []:
                if isinstance(item, dict) and PHONE_RE.match(str(item.get("mobile") or "")):
                    out.append({"mobile": str(item["mobile"]), "name": str(item.get("name") or "")[:40]})
            return out

    def add(self, provider_key: str, mobile: str, name: str = "") -> dict:
        mobile = (mobile or "").strip()
        name = (name or "").strip()[:40]
        if not PHONE_RE.match(mobile):
            raise ValueError("手机号应为 11 位中国大陆手机号")
        with self._lock:
            data = self._load()
            items = data["accounts"].get(provider_key)
            items = list(items) if isinstance(items, list) else []
            for item in items:
                if isinstance(item, dict) and item.get("mobile") == mobile:
                    if name and name != item.get("name"):
                        item["name"] = name
                        data["accounts"][provider_key] = items
                        self._save(data)
                    return {"mobile": mobile, "name": name or str(item.get("name") or ""), "existed": True}
            entry = {"mobile": mobile, "name": name}
            items.append(entry)
            data["accounts"][provider_key] = items
            self._save(data)
            return {"mobile": mobile, "name": name, "existed": False}

    def remove(self, provider_key: str, mobile: str) -> bool:
        with self._lock:
            data = self._load()
            items = data["accounts"].get(provider_key)
            if not isinstance(items, list):
                return False
            kept = [it for it in items if not (isinstance(it, dict) and it.get("mobile") == mobile)]
            if len(kept) == len(items):
                return False
            data["accounts"][provider_key] = kept
            self._save(data)
            return True
