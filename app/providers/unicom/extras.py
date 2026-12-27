#!/usr/bin/env python3
"""中国联通扩展任务：复用主脚本已拿到的 ecs_token，跑 cu-tools 里主脚本没有的模块。

当前包含（均为全国性活动，不依赖归属地）：
  farm     通通乡村（原「通通农场」：登录/签到/新手任务/种植/充能/收获）
  welfare  福利商城九宫格抽奖
  slot     福利商城「好运开转」老虎机抽奖

由 app/providers/unicom/engine.py 以子进程方式调用：
  stdin  : JSON 数组 [{"index": 1, "mobile": "18500000000"}, ...]
  stdout : 最后一行 %%EXTRAS_JSON%%{...}
  stderr : 运行日志
"""

from __future__ import annotations

import argparse
import asyncio
import json
import re
import sys
import time
from pathlib import Path

CU_DIR = Path(__file__).resolve().parent / "engines" / "cu"
if str(CU_DIR) not in sys.path:
    sys.path.insert(0, str(CU_DIR))

from cu_tasks.common import redact_text  # noqa: E402
from cu_tasks.config import Settings  # noqa: E402
from cu_tasks.session import Account  # noqa: E402
from cu_tasks.tasks.farm import FarmTask  # noqa: E402
from cu_tasks.tasks.slot import SlotTask  # noqa: E402
from cu_tasks.tasks.welfare import WelfareTask  # noqa: E402

EXTRA_TASKS: dict[str, type] = {
    "farm": FarmTask,
    "welfare": WelfareTask,
    "slot": SlotTask,
}
TASK_LABELS = {
    "farm": "通通乡村",
    "welfare": "福利商城九宫格",
    "slot": "福利商城好运开转",
}

MAX_LINES_PER_TASK = 80
LINE_RE = re.compile(r"^\[\d{2}:\d{2}:\d{2}\]\s+\[账号\d+\]\s+(?:\[([^\]]+)\]\s+)?(.*)$")
SKIP_MSG = {"", "开始"}


class EcsAccount(Account):
    """只带 ecs_token 的账号：跳过 onLine 登录链，直接复用主脚本的登录态。"""

    def __init__(self, ecs_token: str, idx: int, mobile: str):
        super().__init__("ecs-session", idx)
        self.mobile = mobile
        self.ecs_token = ecs_token
        self.province = ""
        self.client.cookies.set("ecs_token", ecs_token, domain=".10010.com")

    async def login(self) -> bool:  # noqa: D102
        return True

    def emit(self, line: str, sink: list[str]) -> None:  # noqa: D102
        # 默认实现会 print 到 stdout；这里只收集，避免污染 JSON 输出
        sink.append(redact_text(line, mobile=self.mobile))


def load_tokens(cache_path: Path) -> dict[str, str]:
    """从主脚本的 .unicom_ck.json 读取 {手机号: ecs_token}。"""
    try:
        data = json.loads(cache_path.read_text(encoding="utf-8-sig"))
    except Exception:
        return {}
    out: dict[str, str] = {}
    if not isinstance(data, dict):
        return out
    for key, rec in data.items():
        if not isinstance(rec, dict):
            continue
        mobile = str(rec.get("mobile") or "")
        if not mobile and str(key).startswith("m:"):
            mobile = str(key)[2:]
        token = str(rec.get("token") or "")
        if mobile and len(token) > 100:
            out[mobile] = token
    return out


def clean_task_lines(raw_lines: list[str], default_label: str) -> list[str]:
    """把 [HH:MM:SS] [账号1] [通通乡村] xxx 变成「通通乡村: xxx」。"""
    out: list[str] = []
    for raw in raw_lines or []:
        s = str(raw).strip()
        if not s:
            continue
        m = LINE_RE.match(s)
        if m:
            tag = (m.group(1) or default_label).strip()
            msg = m.group(2).strip()
        else:
            tag, msg = default_label, s
        if msg in SKIP_MSG:
            continue
        out.append(f"{tag}: {msg}")
        if len(out) >= MAX_LINES_PER_TASK:
            out.append(f"{tag}: …（其余日志已省略）")
            break
    return out


