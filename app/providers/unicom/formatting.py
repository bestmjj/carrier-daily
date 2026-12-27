"""中国联通推送文案：把主脚本结果 + 扩展任务日志拼成「一账号一条」的 pushplus 消息。"""

from __future__ import annotations

from ..base import Account, AccountOutcome

CARRIER = "中国联通"

# 主脚本 results[].status → 中文
STATUS_TEXT = {
    "ok": "✅ 签到成功",
    "already": "💤 今日已签",
    "dead": "🔑 登录失效",
    "need_login": "🔐 需短信登录",
    "fail": "❌ 执行异常",
}
OK_STATUS = ("ok", "already")

MAX_CONTENT_CHARS = 6000
MAX_LOGS = 80
NOISE_FRAGMENTS = ("已注入 ecs_token", "跳过 onLine 登录链", "登录成功，正在查询归属地", "归属地")
LOGIN_HINT = "🔐 登录态已失效：请打开管理页面（默认 8788 端口）点「获取验证码」重新短信登录"


def _num(value, default=0.0) -> float:
    try:
        return float(value)
    except (TypeError, ValueError):
        return default


def account_summary(res: dict) -> str:
    """一行概要：状态 · 连签 · 任务数 · 本次收益 · 红包余额 · 积分。"""
    status = str(res.get("status") or "")
    parts = [STATUS_TEXT.get(status, "• 已完成")]
    streak = res.get("streak")
    if streak not in (None, ""):
        parts.append(f"连签 {streak} 天")
    tasks_done = int(_num(res.get("tasksDone"), 0))
    if tasks_done:
        parts.append(f"任务 {tasks_done} 个")
    gain = _num(res.get("signGain")) + _num(res.get("taskGain")) + _num(res.get("monthGain"))
    if gain > 0:
        parts.append(f"本次 +{gain:.2f} 元")
    coupon = res.get("coupon")
    if coupon not in (None, ""):
        parts.append(f"红包 {_num(coupon):.2f} 元")
    points = res.get("points")
    if points not in (None, ""):
        parts.append(f"积分 {points}")
    msg = str(res.get("msg") or "").strip()
    if status in ("dead", "fail", "need_login") and msg:
        parts.append(f"原因：{msg}")
    return " · ".join(parts)


def clean_lines(lines) -> list[str]:
    out: list[str] = []
    for raw in lines or []:
        s = str(raw).rstrip()
        if not s.strip():
            continue
        if any(frag in s for frag in NOISE_FRAGMENTS):
            continue
        out.append(s)
    return out


def _truncate(content: str) -> str:
    if len(content) <= MAX_CONTENT_CHARS:
        return content
    return content[:MAX_CONTENT_CHARS] + "\n…（内容过长，已截断）"


def _who(account: Account) -> str:
    who = f"账号{account.index}"
    if account.name and account.name != who:
        who += f" · {account.name}"
    masked = account.masked_mobile
    return f"{who}  {masked}" if masked else who


def account_title(account: Account, version: str) -> str:
    return f"{CARRIER} v{version} 账号{account.index} - pushplus(推送加)"


def _notes(outcome: AccountOutcome) -> list[str]:
    notes: list[str] = []
    status = str((outcome.res or {}).get("status") or "")
    if status in ("dead", "need_login"):
        notes.append(LOGIN_HINT)
    extra = outcome.extra
    if extra and not extra.get("login") and extra.get("error"):
        notes.append(f"⚠️ {extra['error']}")
    if outcome.extra_error:
        notes.append(f"⚠️ 扩展任务运行失败：{outcome.extra_error}")
    return notes


def _body_lines(outcome: AccountOutcome) -> list[str]:
    body = clean_lines(outcome.logs)
    if outcome.extra:
        body.extend(clean_lines(outcome.extra.get("logs") or []))
    return body


def build_account_content(outcome: AccountOutcome, stamp: str) -> str:
    """单个账号的推送正文。"""
    lines: list[str] = [
        f"🛰 {CARRIER} · 每日任务  {stamp}",
        f"👤 {_who(outcome.account)}",
        account_summary(outcome.res or {}),
    ]
    body = _body_lines(outcome)
    if body:
        lines.append("")
        lines.extend(body[:MAX_LOGS])
        if len(body) > MAX_LOGS:
            lines.append(f"… 其余 {len(body) - MAX_LOGS} 行已省略")
    notes = _notes(outcome)
    if notes:
        lines.append("")
        lines.extend(notes)
    return _truncate("\n".join(lines))


def summary_title(version: str, normal: int, total: int) -> str:
    return f"{CARRIER} v{version} 每日任务 {normal}/{total} - pushplus(推送加)"


def build_summary_content(outcomes: list[AccountOutcome], stamp: str, version: str) -> tuple[str, str]:
    """所有账号合并成一条推送。"""
    total = len(outcomes)
    normal = sum(1 for o in outcomes if str((o.res or {}).get("status")) in OK_STATUS)
    total_gain = sum(
        _num((o.res or {}).get("signGain")) + _num((o.res or {}).get("taskGain")) + _num((o.res or {}).get("monthGain"))
        for o in outcomes
    )
    header = [f"🛰 {CARRIER} · 每日任务汇总  {stamp}", f"✅ 正常 {normal}/{total} · 本次共 +{total_gain:.2f} 元"]
    blocks: list[str] = []
    for o in outcomes:
        lines = [f"━━━ {_who(o.account)} ━━━", account_summary(o.res or {})]
        body = _body_lines(o)
        if body:
            lines.append("")
            lines.extend(body[:MAX_LOGS])
            if len(body) > MAX_LOGS:
                lines.append(f"… 其余 {len(body) - MAX_LOGS} 行已省略")
        lines.extend(_notes(o))
        blocks.append("\n".join(lines))
    content = "\n".join(header)
    if blocks:
        content += "\n\n" + "\n\n".join(blocks)
    return summary_title(version, normal, total), _truncate(content)
