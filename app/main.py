"""多运营商每日签到编排器入口。

用法：
  python3 -m app.main                 常驻：定时执行 RUN_AT + 登录态保活 + Web 管理台（默认）
  python3 -m app.main --check         自检配置、账号与引擎文件
  python3 -m app.main --once          立即执行一轮（不启动 Web）
  python3 -m app.main --login [移动|联通] [手机号]   终端短信登录（遇图形验证码请改用 Web）
"""

from __future__ import annotations

import argparse
import json
import os
import sys
import threading
import time
import traceback
from datetime import datetime
from pathlib import Path
from typing import Any

from . import __version__
from .core.config import CoreConfig, load_core_config
from .core.logbook import LogBook
from .core.notify import send_pushplus
from .core.risk import RiskAlerter
from .core.scheduling import next_run
from .core.webapp import WebContext, make_server
from .providers import AccountOutcome, CarrierProvider, build_providers

STATUS_CN = {
    "ok": "成功",
    "already": "已完成",
    "need_login": "需短信登录",
    "dead": "登录失效",
    "fail": "失败",
}
MAX_DETAIL_LINES = 80


def _now(core: CoreConfig) -> datetime:
    return datetime.now(core.tz)


def _stamp(now: datetime) -> str:
    return now.strftime("%Y-%m-%d %H:%M")


def _write_json(path: Path, data: Any) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_suffix(path.suffix + f".tmp{os.getpid()}")
    tmp.write_text(json.dumps(data, ensure_ascii=False, indent=2, default=str), encoding="utf-8")
    os.replace(str(tmp), str(path))


def _outcome_summary(o: AccountOutcome) -> str:
    res = o.res or {}
    status = str(res.get("status") or "")
    text = STATUS_CN.get(status, status or "已完成")
    msg = str(res.get("msg") or "").strip()
    if msg and status not in ("ok", "already"):
        text += f"（{msg[:80]}）"
    return text


def _mask_mobile(mobile: str) -> str:
    mobile = str(mobile or "")
    return f"{mobile[:3]}****{mobile[-4:]}" if len(mobile) == 11 else (mobile or "未知号码")


