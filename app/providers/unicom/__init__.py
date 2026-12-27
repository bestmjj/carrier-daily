"""中国联通 provider：短信登录态 + 主脚本(ohhh) + 扩展任务(cu-tools)。"""

from __future__ import annotations

import os
import shutil
import time
from pathlib import Path

from ... import __version__
from ...core.accounts_book import AccountBook
from ...core.config import CoreConfig
from ...core.env import env_float
from ..base import Account, AccountOutcome, CarrierProvider
from . import formatting
from .accounts import PHONE_RE, engine_line, parse_accounts
from .engine import (
    EngineConfig,
    read_cache,
    run_cu_extras,
    run_main_engine,
    seed_tokens,
    write_cache,
)
from .sms_login import (
    CredentialStore,
    UnicomSmsClient,
    UnicomSmsError,
    complete_login,
    mask_mobile,
    refresh_due,
)

LOGIN_HINT = "尚未短信登录或登录态已失效：请在管理页面点「获取验证码」重新登录"


class UnicomProvider(CarrierProvider):
    key = "unicom"
    name = "中国联通"
    login_web = True

    def __init__(self, core: CoreConfig):
        super().__init__(core)
        self._env_accounts: list[Account] = []
        self._env_mobiles: set[str] = set()
        self.book = AccountBook(core.data_dir / "accounts.json")
        self.store = CredentialStore(core.data_dir / "state" / "unicom.json")
        self.client = UnicomSmsClient()
        self.engine = EngineConfig.from_env(core)
        self.refresh_hours = env_float("UNICOM_TOKEN_REFRESH_HOURS", 12.0, 0.0)
        self._pending: dict[str, dict] = {}

    # ------------------------------------------------------------------ 账号
    def load(self) -> None:
        raw = (os.environ.get("UNICOM_ACCOUNTS") or os.environ.get("unicom") or "").strip()
        self._env_accounts = parse_accounts(raw) if raw else []
        self._env_mobiles = {a.mobile for a in self._env_accounts if a.mobile}

    @property
    def accounts(self) -> list[Account]:
        out: list[Account] = []
        seen: set[str] = set()
        for a in self._env_accounts:
            out.append(Account(index=len(out) + 1, name=a.name or f"账号{len(out) + 1}",
                               mobile=a.mobile, token=a.token, managed=a.managed))
            if a.mobile:
                seen.add(a.mobile)
        for item in self.book.list(self.key):
            if item["mobile"] in seen:
                continue
            out.append(Account(index=len(out) + 1, name=item["name"] or f"账号{len(out) + 1}",
                               mobile=item["mobile"], managed=True))
            seen.add(item["mobile"])
        return out

    # ------------------------------------------------------------------ 状态 / 自检
    def _logged_in_count(self) -> int:
        return sum(1 for a in self.accounts if a.managed and self.store.get(a.mobile))

    def status_lines(self) -> list[str]:
        accs = self.accounts
        paused = sum(1 for a in accs if self.is_paused(a.mobile))
        return [f"中国联通：账号 {len(accs)} 个（"
                + (f"已暂停 {paused} 个，" if paused else "")
                + f"已保存登录态 {self._logged_in_count()} 个）"]

    def check_lines(self) -> list[tuple[bool, str]]:
        accs = self.accounts
        out: list[tuple[bool, str]] = []
        out.append((bool(accs), f"账号数: {len(accs)}" + ("" if accs else "（请在管理页面添加手机号并短信登录）")))
        managed = [a for a in accs if a.managed]
        logged = [a for a in managed if self.store.get(a.mobile)]
        if managed:
            out.append((len(logged) == len(managed),
                        f"短信登录态: {len(logged)}/{len(managed)} 已登录" + ("" if len(logged) == len(managed) else "（未登录的账号请在管理页面获取验证码）")))
        paused = sum(1 for a in accs if self.is_paused(a.mobile))
        if paused:
            out.append((True, f"已暂停: {paused} 个（跳过执行与保活）"))
        for p in ("unicom_signin.js", "unicom_tasks.py", "chinaUnicom.py", "sendNotify.js"):
            out.append(((self.engine.engine_dir / p).exists(), f"引擎文件 {p}"))
        cu_tasks_dir = self.engine.engine_dir.parent / "cu" / "cu_tasks"
        out.append((cu_tasks_dir.is_dir(), "扩展引擎 cu_tasks"))
        out.append((bool(shutil.which("node")), f"Node: {shutil.which('node') or '未找到（容器内应为 /usr/local/bin/node）'}"))
        return out

    # ------------------------------------------------------------------ 登录态准备
    def _prepare(self, log, accounts: list[Account] | None = None) -> tuple[list[tuple[Account, str]], dict[int, str]]:
        """返回 (可执行账号+token, {index: 跳过原因})。"""
        runnable: list[tuple[Account, str]] = []
        blocked: dict[int, str] = {}
        for acc in (self.accounts if accounts is None else accounts):
            if not acc.managed:
                if acc.token:
                    runnable.append((acc, acc.token))
                else:
                    blocked[acc.index] = "静态 token 账号缺少 ecs_token"
                continue
            cred = self.store.get(acc.mobile)
            if not cred or not cred.get("token_online") and not cred.get("ecs_token"):
                blocked[acc.index] = LOGIN_HINT
                continue
            if cred.get("token_online") and refresh_due(cred, self.refresh_hours):
                try:
                    cred = self.client.refresh(cred)
                    self.store.save(acc.mobile, cred)
                    log(f"[登录态] 账号{acc.index} 已刷新登录态（token_online 轮换成功）")
                except UnicomSmsError as exc:
                    log(f"[登录态] 账号{acc.index} 刷新失败: {exc}；先沿用旧 ecs_token 尝试")
            token = str(cred.get("ecs_token") or "").strip()
            if not token:
                blocked[acc.index] = LOGIN_HINT
                continue
            runnable.append((acc, token))
        return runnable, blocked

    # ------------------------------------------------------------------ 执行
    def run(self, log, only: set[str] | None = None) -> tuple[list[AccountOutcome], list[str]]:
        notes: list[str] = []
        all_accounts = self.accounts
        accounts = all_accounts if only is None else [a for a in all_accounts if a.mobile in only]
        accounts = self.active_accounts(accounts, log, action="签到")
        if only is None:
            log(f"[登录态] 中国联通：共 {len(accounts)} 个账号")
        else:
            log(f"[登录态] 中国联通：指定账号 {len(accounts)}/{len(all_accounts)} 个")
        runnable, blocked = self._prepare(log, accounts)
        log(f"[登录态] 可执行 {len(runnable)}/{len(accounts)} 个")

        by_index: dict[int, AccountOutcome] = {}

        for acc in accounts:
            if acc.index in blocked:
                by_index[acc.index] = AccountOutcome(
                    account=acc,
                    res={"status": "need_login" if acc.managed else "fail", "msg": blocked[acc.index]},
                )

        engine_error = ""
        extras_error = ""
        if runnable:
            cfg = self.engine
            cfg.data_dir.mkdir(parents=True, exist_ok=True)
            # 1) 缓存播种：把新鲜 token 写进 data 缓存与引擎缓存，扩展脚本按手机号取用
            tokens = {acc.mobile: tok for acc, tok in runnable if acc.mobile}
            data_cache = seed_tokens(read_cache(cfg.cache_path), tokens)
            engine_cache = seed_tokens(read_cache(cfg.engine_cache_path), tokens)
            write_cache(cfg.cache_path, data_cache)
            write_cache(cfg.engine_cache_path, engine_cache)

            # 2) 主脚本（签到区/任务中心/月签 + chinaUnicom.py 10 模块）
            accounts_text = "\n".join(engine_line(acc, tok) for acc, tok in runnable)
            result, engine_error = run_main_engine(cfg, accounts_text, log)
            main_results: list = []
            all_accounts: list = []
            if result:
                main_results = list(result.get("results") or [])
                all_block = result.get("all") if isinstance(result.get("all"), dict) else {}
                all_accounts = list(all_block.get("accounts") or [])
            if engine_error:
                notes.append(f"主任务异常：{engine_error}")

            mobile_runnable = [acc for acc, _ in runnable if acc.mobile]
            for pos, (acc, _tok) in enumerate(runnable):
                res = main_results[pos] if pos < len(main_results) and isinstance(main_results[pos], dict) else None
                if res is None:
                    res = {"status": "fail", "msg": engine_error or "主脚本未返回该账号结果"}
                else:
                    res = dict(res)
                logs: list[str] = []
                if acc in mobile_runnable:
                    mpos = mobile_runnable.index(acc)
                    if mpos < len(all_accounts) and isinstance(all_accounts[mpos], dict):
                        logs = [str(x) for x in (all_accounts[mpos].get("logs") or [])]
                by_index[acc.index] = AccountOutcome(account=acc, res=res, logs=logs)

            # 3) 合并引擎写回的缓存（deviceCode 等）到 data 缓存
            merged = seed_tokens(read_cache(cfg.engine_cache_path), tokens)
            for k, v in read_cache(cfg.cache_path).items():
                merged.setdefault(k, v)
            write_cache(cfg.cache_path, merged)

            # 4) cu-tools 扩展任务（通通乡村 / 福利商城九宫格 / 好运开转）
            items = [{"index": acc.index, "mobile": acc.mobile} for acc, _ in runnable if acc.mobile]
            extras_map, extras_error = run_cu_extras(cfg, items, cfg.cache_path, log)
            if extras_error:
                notes.append(f"cu-tools 扩展任务异常：{extras_error}")
            for idx, rec in extras_map.items():
                if idx in by_index:
                    by_index[idx].extra = rec
            for outcome in by_index.values():
                outcome.extra_error = extras_error

        outcomes = [by_index[a.index] for a in accounts if a.index in by_index]
        return outcomes, notes

    # ------------------------------------------------------------------ 推送文案
    def compose(self, outcomes: list[AccountOutcome], stamp: str) -> list[tuple[str, str]]:
        return [
            (formatting.account_title(o.account, __version__), formatting.build_account_content(o, stamp))
            for o in outcomes
        ]

    def compose_summary(self, outcomes: list[AccountOutcome], stamp: str) -> tuple[str, str]:
        return formatting.build_summary_content(outcomes, stamp, __version__)

    def detail_lines(self, outcome: AccountOutcome) -> list[str]:
        lines = formatting.clean_lines(outcome.logs)
        if outcome.extra:
            lines.extend(formatting.clean_lines(outcome.extra.get("logs") or []))
        return lines

    # ------------------------------------------------------------------ 保活 / 刷新
    def keepalive(self, log) -> None:
        for acc in self.accounts:
            if not acc.managed or self.is_paused(acc.mobile):
                continue
            cred = self.store.get(acc.mobile)
            if not cred or not cred.get("token_online"):
                continue
            if not refresh_due(cred, self.refresh_hours):
                continue
            try:
                self.store.save(acc.mobile, self.client.refresh(cred))
                log(f"[保活] 中国联通 账号{acc.index} {acc.masked_mobile} 登录态已刷新")
            except UnicomSmsError as exc:
                log(f"[保活] 中国联通 账号{acc.index} {acc.masked_mobile} 刷新失败: {exc}")

    def refresh_all(self, log) -> list[str]:
        out: list[str] = []
        for acc in self.accounts:
            if self.is_paused(acc.mobile):
                out.append(f"账号{acc.index} {acc.masked_mobile}: 已暂停（跳过校验，恢复后再试）")
                continue
            if not acc.managed:
                out.append(f"账号{acc.index} {acc.masked_mobile}: 静态 token 账号，无需刷新")
                continue
            cred = self.store.get(acc.mobile)
            if not cred:
                out.append(f"账号{acc.index} {acc.masked_mobile}: 尚未短信登录")
                continue
            try:
                self.store.save(acc.mobile, self.client.refresh(cred))
                out.append(f"账号{acc.index} {acc.masked_mobile}: 登录态已刷新")
            except UnicomSmsError as exc:
                out.append(f"账号{acc.index} {acc.masked_mobile}: 刷新失败（{exc}）")
        return out

    # ------------------------------------------------------------------ 管理页面 API
    def web_accounts(self) -> list[dict]:
        rows: list[dict] = []
        for acc in self.accounts:
            cred = self.store.get(acc.mobile) if acc.managed else None
            rows.append({
                "mobile": acc.mobile,
                "mobile_masked": acc.masked_mobile,
                "name": acc.name,
                "managed": acc.managed,
                "source": "env" if acc.mobile in self._env_mobiles or not acc.managed else "web",
                "logged_in": bool(cred),
                "updated_at": str((cred or {}).get("updated_at") or ""),
                "login_hint": "" if (cred or not acc.managed) else LOGIN_HINT,
                "paused": self.is_paused(acc.mobile),
                "risk": self.risk_info(acc.mobile) or {},
            })
        return rows

    def _rate_ok(self, mobile: str) -> tuple[bool, int]:
        pend = self._pending.get(mobile)
        if not pend:
            return True, 0
        left = 60 - (time.time() - float(pend.get("sent_at") or 0))
        return (left <= 0), max(0, int(left))

    def web_send_sms(self, mobile: str, name: str = "", result_token: str = "") -> dict:
        mobile = (mobile or "").strip()
        if not PHONE_RE.match(mobile):
            return {"ok": False, "message": "请输入 11 位中国大陆手机号"}
        ok, wait = self._rate_ok(mobile)
        if not ok:
            return {"ok": False, "message": f"验证码已发送，请 {wait} 秒后再试", "retry_after": wait}
        try:
            self.book.add(self.key, mobile, name or "")
            device = self.store.device(mobile)
            res = self.client.send_code(mobile, device, result_token or "")
        except ValueError as exc:
            return {"ok": False, "message": str(exc)}
        except UnicomSmsError as exc:
            return {"ok": False, "message": str(exc), "code": str(getattr(exc, "code", "") or "")}
        self._pending[mobile] = {
            "status": res.get("status"),
            "challenge_mobile": res.get("challenge_mobile", ""),
            "sent_at": time.time() if res.get("status") == "sent" else 0.0,
        }
        if res.get("status") == "captcha_required":
            return {
                "ok": True,
                "status": "captcha_required",
                "challenge_mobile": res.get("challenge_mobile", ""),
                "message": "联通要求图形验证码校验，请在弹出的验证码窗口完成验证",
            }
        return {"ok": True, "status": "sent", "message": res.get("message") or "验证码已发送"}

    def web_captcha(self, mobile: str, challenge_mobile: str, ticket: str, rand_str: str) -> dict:
        mobile = (mobile or "").strip()
        if not PHONE_RE.match(mobile):
            return {"ok": False, "message": "手机号格式错误"}
        try:
            device = self.store.device(mobile)
            token = self.client.validate_captcha(device, challenge_mobile, ticket, rand_str)
        except UnicomSmsError as exc:
            return {"ok": False, "message": str(exc)}
        pend = self._pending.get(mobile)
        if pend is not None:
            pend["challenge_mobile"] = ""
        return {"ok": True, "result_token": token}

    def web_login(self, mobile: str, code: str) -> dict:
        mobile = (mobile or "").strip()
        pend = self._pending.get(mobile)
        if not pend or pend.get("status") != "sent" or time.time() - float(pend.get("sent_at") or 0) > 600:
            return {"ok": False, "message": "请先获取短信验证码（有效期 10 分钟）"}
        try:
            complete_login(self.store, self.client, mobile, code)
        except UnicomSmsError as exc:
            return {"ok": False, "message": str(exc), "code": str(getattr(exc, "code", "") or "")}
        self._pending.pop(mobile, None)
        return {"ok": True, "message": f"{mask_mobile(mobile)} 登录成功，登录态已保存并自动续期", "mobile_masked": mask_mobile(mobile)}

    def web_remove_account(self, mobile: str) -> dict:
        mobile = (mobile or "").strip()
        if mobile in self._env_mobiles:
            return {"ok": False, "message": "该号码写在 .env 的 UNICOM_ACCOUNTS 中，请修改 .env 后重启容器"}
        removed = self.book.remove(self.key, mobile)
        existed = bool(removed or self.store.get(mobile))
        self.store.delete_account(mobile)
        self._pending.pop(mobile, None)
        self.forget_control(mobile)
        if not existed:
            return {"ok": False, "message": "未找到该号码"}
        return {"ok": True, "message": f"已删除 {mask_mobile(mobile)} 及其登录态"}

    # ------------------------------------------------------------------ 终端登录
    def cli_login(self, phone: str | None = None) -> int:
        mobile = (phone or "").strip()
        if not mobile:
            accs = [a for a in self.accounts if a.managed]
            if len(accs) == 1:
                mobile = accs[0].mobile
            else:
                mobile = input("请输入要登录的联通手机号: ").strip()
        if not PHONE_RE.match(mobile):
            print("手机号格式错误（应为 11 位中国大陆手机号）")
            return 2
        self.book.add(self.key, mobile)
        try:
            device = self.store.device(mobile)
            res = self.client.send_code(mobile, device)
        except UnicomSmsError as exc:
            print(f"发送验证码失败: {exc}")
            return 1
        if res.get("status") == "captcha_required":
            print("联通要求图形验证码校验，命令行无法完成。请改用网页管理页面：")
            print("  浏览器打开 http://<服务器IP>:8788  →  输入手机号 → 获取验证码（会弹出图形验证码）")
            return 1
        print(f"验证码已发送到 {mask_mobile(mobile)}，请查看短信。")
        code = input("请输入 6 位短信验证码: ").strip()
        try:
            complete_login(self.store, self.client, mobile, code)
        except UnicomSmsError as exc:
            print(f"登录失败: {exc}")
            return 1
        print(f"✅ {mask_mobile(mobile)} 登录成功，登录态已保存（data/state/unicom.json）")
        return 0
