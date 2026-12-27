"""解析 UNICOM_ACCOUNTS：短信登录账号（推荐）与静态 ecs_token（手工兜底）。

每行一个账号：
  1) 18500000000                              ← 短信登录账号（登录态由本工具管理并自动续期）
  2) 主号#18500000000                          ← 带备注的短信登录账号
  3) 18500000000#eyJ...  或  备注#18500000000#eyJ...   ← 静态 ecs_token（不续期，失效需手工换）
  4) eyJ... / ecs_token=eyJ...;...             ← 裸 token（无手机号，不参与需手机号的扩展任务）
  5) 18500000000:登录密码                      ← 旧版密码模式，已不再支持（仅支持短信登录）
"""

from __future__ import annotations

import re

from ..base import Account

PHONE_RE = re.compile(r"^1[3-9]\d{9}$")
TOKEN_RE = re.compile(r"^ey[A-Za-z0-9_\-=]{20,}$")


def _split_name(raw: str) -> tuple[str, str]:
    """把「备注#凭证」拆成 (备注, 凭证)。"""
    if "#" not in raw:
        return "", raw
    seg = [s.strip() for s in raw.split("#") if s.strip()]
    for i, s in enumerate(seg):
        if PHONE_RE.match(s) or TOKEN_RE.match(s) or s.startswith("ecs_token=") or re.match(r"^1[3-9]\d{9}#", s):
            if i > 0:
                return "#".join(seg[:i]).strip(), "#".join(seg[i:]).strip()
            break
    return "", raw


def _parse_cookie_jar(text: str) -> dict[str, str]:
    jar: dict[str, str] = {}
    for kv in text.split(";"):
        if "=" in kv:
            k, v = kv.split("=", 1)
            jar[k.strip()] = v.strip()
    return jar


def parse_accounts(raw: str) -> list[Account]:
    """把多行账号文本解析为 Account 列表；解析不出的行抛 ValueError（不回显原文）。

    兼容 .env 单行写法：账号之间可用字面量 \\n 分隔（如 185...\\n186...）。
    """
    raw = (raw or "").replace("\\n", "\n")
    out: list[Account] = []
    for lineno, line in enumerate(raw.splitlines(), start=1):
        s = line.strip()
        if not s:
            continue

        if re.match(r"^[^#]+#1[3-9]\d{9}\s*:", s):
            raise ValueError(
                f"第 {lineno} 行填了「备注#手机号:密码」：本工具已改为短信登录，只写「备注#手机号」即可"
            )
        if re.match(r"^1[3-9]\d{9}\s*:\s*.+$", s):
            raise ValueError(
                f"第 {lineno} 行填了「手机号:密码」：本工具已改为短信登录，只写手机号即可（手机号 或 备注#手机号）"
            )

        name, cred = _split_name(s)

        mobile_hint = ""
        mh = re.match(r"^(1[3-9]\d{9})#((?:ecs_token=|eyJ).+)$", cred)
        if mh:
            mobile_hint, cred = mh.group(1), mh.group(2).strip()

        if PHONE_RE.match(cred):
            out.append(
                Account(
                    index=len(out) + 1,
                    name=name or f"账号{len(out) + 1}",
                    mobile=cred,
                    managed=True,
                )
            )
            continue

        token = ""
        mobile = mobile_hint
        if "ecs_token=" in cred:
            jar = _parse_cookie_jar(cred)
            token = jar.get("ecs_token", "")
            if not mobile:
                for key in ("custId", "u_account", "c_mobile"):
                    if PHONE_RE.match(jar.get(key, "")):
                        mobile = jar[key]
                        break
        elif TOKEN_RE.match(cred):
            token = cred

        if not token:
            raise ValueError(
                f"第 {lineno} 行无法识别：应为「手机号」（短信登录，如 18500000000 或 主号#18500000000），"
                "或静态「ecs_token=...;custId=手机号」"
            )
        out.append(
            Account(
                index=len(out) + 1,
                name=name or f"账号{len(out) + 1}",
                mobile=mobile,
                token=token,
                managed=False,
            )
        )
    if not out:
        raise ValueError("UNICOM_ACCOUNTS 为空：至少要配置一个账号（直接写手机号即可，如 UNICOM_ACCOUNTS=18500000000）")
    return out


def engine_line(account: Account, token: str) -> str:
    """把账号 + 当轮有效 ecs_token 归一化成主脚本 unicom_signin.js 能解析的一行。

    主脚本认：裸 token / `ecs_token=...; custId=手机号`。带 custId 时扩展任务才能按手机号关联。
    """
    token = (token or "").strip()
    if not token:
        return ""
    if account.mobile:
        return f"ecs_token={token}; custId={account.mobile}"
    return token