class Runner:
    """负责一轮执行：provider.run → 推送 → 落盘 last_result.json / last_push.json。"""

    def __init__(self, core: CoreConfig, providers: list[CarrierProvider]):
        self.core = core
        self.providers = providers
        self._run_lock = threading.Lock()
        self._log_lock = threading.Lock()
        self.logbook = LogBook(core.data_dir, getattr(core, "log_keep_days", 14))
        self.risk = RiskAlerter(core, lambda msg: self.log(msg))

    # ------------------------------------------------------------------ 日志
    def log(self, msg: str) -> None:
        now = _now(self.core)
        line = f"[{now.strftime('%m-%d %H:%M:%S')}] {msg}"
        with self._log_lock:
            print(line, flush=True)
            self.logbook.write(line, now.date())

    # ------------------------------------------------------------------ 执行
    def start_async(self, trigger: str = "web", only: set[str] | None = None) -> bool:
        """后台线程启动一轮（Web 立即执行用）；已有一轮在跑时返回 False。only=只跑这些手机号。"""
        if self._run_lock.locked():
            return False
        only_set = {str(m).strip() for m in only if str(m).strip()} if only else None
        threading.Thread(
            target=self.run_round, args=(trigger, False, only_set), name=f"run-{trigger}", daemon=True
        ).start()
        return True

    def run_round(self, trigger: str = "schedule", wait: bool = True, only: set[str] | None = None) -> bool:
        if not self._run_lock.acquire(blocking=wait):
            self.log("[调度] 上一轮任务仍在执行，跳过本次触发")
            return False
        try:
            self._run_round_locked(trigger, only)
            return True
        finally:
            self._run_lock.release()

    @staticmethod
    def _provider_has(provider: CarrierProvider, only: set[str]) -> bool:
        try:
            return any(a.mobile in only for a in provider.accounts)
        except Exception:  # noqa: BLE001 - 名单读取失败按不匹配处理
            return False

    def _run_round_locked(self, trigger: str, only: set[str] | None = None) -> None:
        core = self.core
        only = {str(m).strip() for m in (only or ()) if str(m).strip()} or None
        now = _now(core)
        stamp = _stamp(now)
        log = self.log
        scope = ("，账号：" + "、".join(_mask_mobile(m) for m in sorted(only))) if only else ""
        log(f"===== 开始执行一轮（触发={trigger}，v{__version__}{scope}）=====")
        doc: dict[str, Any] = {"version": __version__, "time": now.isoformat(timespec="seconds"), "trigger": trigger, "providers": {}}
        if only:
            doc["only"] = sorted(only)
        push_records: list[dict[str, Any]] = []
        matched = False

        for provider in self.providers:
            if only is not None and not self._provider_has(provider, only):
                continue
            matched = True
            log(f"--- {provider.name}（{provider.key}）---")
            notes: list[str] = []
            outcomes: list[AccountOutcome] = []
            try:
                outcomes, notes = provider.run(log, only=only)
            except Exception as exc:  # noqa: BLE001 - 单家运营商异常不影响其他家
                notes = [f"执行异常：{type(exc).__name__}: {exc}"]
                log(f"[错误] {provider.name} 执行异常：{type(exc).__name__}: {exc}")
                log(traceback.format_exc())
            for note in notes or []:
                log(f"[提示] {note}")
            for o in outcomes:
                log(f"[结果] {provider.name} 账号{o.account.index} {o.account.masked_mobile}：{_outcome_summary(o)}")
                try:
                    details = [str(x) for x in (provider.detail_lines(o) or []) if str(x).strip()]
                except Exception as exc:  # noqa: BLE001 - 明细只影响日志展示
                    details = []
                    log(f"[警告] {provider.name} 账号{o.account.index} 明细生成失败：{type(exc).__name__}: {exc}")
                for line in details[:MAX_DETAIL_LINES]:
                    log(f"    {line}")
                if len(details) > MAX_DETAIL_LINES:
                    log(f"    … 其余 {len(details) - MAX_DETAIL_LINES} 行省略（完整见 data/last_result.json）")
                if o.extra_error:
                    log(f"[警告] {provider.name} 账号{o.account.index} 扩展任务失败：{o.extra_error}")
            risks = self._alert_outcome_risks(provider, outcomes, trigger)

            doc["providers"][provider.key] = {
                "notes": [str(x) for x in (notes or [])],
                "outcomes": [
                    {
                        "index": o.account.index,
                        "name": o.account.name,
                        "mobile_masked": o.account.masked_mobile,
                        "managed": o.account.managed,
                        "status": str((o.res or {}).get("status") or ""),
                        "res": o.res or {},
                        "logs": [str(x) for x in (o.logs or [])[:120]],
                        "extra": o.extra,
                        "extra_error": o.extra_error,
                    }
                    for o in outcomes
                ],
            }
            if risks:
                doc["providers"][provider.key]["risks"] = risks
            self._push_provider(provider, outcomes, stamp, push_records)

        doc["push"] = push_records
        if only is not None and not matched:
            log("[调度] 指定账号不在当前账号名单中，未执行（可能已被删除）")
        try:
            _write_json(core.data_dir / "last_result.json", doc)
            _write_json(core.data_dir / "last_push.json", {"time": doc["time"], "results": push_records})
        except OSError as exc:
            log(f"[警告] 写入结果文件失败：{type(exc).__name__}: {exc}")

        log(f"===== 本轮执行结束（{stamp}）=====")

    def _alert_outcome_risks(self, provider: CarrierProvider, outcomes: list[AccountOutcome],
                             trigger: str) -> list[dict[str, Any]]:
        """识别签到结果里的风控信号并告警（即使后续常规推送失败 / push_mode=off 也独立发送）。"""
        found: list[dict[str, Any]] = []
        source_base = "定时签到" if trigger in ("schedule", "cli-once", "startup") else "签到手动触发"
        for o in outcomes:
            res = o.res or {}
            candidates = [(res.get("code"), res.get("msg"), source_base)]
            app = res.get("app")
            if isinstance(app, dict) and app:
                candidates.append((app.get("code"), app.get("msg"), "App 版签到"))
            for code, msg, source in candidates:
                rec = self.risk.alert(provider.key, provider.name, o.account.mobile,
                                      str(code or ""), str(msg or ""), source=source)
                if rec is not None:
                    found.append(rec)
        return found

    def _push_provider(
        self,
        provider: CarrierProvider,
        outcomes: list[AccountOutcome],
        stamp: str,
        push_records: list[dict[str, Any]],
    ) -> None:
        core = self.core
        log = self.log
        if not outcomes:
            return
        if core.push_mode == "off":
            return
        if not core.pushplus_token:
            log("[推送] 未配置 PUSHPLUS_TOKEN，跳过推送（结果见 data/last_result.json 与容器日志）")
            return

        messages: list[tuple[str, str]] = []
        if core.push_mode == "summary":
            messages.append(provider.compose_summary(outcomes, stamp))
        else:
            for o in outcomes:
                messages.extend(provider.compose([o], stamp))

        for title, content in messages:
            ok, detail = send_pushplus(
                core.pushplus_token,
                title,
                content,
                topic=core.pushplus_topic,
                template=core.pushplus_template,
            )
            rec = {"time": stamp, "provider": provider.key, "title": title, "ok": ok, "detail": detail}
            push_records.append(rec)
            if ok:
                log(f"[推送] ✅ {title}")
            else:
                log(f"[推送] ❌ {title} → {detail}")

    # ------------------------------------------------------------------ 保活
    def keepalive_once(self) -> None:
        for provider in self.providers:
            try:
                provider.keepalive(self.log)
            except Exception as exc:  # noqa: BLE001
                self.log(f"[保活] {provider.name} 检查异常：{type(exc).__name__}: {exc}")

    def refresh_all(self) -> list[str]:
        lines: list[str] = []
        for provider in self.providers:
            try:
                got = provider.refresh_all(self.log)
            except Exception as exc:  # noqa: BLE001
                got = [f"[{provider.name}] 刷新异常：{type(exc).__name__}: {exc}"]
            lines.extend(str(x) for x in (got or []))
        for ln in lines:
            self.log(f"[刷新] {ln}")
        return lines

    def next_run_text(self) -> str:
        return next_run(_now(self.core), self.core.run_at).strftime("%Y-%m-%d %H:%M")


