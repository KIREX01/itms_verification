"""Plain-language helpers for Backoffice pages: device names, sign-in results and permissions in words."""
import re

from django import template

register = template.Library()

_SIGNIN = {
    "PASSWORD_OK": "Signed in",
    "BAD_CREDENTIALS": "Wrong username or password",
    "LOCKED": "Blocked: too many failed tries",
    "CLEARED_BY_ADMIN": "Unlocked by an administrator",
    "ADMIN_NOT_FROM_THIS_PC": "Administrator sign-in refused on this computer",
}

_CAPS = {
    "capture.upload": "take and upload photos",
    "stock.scan": "scan plates",
    "dashboard.view": "see Today",
    "queue.view": "see Review",
    "orders.view": "see ITMS orders",
    "stock.view": "see plate stock",
    "reports.view": "see reports",
    "reports.export": "export reports",
    "history.view": "see history",
    "queue.edit": "fix pairs",
    "queue.approve": "approve pairs",
    "itms.submit": "submit to ITMS",
    "pair.delete": "delete pairs",
    "pipeline.run": "run plate reading",
    "flag.raise": "raise flags",
    "flag.resolve": "answer flags",
    "itms.connect": "connect and sync ITMS",
    "stock.edit": "change stock",
    "team.invite": "invite people",
    "settings.operator": "change their own settings",
    "platform.admin": "administer everything",
}


@register.filter
def signin_reason(code):
    code = (code or "").strip()
    if not code:
        return ""
    return _SIGNIN.get(code, code.replace("_", " ").capitalize())


@register.filter
def capability_words(caps):
    words = [_CAPS.get(c, c) for c in (caps or [])]
    if not words:
        return "nothing yet"
    return ", ".join(words[:-1]) + (" and " if len(words) > 1 else "") + words[-1]


@register.filter
def device_label(user_agent):
    """'Windows · Chrome', 'Android phone · Chrome', 'iPhone · Safari' from a browser user-agent string."""
    ua = user_agent or ""
    if not ua:
        return "Unknown device"
    if "iPhone" in ua:
        os_name = "iPhone"
    elif "iPad" in ua:
        os_name = "iPad"
    elif "Android" in ua:
        os_name = "Android tablet" if "Mobile" not in ua else "Android phone"
    elif "Windows" in ua:
        os_name = "Windows"
    elif "Mac OS X" in ua or "Macintosh" in ua:
        os_name = "Mac"
    elif "Linux" in ua:
        os_name = "Linux"
    else:
        os_name = ""
    if re.search(r"Edg/", ua):
        browser = "Edge"
    elif re.search(r"OPR/|Opera", ua):
        browser = "Opera"
    elif re.search(r"Firefox/", ua):
        browser = "Firefox"
    elif re.search(r"Chrome/|CriOS/", ua):
        browser = "Chrome"
    elif re.search(r"Safari/", ua):
        browser = "Safari"
    elif re.search(r"python|curl|httpx|okhttp", ua, re.I):
        browser = "Script"
    else:
        browser = ""
    label = " · ".join(p for p in (os_name, browser) if p)
    return label or "Unknown device"


@register.filter
def plain(text):
    """Strip terminal colour markup such as '[bold green]SQLite[/bold green]' from text shared with the TUI."""
    return re.sub(r"\[/?[a-z ]+\]", "", str(text or "")).strip()


_STATUS = {
    "PENDING_REVIEW": "Waiting for review",
    "CONFLICT": "Plate does not match",
    "APPROVED": "Approved",
    "SUBMITTED": "On ITMS",
    "FAILED": "Failed",
    "INCOMPLETE": "Missing a photo",
    "OFFLINE_OUTBOX": "Waiting to send",
}


@register.filter
def status_words(code):
    """A pair status code in plain words: 'PENDING_REVIEW' -> 'Waiting for review'."""
    code = (code or "").strip()
    return _STATUS.get(code.upper(), code.replace("_", " ").capitalize())
