"""pushplus(推送加) 发送：https://www.pushplus.plus/send"""

from __future__ import annotations

import json
import time
import urllib.error
import urllib.request

PUSHPLUS_URL = "https://www.pushplus.plus/send"


def send_pushplus(
    token: str,
    title: str,
    content: str,
    *,
    topic: str = "",
    template: str = "txt",
    timeout: float = 20.0,
    retries: int = 3,
) -> tuple[bool, str]:
    """发送一条 pushplus 消息。返回 (是否成功, 说明/流水号)。"""
    token = (token or "").strip()
    if not token:
        return False, "未配置 PUSHPLUS_TOKEN"
    payload: dict[str, str] = {
        "token": token,
        "title": title,
        "content": content,
        "template": (template or "txt").strip() or "txt",
    }
    if topic.strip():
        payload["topic"] = topic.strip()
    body = json.dumps(payload, ensure_ascii=False).encode("utf-8")

    last = "未知错误"
    for attempt in range(1, max(1, retries) + 1):
        req = urllib.request.Request(
            PUSHPLUS_URL,
            data=body,
            headers={"Content-Type": "application/json; charset=utf-8"},
            method="POST",
        )
        try:
            with urllib.request.urlopen(req, timeout=timeout) as resp:
                text = resp.read().decode("utf-8", errors="replace")
            data = json.loads(text)
            if int(data.get("code", -1)) == 200:
                return True, str(data.get("data") or "ok")
            last = f"code={data.get('code')} msg={data.get('msg')}"
        except (urllib.error.URLError, TimeoutError, OSError, ValueError) as exc:
            last = f"{type(exc).__name__}: {exc}"
        if attempt < retries:
            time.sleep(2 * attempt)
    return False, last