# --------------------------------------------------------------------------- 模式
def cmd_check(core: CoreConfig) -> int:
    print(f"carrier-daily v{__version__} 自检")
    print(f"数据目录：{core.data_dir}")
    print(f"启用运营商：{', '.join(core.providers)}")
    print(f"运行时间：{', '.join(f'{h:02d}:{m:02d}' for h, m in core.run_at)}（{core.tz_name}）")
    print(f"推送方式：{core.push_mode}" + ("（未配置 PUSHPLUS_TOKEN，将只写日志与结果文件）" if core.push_mode != "off" and not core.pushplus_token else ""))
    print(f"日志目录：{core.data_dir / 'logs'}（按天保存，保留 {core.log_keep_days} 天；管理台页面也可查看）")
    print(f"管理台：http://{core.web_host}:{core.web_port}" + ("（已启用 WEB_ACCESS_KEY 访问口令）" if core.web_access_key else ""))
    print()

    providers = build_providers(core)
    hard_fail = False
    for provider in providers:
        print(f"【{provider.name}】")
        for line in provider.status_lines():
            print(f"  状态: {line}")
        lines = provider.check_lines()
        if not lines:
            print("  （无自检项）")
        for item in lines:
            ok, text = item[0], item[1]
            print(f"  {'✅' if ok else '⚠️ '} {text}")
            if not ok and any(k in text for k in ("引擎文件", "扩展引擎", "Node:")):
                hard_fail = True
        print()
    print("自检完成：" + ("存在必须修复的问题（见 ⚠️）" if hard_fail else "可以启动服务；未登录的账号请在管理台用短信验证码登录"))
    return 1 if hard_fail else 0


def cmd_once(core: CoreConfig) -> int:
    providers = build_providers(core)
    runner = Runner(core, providers)
    runner.run_round("cli-once", wait=True)
    return 0


def cmd_login(core: CoreConfig, args: list[str]) -> int:
    providers = build_providers(core)
    loginable = [p for p in providers if getattr(p, "login_web", False)]
    if not loginable:
        print("当前启用的运营商都不支持短信登录")
        return 2
    if args:
        key = args[0].strip().lower()
        phone = args[1].strip() if len(args) > 1 else None
        if key.isdigit() and len(key) == 11 and len(args) == 1:
            if len(loginable) != 1:
                print("有多个运营商可登录，请写成 --login <unicom|mobile> <手机号>")
                return 2
            phone, key = key, loginable[0].key
        target = next((p for p in loginable if p.key == key or p.name == args[0].strip()), None)
        if target is None:
            print(f"未找到可登录的运营商 {args[0]!r}；可选：{', '.join(p.key for p in loginable)}")
            return 2
    else:
        if len(loginable) != 1:
            print("请指定运营商：" + " / ".join(f"--login {p.key}" for p in loginable))
            return 2
        target, phone = loginable[0], None
    try:
        return int(target.cli_login(phone))
    except NotImplementedError:
        print(f"{target.name} 未实现命令行登录")
        return 2


