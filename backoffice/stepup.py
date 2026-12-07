"""Backoffice step-up confirmation.

Sensitive backoffice actions need a recent confirmation of who is at the keyboard. A correct password, or passing
2-step sign-in, opens a 15-minute window during which those actions do not ask again. Each confirmed action restarts
the window, so the administrator is only asked again after 15 idle minutes. Irreversible actions (burning an account)
always ask for the password, whatever the window says.
"""
from __future__ import annotations

import time

from django.contrib import messages
from django.http import HttpRequest

SESSION_KEY = "backoffice_step_up_until"
WINDOW_SECONDS = 15 * 60


def mark(request: HttpRequest) -> None:
    """Open (or restart) the window for this session."""
    request.session[SESSION_KEY] = time.time() + WINDOW_SECONDS


def is_fresh(request: HttpRequest) -> bool:
    until = request.session.get(SESSION_KEY)
    try:
        return bool(until) and time.time() < float(until)
    except (TypeError, ValueError):
        return False


def minutes_left(request: HttpRequest) -> int:
    if not is_fresh(request):
        return 0
    return max(1, int((float(request.session[SESSION_KEY]) - time.time()) // 60) + 1)


def check(request: HttpRequest, always_password: bool = False) -> bool:
    """True when the action may go ahead. Restarts the window on success; adds an error message otherwise."""
    if not always_password and is_fresh(request):
        mark(request)
        return True
    pw = request.POST.get("confirm_password", "")
    if pw and request.user.check_password(pw):
        mark(request)
        return True
    if always_password:
        messages.error(request, "This cannot be undone, so it always needs your password.")
    elif request.session.get(SESSION_KEY):
        messages.error(request, "It has been more than 15 minutes. Confirm with your password again.")
    else:
        messages.error(request, "Confirm with your password to perform this action.")
    return False
