"""中国移动 provider：wx.10086.cn「签到有礼」网页渠道（微信/网页身份）+ 可选的 APP 身份。

- 网页渠道（channel=wechat）：管理台短信登录后做 info/prizeInfo + do/mark（原有的每日签到）。
- APP 身份（channel=app）：管理台「App 登录」（官方 APP 短信登录接口，偶发滑块 214100 需手动完成）
  保存 APP 会话后，用 qwhdsso appTokenLogin 换活动票，走 mark31/markstatus + mark31/domark
  （本月签到日历、App 奖品池）；APP 会话由保活定时续期。后续更多活动（周三充值日等）同样基于 APP 身份。
"""

from __future__ import annotations

import os
import re
import time

from ... import __version__
from ...core.accounts_book import PHONE_RE, AccountBook
from ...core.config import CoreConfig
from ..base import Account, AccountOutcome, CarrierProvider
from . import formatting
from .app_checkin import MobileAppCheckin
from .app_login import AppLoginSession, MobileAppLogin
from .sms_login import (
    MobileCredentialStore,
    MobileSmsError,
    MobileSmsLogin,
    MobileWebCheckin,
    mask_mobile,
    now_iso,
)

LOGIN_HINT = "尚未短信登录或会话已失效：请在管理页面点「获取验证码」重新登录"
APP_LOGIN_HINT = "尚未 App 登录或 App 会话已失效：请在管理页面点「App 登录」重新验证"
# 这些错误码表示登录态本身不可用了，需要用户重新短信登录
RELOGIN_CODES = ("ACTIVITY_LOGIN_REQUIRED", "CHANNEL_MISMATCH", "ACCOUNT_MISMATCH", "COOKIE_MISSING")
APP_RELOGIN_CODES = ("APP_LOGIN_REQUIRED", "ACTIVITY_LOGIN_REQUIRED", "CHANNEL_MISMATCH", "ACCOUNT_MISMATCH")
APP_REFRESH_INTERVAL = 4 * 3600  # APP 会话最早 4 小时续期一次（refreshSession 本身是官方保活接口）