def _scheduler_loop(runner: Runner, core: CoreConfig, stop: threading.Event) -> None:
    while not stop.is_set():
        now = _now(core)
        target = next_run(now, core.run_at)
        runner.log(f"[调度] 下一次定时执行：{target.strftime('%Y-%m-%d %H:%M')}")
        while not stop.is_set():
            left = (target - _now(core)).total_seconds()
            if left <= 0:
                break
            stop.wait(min(left, 30.0))
        if stop.is_set():
            break
        runner.run_round("schedule", wait=True)


def _keepalive_loop(runner: Runner, core: CoreConfig, stop: threading.Event) -> None:
    interval = max(60, int(core.keepalive_interval_min * 60))
    while not stop.wait(float(interval)):
        runner.keepalive_once()


def cmd_serve(core: CoreConfig) -> int:
    from .core.env import env_flag

    providers = build_providers(core)
    runner = Runner(core, providers)
    log = runner.log
    stop = threading.Event()

    if core.run_on_start:
        log("[启动] RUN_ON_START=true，后台先执行一轮")
        runner.start_async("startup")

    server = None
    if env_flag("WEB_ENABLE", True):
        ctx = WebContext(
            core,
            providers,
            run_now=lambda only=None: runner.start_async("web", only=only),
            refresh=runner.refresh_all,
            next_run_text=runner.next_run_text,
            log=log,
            risk=runner.risk,
        )
        try:
            server = make_server(ctx, core.web_host, core.web_port)
        except OSError as exc:
            log(f"[Web] 启动失败（{core.web_host}:{core.web_port}）：{exc}")
            return 1
        threading.Thread(target=server.serve_forever, kwargs={"poll_interval": 0.5}, name="web", daemon=True).start()
        log(f"[Web] 管理台已启动：http://{core.web_host}:{core.web_port}/" + ("（需要 WEB_ACCESS_KEY）" if core.web_access_key else ""))

    threading.Thread(target=_keepalive_loop, args=(runner, core, stop), name="keepalive", daemon=True).start()
    for provider in providers:
        for line in provider.status_lines():
            log(f"[启动] {line}")
    log(f"[启动] carrier-daily v{__version__} 已启动；保活间隔 {core.keepalive_interval_min} 分钟")

    try:
        _scheduler_loop(runner, core, stop)
    except KeyboardInterrupt:
        log("[退出] 收到中断信号，正在停止…")
    finally:
        stop.set()
        if server is not None:
            try:
                server.shutdown()
                server.server_close()
            except Exception:
                pass
    return 0


def cmd_health(core: CoreConfig) -> int:
    """容器健康检查：Web 管理台可访问即健康（设置了访问口令时 401 也算健康）。"""
    import urllib.error
    import urllib.request

    from .core.env import env_flag

    if not env_flag("WEB_ENABLE", True):
        return 0
    url = f"http://127.0.0.1:{core.web_port}/api/state"
    try:
        with urllib.request.urlopen(url, timeout=4) as resp:
            return 0 if resp.status == 200 else 1
    except urllib.error.HTTPError as exc:
        return 0 if exc.code == 401 else 1
    except Exception:
        return 1


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        prog="python3 -m app.main",
        description="中国联通 / 中国移动 每日签到（短信登录 + Web 管理台 + pushplus 推送）",
    )
    parser.add_argument("--check", action="store_true", help="自检配置、账号与引擎文件后退出")
    parser.add_argument("--once", action="store_true", help="立即执行一轮后退出（不启动 Web）")
    parser.add_argument("--login", nargs="*", metavar="ARG", help="终端短信登录：--login [unicom|mobile] [手机号]")
    parser.add_argument("--serve", action="store_true", help="常驻调度 + Web 管理台（默认行为）")
    parser.add_argument("--health", action="store_true", help=argparse.SUPPRESS)
    args = parser.parse_args(argv)

    try:
        core = load_core_config()
    except ValueError as exc:
        print(f"配置错误：{exc}", file=sys.stderr)
        return 2

    try:
        if args.check:
            return cmd_check(core)
        if args.once:
            return cmd_once(core)
        if args.login is not None:
            return cmd_login(core, list(args.login))
        if args.health:
            return cmd_health(core)
        return cmd_serve(core)
    except ValueError as exc:
        print(f"配置错误：{exc}", file=sys.stderr)
        return 2


if __name__ == "__main__":
    try:
        sys.exit(main())
    except ValueError as exc:
        print(f"配置错误：{exc}", file=sys.stderr)
        sys.exit(2)
