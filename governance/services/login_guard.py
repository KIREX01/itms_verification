"""
Sign-in guard: records every sign-in attempt and stops password guessing.

  * 5 failed attempts for one username within 15 minutes -> that username is locked for 15 minutes.
  * 20 failed attempts from one IP within 15 minutes -> that IP is locked for 15 minutes.
Applies to every sign-in path (web, TUI, Django admin) through governance.auth_backend.
"""
from __future__ import annotations

from datetime import timedelta
from typing import Optional, Tuple

from django.utils import timezone

USER_FAIL_LIMIT = 5
IP_FAIL_LIMIT = 20
WINDOW = timedelta(minutes=15)


def _client(request) -> Tuple[str, str, str]:
    if request is None:
        return "", "", ""
    try:
        from core.services.security_envelope import extract_client_ip
        ip = extract_client_ip(request)
    except Exception:
        ip = request.META.get("REMOTE_ADDR", "") if hasattr(request, "META") else ""
    device = ""
    try:
        from core.services.device_access_service import DEVICE_TRUST_COOKIE_NAME, verify_device_trust_token
        verified = verify_device_trust_token(request.COOKIES.get(DEVICE_TRUST_COOKIE_NAME, ""))
        device = (verified or {}).get("device_id", "")
    except Exception:
        pass
    ua = (request.META.get("HTTP_USER_AGENT", "") if hasattr(request, "META") else "")[:300]
    return ip, device, ua


def lock_status(username: str, request=None) -> Tuple[bool, int]:
    """(locked, minutes_left) for this username / client IP. The lock runs for WINDOW after the
    latest failed attempt, so continued guessing keeps it locked."""
    from governance.models import LoginAttempt

    now = timezone.now()
    username = (username or "").strip().lower()
    ip, _, _ = _client(request)
    failures = (LoginAttempt.objects.filter(success=False, created_at__gte=now - WINDOW)
                .exclude(reason="CLEARED_BY_ADMIN"))
    scope = None
    if username and failures.filter(username=username).count() >= USER_FAIL_LIMIT:
        scope = failures.filter(username=username)
    elif ip and failures.filter(ip_address=ip).count() >= IP_FAIL_LIMIT:
        scope = failures.filter(ip_address=ip)
    if scope is None:
        return False, 0
    latest = scope.order_by("-created_at").values_list("created_at", flat=True).first()
    minutes = max(1, int(((latest + WINDOW) - now).total_seconds() // 60) + 1)
    return True, minutes


def record(username: str, success: bool, request=None, user=None, reason: str = "", channel: Optional[str] = None):
    from governance.models import LoginAttempt

    ip, device, ua = _client(request)
    try:
        attempt = LoginAttempt.objects.create(
            username=(username or "").strip().lower()[:150],
            user=user if getattr(user, "pk", None) else None,
            success=success,
            reason=reason[:64],
            ip_address=ip[:64],
            device_id=device[:96],
            user_agent=ua,
            channel=channel or ("web" if request is not None else "tui"),
        )
    except Exception:
        return None
    if not success:
        try:
            locked, _minutes = lock_status(username, request)
            if locked:
                from django.core.cache import cache
                if cache.add(f"close:lockevent:{(username or '').lower()}:{ip}", 1, int(WINDOW.total_seconds())):
                    from governance.services.fleet import security_event
                    security_event("LOGIN_LOCKED", request=request, user=user, username=username, ip=ip,
                                   device_id=device, reason="too many failed sign-ins")
        except Exception:
            pass
    return attempt


def clear_failures(username: str) -> int:
    """Administrator unlock: recent failures stop counting (they stay in the history)."""
    from governance.models import LoginAttempt

    return (LoginAttempt.objects.filter(username=(username or "").strip().lower(), success=False,
                                        created_at__gte=timezone.now() - WINDOW)
            .exclude(reason="CLEARED_BY_ADMIN").update(reason="CLEARED_BY_ADMIN"))


SESSION_ACTIVITY_INTERVAL_SECONDS = 30 * 60
_POLL_SKIP_PREFIXES = (
    "/static/", "/media/", "/favicon.ico", "/sw.js", "/manifest", "/site.webmanifest",
    "/mobile/site.webmanifest", "/api/mobile/ping/", "/api/me/device-info/",
    "/api/server/", "/backoffice/api/", "/api/notifications/", "/api/queue/heartbeat",
)


def record_session_activity(request, min_interval_seconds: int = SESSION_ACTIVITY_INTERVAL_SECONDS) -> Optional[object]:
    """
    Record periodic/resumed sign-in telemetry when an authenticated user returns via
    session cookie / remembered login without going through /login/ POST.
    Throttled per session unless IP or device changes, and skipped on background polls.
    """
    import time as _time

    if request is None:
        return None
    path = getattr(request, "path", "") or "/"
    if any(path.startswith(p) for p in _POLL_SKIP_PREFIXES):
        return None
    # Skip automatic recording during headless test client calls unless session already opted in or real HTTP UA
    real_user = getattr(request, "real_user", None) or getattr(request, "user", None)
    if not (real_user and getattr(real_user, "is_authenticated", False)):
        return None
    session = getattr(request, "session", None)
    if session is None:
        return None

    ip, device_id, _ua = _client(request)
    now_ts = _time.time()
    last_ts = float(session.get("_last_signin_logged_at") or 0.0)
    last_ip = session.get("_last_signin_ip") or ""
    last_dev = session.get("_last_signin_device") or ""

    changed_network = bool(last_ts and ((ip and last_ip and ip != last_ip) or (device_id and last_dev and device_id != last_dev)))
    stale = (now_ts - last_ts) >= max(60, int(min_interval_seconds))
    never_logged = (last_ts == 0.0)

    if not (never_logged or stale or changed_network):
        return None

    # Only log implicit session resumes on interactive page/navigation loads (or network change),
    # not background JSON polling APIs, unless this resumed session has never been recorded yet.
    is_page = not path.startswith("/api/")
    if not is_page and not never_logged and not changed_network:
        return None

    reason = "SESSION_RESUMED"
    if changed_network:
        reason = "SESSION_NEW_NETWORK"
    channel = "mobile" if path.startswith("/mobile") else "web"

    attempt = record(real_user.username, True, request=request, user=real_user, reason=reason, channel=channel)
    session["_last_signin_logged_at"] = now_ts
    session["_last_signin_ip"] = ip
    session["_last_signin_device"] = device_id
    return attempt
