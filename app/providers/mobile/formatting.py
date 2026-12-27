"""中国移动推送文案（网页渠道「签到有礼」+ 可选 App 身份签到）。"""

from __future__ import annotations

from ..base import Account, AccountOutcome

CARRIER = "中国移动"
STATUS_TEXT = {
    "ok": "✅ 签到成功",
    "already": "💤 今日已签",
    "need_login": "🔐 需短信登录",
    "fail": "❌ 执行异常",
}
OK_STATUS = ("ok", "already")
LOGIN_HINT = "🔐 登录态已失效：请打开管理页面（默认 8788 端口）点「获取验证码」重新短信登录"
MAX_CONTENT_CHARS = 6000


def _who(account: Account) -> str:
    who = f"账号{account.index}"
    if account.name and account.name != who:
        who += f" · {account.name}"
    return who


def account_summary(res: dict) -> str:
    status = str(res.get("status") or "")
    parts = [STATUS_TEXT.get(status, "• 已完成")]
    marked, total = res.get("markedTimes"), res.get("totalMarkTimes")
    if marked not in (None, "") and total not in (None, "", 0):
        parts.append(f"本周期 {marked}/{total} 次")
    msg = str(res.get("msg") or "").strip()
    if msg and status not in OK_STATUS:
        parts.append(f"原因：{msg}")
    return " · ".join(parts)


def prize_lines(res: dict) -> list[str]:
    out: list[str] = []
    for item in res.get("prizes") or []:
        if isinstance(item, dict) and item.get("name"):
            out.append(f"🎁 {item['name']}" + (f"（{item['status']}）" if item.get("status") else ""))
    return out


def app_lines(res: dict) -> list[str]:
    """App 身份（mark31 主签到）结果摘要；没有 App 身份时不输出。"""
    app = res.get("app")
    if not isinstance(app, dict) or not app:
        return []
    status = str(app.get("status") or "")
    if status == "ok":
        text = "📱 App 版签到成功"
        if app.get("prize"):
            text += f"，奖品 {app['prize']}"
        elif app.get("prize_note"):
            text += f"（{app['prize_note']}）"
    elif status == "already":
        text = "📱 App 版今日已签"
    elif status == "need_login":
        text = "📱 App 身份已失效：请到管理页面点「App 登录」重新验证"
    else:
        text = "📱 App 版签到异常" + (f"：{app.get('msg')}" if app.get("msg") else "")
    if status in ("ok", "already") and app.get("month_count") not in (None, ""):
        text += f" · 本月 {app['month_count']} 天"
    return [text]


def _lines(outcome: AccountOutcome) -> list[str]:
    res = outcome.res or {}
    lines = [
        f"🛰 {CARRIER} · 每日签到",
        f"👤 {_who(outcome.account)}  {outcome.account.masked_mobile}",
        account_summary(res),
    ]
    items = prize_lines(res)
    if items:
        lines.extend(items[:10])
    lines.extend(app_lines(res))
    for ln in outcome.logs or []:
        s = str(ln).strip()
        if s:
            lines.append(s)
    if str(res.get("status") or "") == "need_login":
        lines.append(LOGIN_HINT)
    return lines


def build_account_content(outcome: AccountOutcome, stamp: str) -> str:
    lines = _lines(outcome)
    lines[0] = f"🛰 {CARRIER} · 每日签到  {stamp}"
    content = "\n".join(lines)
    if len(content) > MAX_CONTENT_CHARS:
        content = content[:MAX_CONTENT_CHARS] + "\n…（内容过长，已截断）"
    return content


def account_title(account: Account, version: str) -> str:
    return f"{CARRIER} v{version} 账号{account.index} - pushplus(推送加)"


def build_summary_content(outcomes: list[AccountOutcome], stamp: str, version: str) -> tuple[str, str]:
    normal = sum(1 for o in outcomes if str((o.res or {}).get("status")) in OK_STATUS)
    total = len(outcomes)
    header = [f"🛰 {CARRIER} · 每日签到汇总  {stamp}", f"✅ 正常 {normal}/{total}"]
    blocks: list[str] = []
    for o in outcomes:
        block = [f"━━━ {_who(o.account)}  {o.account.masked_mobile} ━━━", account_summary(o.res or {})]
        block.extend(prize_lines(o.res or {})[:10])
        block.extend(app_lines(o.res or {}))
        if str((o.res or {}).get("status")) == "need_login":
            block.append(LOGIN_HINT)
        for ln in o.logs or []:
            s = str(ln).strip()
            if s:
                block.append(s)
        blocks.append("\n".join(block))
    content = "\n".join(header)
    if blocks:
        content += "\n\n" + "\n\n".join(blocks)
    if len(content) > MAX_CONTENT_CHARS:
        content = content[:MAX_CONTENT_CHARS] + "\n…（内容过长，已截断）"
    return f"{CARRIER} v{version} 每日任务 {normal}/{total} - pushplus(推送加)", content
