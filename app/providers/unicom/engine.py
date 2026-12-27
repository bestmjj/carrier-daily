"""中国联通执行引擎：主脚本（ohhh/unicom_signin.js，含 chinaUnicom.py 10 模块）+ cu-tools 扩展任务。

只用「ecs_token」模式驱动两个引擎：token 由 provider 先用短信登录态刷新得到，再喂给引擎。
"""

from __future__ import annotations

import json
import os
import shutil
import subprocess
import sys
import threading
import time
from dataclasses import dataclass, field
from pathlib import Path

from ...core.config import CoreConfig
from ...core.env import env_flag, env_int
from ...core.proc import run_streaming

UNICOM_DIR = Path(__file__).resolve().parent
ENGINE_DIR = UNICOM_DIR / "engines" / "ohhh"
ENGINE_ENTRY = ENGINE_DIR / "unicom_signin.js"
EXTRAS_ENTRY = UNICOM_DIR / "extras.py"

EXTRA_TASKS_ALLOWED = ("farm", "welfare", "slot")
EXTRA_LABELS = {"farm": "通通乡村", "welfare": "福利商城九宫格", "slot": "福利商城好运开转"}


@dataclass
class EngineConfig:
    data_dir: Path
    timezone: str
    engine_entry: Path = ENGINE_ENTRY
    engine_dir: Path = ENGINE_DIR
    extras_entry: Path = EXTRAS_ENTRY
    engine_timeout: int = 5400
    extras_enabled: bool = True
    extras_tasks: list[str] = field(default_factory=lambda: ["farm", "welfare", "slot"])
    extras_timeout: int = 600
    extras_total_timeout: int = 1800

    @property
    def result_json(self) -> Path:
        # 主引擎的结构化结果（编排器总结果另存 data/last_result.json，避免互相覆盖）
        return self.data_dir / "unicom_result.json"

    @property
    def cache_path(self) -> Path:
        return self.data_dir / "unicom_ck.json"

    @property
    def engine_cache_path(self) -> Path:
        return self.engine_dir / ".unicom_ck.json"

    @classmethod
    def from_env(cls, core: CoreConfig) -> "EngineConfig":
        raw_tasks = (os.environ.get("EXTRAS_TASKS") or "farm,welfare,slot").strip()
        picked: list[str] = []
        unknown: list[str] = []
        for part in (x.strip() for x in raw_tasks.split(",")):
            if not part:
                continue
            if part in EXTRA_TASKS_ALLOWED:
                picked.append(part)
            else:
                unknown.append(part)
        if unknown:
            print(
                f"[配置提示] EXTRAS_TASKS 中 {','.join(unknown)} 不支持，已忽略；可选: {','.join(EXTRA_TASKS_ALLOWED)}",
                file=sys.stderr,
            )
        return cls(
            data_dir=core.data_dir,
            timezone=core.tz_name,
            engine_timeout=env_int("UNICOM_ENGINE_TIMEOUT", 5400, 60),
            extras_enabled=env_flag("UNICOM_EXTRAS", True),
            extras_tasks=picked,
            extras_timeout=env_int("EXTRAS_TIMEOUT", 600, 30),
            extras_total_timeout=env_int("EXTRAS_TOTAL_TIMEOUT", 1800, 60),
        )


# --------------------------------------------------------------------------- 缓存


def read_cache(path: Path) -> dict:
    try:
        data = json.loads(Path(path).read_text(encoding="utf-8-sig"))
        return data if isinstance(data, dict) else {}
    except Exception:
        return {}


def write_cache(path: Path, data: dict) -> None:
    try:
        Path(path).parent.mkdir(parents=True, exist_ok=True)
        Path(path).write_text(json.dumps(data, ensure_ascii=False, indent=2), encoding="utf-8")
    except Exception:
        pass


def seed_tokens(cache: dict, tokens: dict[str, str]) -> dict:
    """把当轮新鲜的 ecs_token 写进缓存（按手机号索引），供扩展脚本按手机号读取。"""
    for mobile, token in tokens.items():
        if not mobile or not token:
            continue
        rec = cache.get(f"m:{mobile}") if isinstance(cache.get(f"m:{mobile}"), dict) else {}
        rec = dict(rec)
        rec["mobile"] = mobile
        rec["token"] = token
        cache[f"m:{mobile}"] = rec
    return cache


# --------------------------------------------------------------------------- 引擎


def engine_env(cfg: EngineConfig, accounts_text: str) -> dict[str, str]:
    env = os.environ.copy()
    env.update(
        {
            "unicom": accounts_text,
            "UNICOM": accounts_text,
            "unicom_push": "off",  # 统一由编排器推送，避免重复消息
            "TYpush": "off",
            "unicom_cmf": "off",  # 乘风破浪2026 活动已结束，且依赖未随包的 lt_cmf2026.py
            "unicom_cmf_test": "off",
            "unicom_result_json": str(cfg.result_json),
            "unicom_pypath": env.get("unicom_pypath") or sys.executable or "python3",
            "HITOKOTO": "false",
            "PYTHONUTF8": "1",
            "PYTHONIOENCODING": "utf-8",
            "TZ": cfg.timezone,
        }
    )
    env.setdefault("unicom_delay", "5-15")
    if not env.get("NODE_PATH") and Path("/opt/carrier/node_modules").is_dir():
        env["NODE_PATH"] = "/opt/carrier/node_modules"
    return env