async def run_account(item: dict, token: str, names: list[str], settings: Settings,
                      per_task_timeout: int) -> dict:
    idx = int(item.get("index") or 1)
    mobile = str(item.get("mobile") or "")
    rec: dict = {
        "index": idx,
        "mobile": mobile,
        "login": False,
        "logs": [],
        "error": "",
        "seconds": 0.0,
    }
    if not token:
        rec["error"] = "主任务未拿到有效 ecs_token，跳过扩展任务"
        return rec
    t0 = time.time()
    account = EcsAccount(token, idx, mobile)
    rec["login"] = True
    try:
        for name in names:
            cls = EXTRA_TASKS[name]
            task = None
            try:
                task = cls(account, settings)
                await asyncio.wait_for(task.run(), timeout=per_task_timeout)
            except asyncio.TimeoutError:
                rec["logs"].append(f"{cls.label}: 执行超时（>{per_task_timeout}s），已跳过")
            except Exception as exc:  # 单模块失败不影响其他模块
                detail = redact_text(f"{type(exc).__name__}: {exc}", mobile=mobile)
                rec["logs"].append(f"{cls.label}: 异常 {detail}")
            finally:
                if task is not None:
                    rec["logs"].extend(clean_task_lines(task.lines, cls.label))
                    try:
                        await task.close()
                    except Exception:
                        pass
    finally:
        try:
            await account.close()
        except Exception:
            pass
    rec["seconds"] = round(time.time() - t0, 1)
    return rec


async def _run_all(items: list[dict], tokens: dict[str, str], names: list[str],
                   settings: Settings, per_task_timeout: int) -> list[dict]:
    out: list[dict] = []
    for i, item in enumerate(items):
        mobile = str(item.get("mobile") or "")
        tok = tokens.get(mobile, "")
        print(
            f"[extras] 账号{item.get('index')} {mobile[:3]}****{mobile[-4:] if len(mobile) == 11 else ''} "
            f"{'开始: ' + ','.join(names) if tok else '无有效 ecs_token，跳过'}",
            file=sys.stderr, flush=True,
        )
        rec = await run_account(item, tok, names, settings, per_task_timeout)
        for ln in rec["logs"]:
            print(f"[extras]   {ln}", file=sys.stderr, flush=True)
        if rec["error"]:
            print(f"[extras]   {rec['error']}", file=sys.stderr, flush=True)
        out.append(rec)
        if i < len(items) - 1:
            await asyncio.sleep(1)
    return out


def main() -> int:
    ap = argparse.ArgumentParser(description="cu-tools 扩展任务运行器")
    ap.add_argument("--cache", required=True, help="主脚本 .unicom_ck.json 路径")
    ap.add_argument("--tasks", default="farm,welfare,slot")
    ap.add_argument("--timeout", type=int, default=600, help="单个任务超时秒数")
    args = ap.parse_args()

    real_stdout = sys.stdout
    sys.stdout = sys.stderr  # 防止库代码 print 污染 JSON

    payload: dict
    try:
        raw = sys.stdin.read()
        items = json.loads(raw) if raw.strip() else []
        if not isinstance(items, list):
            items = []
        names = [n.strip() for n in args.tasks.split(",") if n.strip() in EXTRA_TASKS]
        tokens = load_tokens(Path(args.cache))
        settings = Settings.from_env()
        if not names:
            result_accounts: list[dict] = []
            for it in items:
                result_accounts.append({
                    "index": int(it.get("index") or 1),
                    "mobile": str(it.get("mobile") or ""),
                    "login": False, "logs": [], "seconds": 0.0,
                    "error": "没有可执行的扩展任务（EXTRAS_TASKS 为空或名称不认识）",
                })
        else:
            result_accounts = asyncio.run(
                _run_all(items, tokens, names, settings, max(30, args.timeout))
            )
        payload = {"ok": True, "accounts": result_accounts}
    except Exception as exc:  # 配置错误等
        payload = {"ok": False, "error": f"{type(exc).__name__}: {exc}", "accounts": []}
    finally:
        sys.stdout = real_stdout

    print("%%EXTRAS_JSON%%" + json.dumps(payload, ensure_ascii=False), flush=True)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
