"""provider 注册表：按 key 懒加载对应运营商实现。"""

from __future__ import annotations

from typing import TYPE_CHECKING

from .base import Account, AccountOutcome, CarrierProvider

if TYPE_CHECKING:  # pragma: no cover
    from ..core.config import CoreConfig


def registry() -> dict[str, type[CarrierProvider]]:
    """内置运营商插件（新增运营商时在这里加一行）。"""
    from .mobile import MobileProvider
    from .unicom import UnicomProvider

    return {"unicom": UnicomProvider, "mobile": MobileProvider}


def build_providers(core: "CoreConfig") -> list[CarrierProvider]:
    reg = registry()
    out: list[CarrierProvider] = []
    for key in core.providers:
        cls = reg.get(key)
        if cls is None:
            raise ValueError(f"未知的运营商 PROVIDERS={key!r}；可选: {', '.join(sorted(reg))}")
        provider = cls(core)
        provider.load()
        out.append(provider)
    if not out:
        raise ValueError("至少要在 PROVIDERS 里启用一个运营商（如 PROVIDERS=unicom）")
    return out


__all__ = ["Account", "AccountOutcome", "CarrierProvider", "build_providers", "registry"]
