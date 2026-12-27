"""运营商 provider 抽象：新增一家运营商只需实现一个 CarrierProvider 子类并注册。"""

from __future__ import annotations

from dataclasses import dataclass, field
from datetime import datetime
from typing import TYPE_CHECKING, Any

from ..core.pause import PauseBook
from ..core.risk import RiskBook

if TYPE_CHECKING:  # pragma: no cover
    from ..core.config import CoreConfig


@dataclass
class Account:
    """一个运营商账号。

    managed=True  → 短信登录态由 data/state/<provider>.json 托管（本工具负责登录/续期）
    token 非空    → 手工粘贴的静态 ecs_token（兜底，不续期）
    """

    index: int
    name: str
    mobile: str = ""
    token: str = ""
    managed: bool = False

    @property
    def masked_mobile(self) -> str:
        if len(self.mobile) == 11:
            return f"{self.mobile[:3]}****{self.mobile[-4:]}"
        return self.mobile or "未知号码"


@dataclass
class AccountOutcome:
    """一个账号一轮执行的完整结果，用于组装推送。"""

    account: Account
    res: dict
    logs: list[str] = field(default_factory=list)
    extra: dict | None = None
    extra_error: str = ""


class CarrierProvider:
    """运营商插件的统一接口。

    必选：key / name、load()、run()、compose()。
    可选（按需实现）：status_lines()、check_lines()、keepalive()、
    refresh_all()、login 网页相关（login_page_html / login_web_api）。
    """

    key: str = ""
    name: str = ""

    def __init__(self, core: "CoreConfig"):
        self.core = core
        self._accounts: list[Account] = []
        self.pause_book = PauseBook(core.data_dir / "paused.json")
        self.risk_book = RiskBook(core.data_dir / "risk_alerts.json")

    # ------------------------------------------------------------------ 暂停 / 风控标记
    def is_paused(self, mobile: str) -> bool:
        """该账号是否被手动暂停（暂停后跳过签到、保活与校验）。"""
        return self.pause_book.is_paused(self.key, mobile)

    def paused_mobiles(self) -> set[str]:
        return self.pause_book.paused_set(self.key)

    def set_paused(self, mobile: str, paused: bool) -> bool:
        return self.pause_book.set_paused(self.key, mobile, bool(paused))

    def active_accounts(self, accounts: list[Account], log, *, action: str = "签到") -> list[Account]:
        """过滤掉已暂停的账号，并在日志里注明跳过（用于 run / 保活等自动流程）。"""
        out: list[Account] = []
        for acc in accounts:
            if self.is_paused(acc.mobile):
                log(f"[暂停] {self.name} 账号{acc.index} {acc.masked_mobile} 已暂停，跳过{action}")
                continue
            out.append(acc)
        return out

    def risk_info(self, mobile: str) -> dict | None:
        """最近一次风控告警记录（管理台显示「风控」标签用）。"""
        return self.risk_book.last(self.key, mobile)

    def forget_control(self, mobile: str) -> None:
        """删除账号时一并清除暂停与风控标记。"""
        try:
            self.pause_book.set_paused(self.key, mobile, False)
        except ValueError:
            pass
        self.risk_book.clear(self.key, mobile)

    # ------------------------------------------------------------------ 账号
    @property
    def accounts(self) -> list[Account]:
        return self._accounts

    def load(self) -> None:
        """从环境变量加载配置与账号；失败抛 ValueError（信息里不要回显凭据）。"""
        raise NotImplementedError

    # ------------------------------------------------------------------ 展示
    def status_lines(self) -> list[str]:
        return []

    def check_lines(self) -> list[tuple[bool, str]]:
        """自检条目：(是否通过, 文案)。"""
        return []

    # ------------------------------------------------------------------ 执行
    def run(self, log, only: set[str] | None = None) -> tuple[list[AccountOutcome], list[str]]:
        """执行一轮，返回 (每账号结果, 需要追加到日志的全局提示)。

        only 为手机号集合时只执行这些账号（管理台「执行」单个账号）；None = 全部账号。
        """
        raise NotImplementedError

    def compose(self, outcomes: list[AccountOutcome], stamp: str) -> list[tuple[str, str]]:
        """把一轮结果组装成若干条推送 (title, content)。"""
        raise NotImplementedError

    def detail_lines(self, outcome: AccountOutcome) -> list[str]:
        """该账号的签到明细行（写进运行日志/管理台）：默认取 run() 捕获的日志，可覆盖清洗。"""
        out = [str(x).rstrip() for x in (outcome.logs or []) if str(x).strip()]
        if outcome.extra:
            out.extend(str(x).rstrip() for x in (outcome.extra.get("logs") or []) if str(x).strip())
        return out

    def keepalive(self, log) -> None:
        """常驻期间的登录态保活钩子（如刷新 token）；默认不做事。"""
        return None

    def refresh_all(self, log) -> list[str]:
        """手动强制刷新登录态；返回每个账号的结果文案。"""
        return []

    # ------------------------------------------------------------------ 可选：登录
    login_web: bool = False

    def login_page_html(self) -> str:
        raise NotImplementedError

    def login_web_api(self, action: str, payload: dict) -> dict[str, Any]:
        raise NotImplementedError

    def cli_login(self, phone: str | None = None) -> int:
        raise NotImplementedError