def run_main_engine(cfg: EngineConfig, accounts_text: str, log) -> tuple[dict | None, str]:
    """跑主脚本，返回 (结构化结果, 错误说明)。结果里的 results/all 与传入账号顺序一一对应。"""
    if not cfg.engine_entry.exists():
        return None, f"找不到主脚本: {cfg.engine_entry}"
    cfg.data_dir.mkdir(parents=True, exist_ok=True)
    try:
        cfg.result_json.unlink()
    except OSError:
        pass
    rc, _lines, secs, timed_out = run_streaming(
        [shutil.which("node") or "node", str(cfg.engine_entry)],
        env=engine_env(cfg, accounts_text),
        cwd=cfg.engine_dir,
        timeout=cfg.engine_timeout,
        on_line=lambda ln: log(ln.rstrip()) if ln.strip() else None,
    )
    log(f"[主任务] 退出码={rc} 耗时={secs:.0f}s" + ("（超时，已终止）" if timed_out else ""))
    if timed_out:
        return None, f"主任务超过 {cfg.engine_timeout}s 未结束，已终止"
    try:
        loaded = json.loads(cfg.result_json.read_text(encoding="utf-8"))
    except Exception as exc:
        return None, f"主任务未返回结构化结果（退出码 {rc}）：{exc}"
    if not isinstance(loaded, dict):
        return None, "主任务返回的结果格式异常"
    return loaded, ""


def run_cu_extras(
    cfg: EngineConfig,
    items: list[dict],
    cache_path: Path,
    log,
) -> tuple[dict[int, dict], str]:
    """跑 cu-tools 的 通通乡村 / 福利商城九宫格 / 好运开转。返回 ({账号index: 结果}, 错误)。"""
    if not cfg.extras_enabled:
        log("[扩展任务] UNICOM_EXTRAS=off，已跳过")
        return {}, ""
    if not cfg.extras_tasks:
        log("[扩展任务] EXTRAS_TASKS 为空，已跳过")
        return {}, ""
    payload = [{"index": int(it["index"]), "mobile": str(it.get("mobile") or "")} for it in items]
    if not payload:
        log("[扩展任务] 没有可用手机号的账号，已跳过")
        return {}, ""

    cmd = [
        sys.executable, "-X", "utf8", str(cfg.extras_entry),
        "--cache", str(cache_path),
        "--tasks", ",".join(cfg.extras_tasks),
        "--timeout", str(cfg.extras_timeout),
    ]
    log(f"[扩展任务] 开始: {','.join(EXTRA_LABELS[t] for t in cfg.extras_tasks)}（缓存 {cache_path}）")
    t0 = time.time()
    env = os.environ.copy()
    env.update({"TZ": cfg.timezone, "PYTHONUTF8": "1", "PYTHONIOENCODING": "utf-8"})
    out: dict[int, dict] = {}
    error = ""
    parsed = False
    stdout_lines: list[str] = []
    try:
        proc = subprocess.Popen(
            cmd,
            stdin=subprocess.PIPE,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            text=True,
            encoding="utf-8",
            errors="replace",
            bufsize=1,
            env=env,
        )
    except OSError as exc:
        error = f"启动失败: {exc}"
        log(f"[扩展任务] 结束: 耗时={time.time() - t0:.0f}s，错误: {error}")
        return out, error

    def _pump_stderr() -> None:
        try:
            assert proc.stderr is not None
            for raw in proc.stderr:
                ln = raw.rstrip("\r\n")
                if ln.strip():
                    log(ln)
        except Exception:
            pass

    def _pump_stdout() -> None:
        try:
            assert proc.stdout is not None
            for raw in proc.stdout:
                stdout_lines.append(raw.rstrip("\r\n"))
        except Exception:
            pass

    try:
        assert proc.stdin is not None
        proc.stdin.write(json.dumps(payload, ensure_ascii=False))
        proc.stdin.close()
    except Exception:
        pass

    t_out = threading.Thread(target=_pump_stdout, daemon=True)
    t_err = threading.Thread(target=_pump_stderr, daemon=True)
    t_out.start()
    t_err.start()

    timed_out = False
    try:
        rc = proc.wait(timeout=cfg.extras_total_timeout)
    except subprocess.TimeoutExpired:
        timed_out = True
        proc.kill()
        try:
            rc = proc.wait(timeout=10)
        except Exception:
            rc = -9
    t_out.join(timeout=5)
    t_err.join(timeout=5)

    if timed_out:
        error = f"扩展任务超过 {cfg.extras_total_timeout}s 未结束，已终止"
    else:
        for ln in stdout_lines:
            if not ln.startswith("%%EXTRAS_JSON%%"):
                continue
            try:
                data = json.loads(ln[len("%%EXTRAS_JSON%%"):])
            except Exception as exc:
                error = f"扩展任务结果解析失败: {exc}"
                break
            parsed = True
            if data.get("ok"):
                for rec in data.get("accounts") or []:
                    out[int(rec.get("index") or 0)] = rec
            else:
                error = str(data.get("error") or "未知错误")
            break
        if not parsed and not error:
            error = f"扩展任务进程未返回结果（退出码 {rc}）"
    log(f"[扩展任务] 结束: 耗时={time.time() - t0:.0f}s" + (f"，错误: {error}" if error else ""))
    return out, error