class MobileProvider(CarrierProvider):
    key = "mobile"
    name = "中国移动"
    login_web = True

    def __init__(self, core: CoreConfig):
        super().__init__(core)
        self._env_mobiles: list[str] = []
        self.book = AccountBook(core.data_dir / "accounts.json")
        self.store = MobileCredentialStore(core.data_dir / "state" / "mobile.json")
        self.app_store = MobileCredentialStore(core.data_dir / "state" / "mobile_app.json")
        self.sms = MobileSmsLogin()
        self.checkin = MobileWebCheckin()
        self.app_login = MobileAppLogin()
        self.app_checkin = MobileAppCheckin()
        self._pending: dict[str, float] = {}

    # ------------------------------------------------------------------ 账号
    def load(self) -> None:
        raw = (os.environ.get("MOBILE_ACCOUNTS") or "").strip()
        mobiles: list[str] = []
        for part in re.split(r"[,\s;]+", raw):
            part = part.strip()
            if not part:
                continue
            if not PHONE_RE.match(part):
                raise ValueError("MOBILE_ACCOUNTS 里有非法条目（只填 11 位手机号，用逗号或空格分隔）")
            if part not in mobiles:
                mobiles.append(part)
        self._env_mobiles = mobiles

    @property
    def accounts(self) -> list[Account]:
        out: list[Account] = []
        for mobile in self._env_mobiles:
            out.append(Account(index=len(out) + 1, name=f"账号{len(out) + 1}", mobile=mobile, managed=True))
        seen = set(self._env_mobiles)
        for item in self.book.list(self.key):
            if item["mobile"] in seen:
                continue
            out.append(Account(index=len(out) + 1, name=item["name"] or f"账号{len(out) + 1}",
                               mobile=item["mobile"], managed=True))
            seen.add(item["mobile"])
        return out

    # ------------------------------------------------------------------ 状态 / 自检
    def _logged_in_count(self) -> int:
        return sum(1 for a in self.accounts if self.store.get(a.mobile))

    def _app_logged_in_count(self) -> int:
        return sum(1 for a in self.accounts if (self.app_store.get(a.mobile) or {}).get("cookie"))

    def status_lines(self) -> list[str]:
        accs = self.accounts
        paused = sum(1 for a in accs if self.is_paused(a.mobile))
        line = f"中国移动：账号 {len(accs)} 个（"
        if paused:
            line += f"已暂停 {paused} 个，"
        line += f"已保存登录态 {self._logged_in_count()} 个"
        app_count = self._app_logged_in_count()
        if app_count:
            line += f"，App 身份 {app_count} 个"
        return [line + "）"]

    def check_lines(self) -> list[tuple[bool, str]]:
        accs = self.accounts
        logged = [a for a in accs if self.store.get(a.mobile)]
        app_logged = [a for a in accs if (self.app_store.get(a.mobile) or {}).get("cookie")]
        paused = sum(1 for a in accs if self.is_paused(a.mobile))
        lines = [
            (bool(accs), f"[移动] 账号数: {len(accs)}" + ("" if accs else "（请在管理页面添加手机号并短信登录）")),
            (len(logged) == len(accs), f"[移动] 短信登录态: {len(logged)}/{len(accs)} 已登录"),
        ]
        if app_logged:
            lines.append((len(app_logged) == len(accs), f"[移动] App 身份: {len(app_logged)}/{len(accs)} 已登录"))
        if paused:
            lines.append((True, f"[移动] 已暂停: {paused} 个（跳过执行与保活）"))
        return lines

    # ------------------------------------------------------------------ 执行
    def _run_app(self, acc: Account, cred: dict) -> dict:
        """执行 App 身份签到（mark31），返回 res['app'] 结构。"""
        try:
            state = self.app_checkin.signin(cred, acc.mobile)
        except MobileSmsError as exc:
            status = "need_login" if exc.code in APP_RELOGIN_CODES else "fail"
            return {"status": status, "msg": str(exc), "code": exc.code}
        result = str(state.get("result") or "ok")
        return {
            "status": result if result in ("ok", "already") else "ok",
            "month_count": state.get("month_count"),
            "prize": state.get("prize") or "",
            "prize_note": state.get("prize_note") or "",
            "today_signed": bool(state.get("today_signed")),
            "msg": "",
        }

    def run(self, log, only: set[str] | None = None) -> tuple[list[AccountOutcome], list[str]]:
        notes: list[str] = []
        all_accounts = self.accounts
        accounts = all_accounts if only is None else [a for a in all_accounts if a.mobile in only]
        if only is None:
            log(f"[每日签到] 中国移动：共 {len(accounts)} 个账号")
        else:
            log(f"[每日签到] 中国移动：指定账号 {len(accounts)}/{len(all_accounts)} 个")
        outcomes: list[AccountOutcome] = []
        accounts = self.active_accounts(accounts, log, action="签到")
        for acc in accounts:
            web_cred = self.store.get(acc.mobile)
            app_cred = self.app_store.get(acc.mobile)
            has_web = bool(web_cred and web_cred.get("cookies"))
            has_app = bool(app_cred and app_cred.get("cookie"))
            if not has_web and not has_app:
                outcomes.append(AccountOutcome(
                    account=acc, res={"status": "need_login", "msg": LOGIN_HINT},
                ))
                continue
            res: dict = {}
            logs: list[str] = []
            if has_web:
                try:
                    state = self.checkin.signin(web_cred["cookies"], acc.mobile)
                except MobileSmsError as exc:
                    if exc.code in RELOGIN_CODES:
                        res = {"status": "need_login", "msg": str(exc), "code": exc.code}
                    else:
                        res = {"status": "fail", "msg": str(exc), "code": exc.code}
                else:
                    result = str(state.get("result") or "ok")
                    res = {
                        "status": result if result in ("ok", "already") else "ok",
                        "msg": "",
                        "markedTimes": state.get("marked_times"),
                        "totalMarkTimes": state.get("total_times"),
                        "prizes": state.get("prizes") or [],
                    }
                    labels = {
                        "ok": "今日签到成功",
                        "already": "今日已签到，无需重复",
                    }
                    logs = [labels.get(result, "今日签到完成")]
                    if state.get("cycle_complete"):
                        logs.append(f"本周期已签满 {state.get('total_times')} 天")
            if has_app:
                app_res = self._run_app(acc, app_cred)
                res["app"] = app_res
                app_ok = app_res.get("status") in ("ok", "already")
                if not has_web:
                    # 只有 App 身份：用它作为该账号的顶层状态（推送/日志照常显示）
                    res["status"] = app_res["status"]
                    res["msg"] = app_res.get("msg") or ""
                elif app_ok and res.get("status") in ("need_login", "fail"):
                    # 网页渠道只是失效/异常，App 版已成功：不把整体状态误报为需登录
                    web_code = str(res.get("code") or "")
                    res["web_status"] = res.get("status")
                    res["status"] = app_res["status"]
                    res["msg"] = ""
                    if res["web_status"] == "need_login":
                        logs.append("网页渠道会话已失效（App 版照常执行；如需网页版奖品请在管理页面点「去登录」）")
                    else:
                        logs.append(f"网页渠道执行异常（{web_code or '未知'}），已由 App 版完成今日签到")
            outcomes.append(AccountOutcome(account=acc, res=res, logs=logs))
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
        res = outcome.res or {}
        lines = formatting.prize_lines(res)
        lines.extend(formatting.app_lines(res))
        lines.extend(str(x).rstrip() for x in (outcome.logs or []) if str(x).strip())
        return lines

    # ------------------------------------------------------------------ 保活 / 刷新
    def _refresh_app_cred(self, acc: Account, cred: dict, log=None) -> tuple[bool, str]:
        """调用 APP refreshSession（必要时 refreshToken）续期并回写。"""
        session = AppLoginSession.from_credential(cred)
        try:
            session.refresh()
        except MobileSmsError as exc:
            required = bool(getattr(exc, "login_required", False))
            if required and log is not None:
                log(f"[保活] 中国移动 账号{acc.index} {acc.masked_mobile} App 会话已失效（{exc}），"
                    f"请到管理页面重新「App 登录」")
            return False, str(exc)
        updated = {**cred, **session.export(), "saved_at": cred.get("saved_at") or now_iso()}
        self.app_store.save(acc.mobile, updated)
        return True, ""

    def keepalive(self, log) -> None:
        """网页会话无 renew 接口，仅做静默巡检；App 会话按间隔调用官方 refreshSession 续期。已暂停账号完全跳过。"""
        for acc in self.accounts:
            if self.is_paused(acc.mobile):
                continue
            cred = self.store.get(acc.mobile)
            if cred and cred.get("cookies"):
                try:
                    self.checkin.status(cred["cookies"], acc.mobile)
                except MobileSmsError as exc:
                    if exc.code in RELOGIN_CODES:
                        log(f"[保活] 中国移动 账号{acc.index} {acc.masked_mobile} 会话已失效，请到管理页面重新短信登录")
                    # 网络抖动等临时错误不打扰
                except Exception:
                    pass
            app_cred = self.app_store.get(acc.mobile)
            if app_cred and app_cred.get("cookie"):
                age = time.time() - float(app_cred.get("refreshed_at") or 0)
                if age >= APP_REFRESH_INTERVAL:
                    ok, _msg = self._refresh_app_cred(acc, app_cred, log)
                    if ok:
                        log(f"[保活] 中国移动 账号{acc.index} {acc.masked_mobile} App 会话已续期")

    def refresh_all(self, log) -> list[str]:
        out: list[str] = []
        for acc in self.accounts:
            if self.is_paused(acc.mobile):
                out.append(f"[移动] 账号{acc.index} {acc.masked_mobile}: 已暂停（跳过校验，恢复后再试）")
                continue
            cred = self.store.get(acc.mobile)
            if not cred or not cred.get("cookies"):
                out.append(f"[移动] 账号{acc.index} {acc.masked_mobile}: 尚未短信登录")
            else:
                try:
                    state = self.checkin.status(cred["cookies"], acc.mobile)
                except MobileSmsError as exc:
                    out.append(f"[移动] 账号{acc.index} {acc.masked_mobile}: 会话校验失败（{exc}）")
                else:
                    out.append(
                        f"[移动] 账号{acc.index} {acc.masked_mobile}: 会话有效"
                        f"（今日{'已签' if state.get('today_signed') else '未签'}，"
                        f"本周期 {state.get('marked_times')}/{state.get('total_times')}）"
                    )
            app_cred = self.app_store.get(acc.mobile)
            if app_cred and app_cred.get("cookie"):
                try:
                    state = self.app_checkin.status(app_cred, acc.mobile)
                except MobileSmsError as exc:
                    out.append(f"[移动] 账号{acc.index} {acc.masked_mobile}: App 身份校验失败（{exc}）")
                else:
                    count = state.get("month_count")
                    out.append(
                        f"[移动] 账号{acc.index} {acc.masked_mobile}: App 身份有效"
                        f"（App 版今日{'已签' if state.get('today_signed') else '未签'}，"
                        f"本月 {count if count is not None else '?'} 天）"
                    )
        return out

    # ------------------------------------------------------------------ 管理页面 API
    def web_accounts(self) -> list[dict]:
        rows: list[dict] = []
        for acc in self.accounts:
            cred = self.store.get(acc.mobile)
            app_cred = self.app_store.get(acc.mobile) or {}
            rows.append({
                "mobile": acc.mobile,
                "mobile_masked": acc.masked_mobile,
                "name": acc.name,
                "managed": True,
                "source": "env" if acc.mobile in self._env_mobiles else "web",
                "logged_in": bool(cred),
                "updated_at": str((cred or {}).get("saved_at") or ""),
                "login_hint": "" if cred else LOGIN_HINT,
                "app_logged_in": bool(app_cred.get("cookie")),
                "app_updated_at": str(app_cred.get("saved_at") or "") if app_cred.get("cookie") else "",
                "paused": self.is_paused(acc.mobile),
                "risk": self.risk_info(acc.mobile) or {},
            })
        return rows

    def web_send_sms(self, mobile: str, name: str = "", result_token: str = "") -> dict:
        mobile = (mobile or "").strip()
        if not PHONE_RE.match(mobile):
            return {"ok": False, "message": "请输入 11 位中国大陆手机号"}
        try:
            self.book.add(self.key, mobile, name or "")
            res = self.sms.send_sms(mobile)
        except MobileSmsError as exc:
            out = {"ok": False, "message": str(exc), "code": exc.code}
            if exc.retry_after:
                out["retry_after"] = exc.retry_after
            return out
        except ValueError as exc:
            return {"ok": False, "message": str(exc)}
        self._pending[mobile] = time.time()
        return {"ok": True, "status": "sent", "message": res.get("message") or "验证码已发送", "retry_after": 60}

    def web_login(self, mobile: str, code: str) -> dict:
        mobile = (mobile or "").strip()
        try:
            cred = self.sms.login(mobile, code)
        except MobileSmsError as exc:
            out = {"ok": False, "message": str(exc), "code": exc.code}
            if exc.retry_after:
                out["retry_after"] = exc.retry_after
            return out
        try:
            self.book.add(self.key, mobile, "")
        except ValueError:
            pass
        self.store.save(mobile, cred)
        self._pending.pop(mobile, None)
        return {
            "ok": True,
            "message": f"{mask_mobile(mobile)} 登录成功，会话已保存",
            "mobile_masked": mask_mobile(mobile),
        }

    # ---- App 身份（官方 APP 短信登录接口）
    def web_app_send_sms(self, mobile: str, name: str = "") -> dict:
        mobile = (mobile or "").strip()
        if not PHONE_RE.match(mobile):
            return {"ok": False, "message": "请输入 11 位中国大陆手机号"}
        try:
            self.book.add(self.key, mobile, name or "")
            res = self.app_login.send_sms(mobile)
        except MobileSmsError as exc:
            out = {"ok": False, "message": str(exc), "code": exc.code}
            if exc.retry_after:
                out["retry_after"] = exc.retry_after
            return out
        except ValueError as exc:
            return {"ok": False, "message": str(exc)}
        return {"ok": True, "status": "sent", "message": res.get("message") or "验证码已发送", "retry_after": 60}

    def web_app_login(self, mobile: str, code: str, risk_token: str = "", challenge_id: str = "") -> dict:
        mobile = (mobile or "").strip()
        try:
            cred = self.app_login.login(mobile, code, risk_token=risk_token, challenge_id=challenge_id)
        except MobileSmsError as exc:
            out: dict = {"ok": False, "message": str(exc), "code": exc.code}
            if exc.retry_after:
                out["retry_after"] = exc.retry_after
            if exc.challenge:
                out["challenge"] = exc.challenge
            return out
        self.app_store.save(mobile, cred)
        try:
            self.book.add(self.key, mobile, "")
        except ValueError:
            pass
        return {
            "ok": True,
            "message": f"{mask_mobile(mobile)} App 登录成功，App 身份已保存",
            "mobile_masked": mask_mobile(mobile),
        }

    def web_remove_account(self, mobile: str) -> dict:
        mobile = (mobile or "").strip()
        if mobile in self._env_mobiles:
            return {"ok": False, "message": "该号码写在 .env 的 MOBILE_ACCOUNTS 中，请修改 .env 后重启容器"}
        removed = self.book.remove(self.key, mobile)
        existed = bool(removed or self.store.get(mobile) or self.app_store.get(mobile))
        self.store.delete(mobile)
        self.app_store.delete(mobile)
        self.sms.forget(mobile)
        self.app_login.forget(mobile)
        self._pending.pop(mobile, None)
        self.forget_control(mobile)
        if not existed:
            return {"ok": False, "message": "未找到该号码"}
        return {"ok": True, "message": f"已删除 {mask_mobile(mobile)} 及其登录态"}

    # ------------------------------------------------------------------ 终端登录
    def cli_login(self, phone: str | None = None) -> int:
        mobile = (phone or "").strip()
        if not mobile:
            accs = self.accounts
            if len(accs) == 1:
                mobile = accs[0].mobile
            else:
                mobile = input("请输入要登录的移动手机号: ").strip()
        if not PHONE_RE.match(mobile):
            print("手机号格式错误（应为 11 位中国大陆手机号）")
            return 2
        try:
            self.book.add(self.key, mobile, "")
            self.sms.send_sms(mobile)
        except (MobileSmsError, ValueError) as exc:
            print(f"发送验证码失败: {exc}")
            return 1
        print(f"验证码已发送到 {mask_mobile(mobile)}，请查看短信。")
        code = input("请输入 6 位短信验证码: ").strip()
        try:
            cred = self.sms.login(mobile, code)
        except MobileSmsError as exc:
            print(f"登录失败: {exc}")
            return 1
        self.store.save(mobile, cred)
        print(f"✅ {mask_mobile(mobile)} 登录成功，登录态已保存（data/state/mobile.json）")
        return 0
