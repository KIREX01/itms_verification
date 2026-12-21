"""
Tier 2 Audited, Time-Boxed Support Session ("View / Assist as Operator").

Lets a Platform Administrator troubleshoot or repair an operator's workspace on
the central server without ever sharing passwords, exposing encrypted ITMS
cookies, or losing audit attribution.

Guardrails:
  * Requires an active Platform Administrator; cannot target another superuser.
  * Mandatory support reason (ticket / call note) and 15-minute hard expiry.
  * Two modes:
      - "read_only" (Inspect): blocks every unsafe HTTP method outside /backoffice/.
      - "assist" (Read & Fix): permits operator workflow fixes while blocking
        credential/profile/security endpoints and recording every mutation in
        AdminAuditLog + SubmissionAuditLog under dual attribution.
"""
from __future__ import annotations

import math
import time
from typing import Any, Callable, Dict, Optional

from django.contrib.auth.models import User
from django.http import HttpRequest, HttpResponse, JsonResponse
from django.utils import timezone

from governance.services import audit, authz

SUPPORT_SESSION_KEY = "_close_support_session"
SUPPORT_TTL_SECONDS = 15 * 60  # 15 minutes
VALID_MODES = ("read_only", "assist")

# Routes where request.user MUST stay the real Platform Administrator.
ADMIN_IDENTITY_PREFIXES = (
    "/backoffice/",
    "/admin/",
    "/login/",
    "/logout/",
    "/api/support/",
)

# Operator endpoints that remain off-limits even in "assist" mode (never alter user credentials).
SUPPORT_FORBIDDEN_PREFIXES = (
    "/api/itms/connect/",
    "/api/itms/disconnect/",
    "/api/security/action/",
)

# Benign telemetry POSTs permitted during read_only inspection.
READ_ONLY_SAFE_POST_PATHS = (
    "/api/me/device-info/",
    "/api/mobile/ping/",
)


def start_support_session(
    request: HttpRequest,
    *,
    actor: User,
    target: User,
    mode: str = "read_only",
    reason: str = "",
    bond_code: str = "",
    ttl_seconds: int = SUPPORT_TTL_SECONDS,
) -> Dict[str, Any]:
    """Start an audited, time-boxed support session inside `actor`'s Django session."""
    if not authz.is_platform_admin(actor):
        raise ValueError("Only an active Platform Administrator may start a support session.")
    if target.pk == actor.pk or getattr(target, "is_superuser", False):
        raise ValueError("Cannot start a support session targeting a Platform Administrator.")
    if not authz.account_ok(target):
        raise ValueError(f"Cannot start a support session for inactive/suspended account '{target.username}'.")

    clean_mode = (mode or "read_only").strip().lower()
    if clean_mode not in VALID_MODES:
        raise ValueError(f"Invalid support mode '{mode}'. Choose 'read_only' or 'assist'.")

    clean_reason = (reason or "").strip()
    if len(clean_reason) < 5:
        raise ValueError("Enter a brief support reason (at least 5 characters) for the audit log.")

    from core.services import bond_service
    allowed = bond_service.get_user_allowed_bond_codes(target)
    req_bond = (bond_code or "").strip().upper()
    if allowed:
        if req_bond and req_bond in allowed:
            effective_bond = req_bond
        else:
            effective_bond = bond_service.get_user_scoped_bond_code(target) or sorted(allowed)[0]
    else:
        effective_bond = req_bond or bond_service.get_user_scoped_bond_code(target)

    now_ts = time.time()
    safe_ttl = max(60, min(3600, int(ttl_seconds)))
    payload: Dict[str, Any] = {
        "actor_id": actor.pk,
        "actor_username": actor.username,
        "target_id": target.pk,
        "target_username": target.username,
        "target_full_name": target.get_full_name().strip() or target.username,
        "bond_code": effective_bond,
        "mode": clean_mode,
        "reason": clean_reason[:300],
        "started_at": timezone.now().isoformat(),
        "expires_ts": now_ts + safe_ttl,
    }
    request.session[SUPPORT_SESSION_KEY] = payload
    request.session.modified = True

    audit.record(
        actor,
        "support.session_start",
        target_type="user",
        target_id=str(target.pk),
        target_label=target.username,
        reason=clean_reason,
        after={"mode": clean_mode, "bond_code": effective_bond, "ttl_seconds": safe_ttl},
        request=request,
    )
    try:
        from governance.services.fleet import security_event
        security_event("SUPPORT_STARTED", request=request, user=actor, username=target.username,
                       bond_code=effective_bond, reason=f"{clean_mode}: {clean_reason}"[:200])
    except Exception:
        pass
    return _format_status(payload, now_ts=now_ts)


def stop_support_session(request: HttpRequest, ended_reason: str = "manual_exit") -> Optional[Dict[str, Any]]:
    """Terminate the active support session, if any, and record an audit log entry."""
    raw = request.session.pop(SUPPORT_SESSION_KEY, None)
    if not raw:
        return None
    request.session.modified = True
    actor_user = getattr(request, "real_user", None) or getattr(request, "user", None)
    if actor_user and getattr(actor_user, "is_authenticated", False):
        actor_id = raw.get("actor_id")
        if actor_id and actor_user.pk != actor_id:
            actor_user = User.objects.filter(pk=actor_id).first() or actor_user
        audit.record(
            actor_user,
            "support.session_stop",
            target_type="user",
            target_id=str(raw.get("target_id", "")),
            target_label=str(raw.get("target_username", "")),
            reason=str(raw.get("reason", "")),
            after={"ended_reason": ended_reason, "mode": raw.get("mode", "")},
            request=request,
        )
        try:
            from governance.services.fleet import security_event
            security_event("SUPPORT_ENDED", request=request, user=actor_user,
                           username=str(raw.get("target_username", "")),
                           bond_code=str(raw.get("bond_code", "")),
                           reason=f"{ended_reason}"[:200])
        except Exception:
            pass
    return raw


def _format_status(raw: Dict[str, Any], now_ts: Optional[float] = None) -> Dict[str, Any]:
    now_val = now_ts if now_ts is not None else time.time()
    rem = max(0, int(round(float(raw.get("expires_ts", 0)) - now_val)))
    return {
        "active": rem > 0,
        "actor_id": raw.get("actor_id"),
        "actor_username": raw.get("actor_username", ""),
        "target_id": raw.get("target_id"),
        "target_username": raw.get("target_username", ""),
        "target_full_name": raw.get("target_full_name") or raw.get("target_username", ""),
        "bond_code": raw.get("bond_code", ""),
        "mode": raw.get("mode", "read_only"),
        "is_read_only": raw.get("mode", "read_only") == "read_only",
        "reason": raw.get("reason", ""),
        "started_at": raw.get("started_at", ""),
        "seconds_left": rem,
        "minutes_left": max(1, math.ceil(rem / 60)) if rem > 0 else 0,
    }


def get_active_support_session(request: HttpRequest) -> Optional[Dict[str, Any]]:
    """Return formatted active support session dict, auto-clearing expired or invalid state."""
    cached = getattr(request, "support_session", None)
    if cached is not None:
        return cached or None
    if not hasattr(request, "session"):
        return None
    raw = request.session.get(SUPPORT_SESSION_KEY)
    if not raw or not isinstance(raw, dict):
        return None
    now_ts = time.time()
    if float(raw.get("expires_ts", 0)) <= now_ts:
        stop_support_session(request, ended_reason="expired")
        return None
    return _format_status(raw, now_ts=now_ts)


def support_context_processor(request: HttpRequest) -> Dict[str, Any]:
    """Expose `support_session` to operator and backoffice Django templates."""
    return {"support_session": get_active_support_session(request)}


class SupportSessionMiddleware:
    """
    Applies active Support Session scoping on operator views while enforcing
    read-only locks, credential boundaries, and dual audit logging.
    """

    def __init__(self, get_response: Callable[[HttpRequest], HttpResponse]):
        self.get_response = get_response

    def __call__(self, request: HttpRequest) -> HttpResponse:
        real_user = getattr(request, "user", None)
        request.real_user = real_user  # type: ignore[attr-defined]
        request.support_session = None  # type: ignore[attr-defined]

        if not (real_user and getattr(real_user, "is_authenticated", False)):
            return self.get_response(request)

        raw = request.session.get(SUPPORT_SESSION_KEY) if hasattr(request, "session") else None
        if not raw or not isinstance(raw, dict):
            return self.get_response(request)

        # Verify the real signed-in user is still the Platform Admin who started the session.
        if raw.get("actor_id") != real_user.pk or not authz.is_platform_admin(real_user):
            request.session.pop(SUPPORT_SESSION_KEY, None)
            request.session.modified = True
            return self.get_response(request)

        now_ts = time.time()
        if float(raw.get("expires_ts", 0)) <= now_ts:
            stop_support_session(request, ended_reason="expired")
            return self.get_response(request)

        target = User.objects.filter(pk=raw.get("target_id"), is_active=True).first()
        if not target or getattr(target, "is_superuser", False) or not authz.account_ok(target):
            stop_support_session(request, ended_reason="target_unavailable")
            return self.get_response(request)

        info = _format_status(raw, now_ts=now_ts)
        request.support_session = info  # type: ignore[attr-defined]

        path = request.path or "/"
        # Keep real Platform Admin identity on backoffice, auth, and support-control routes.
        if any(path.startswith(p) for p in ADMIN_IDENTITY_PREFIXES):
            return self.get_response(request)

        is_unsafe = request.method not in ("GET", "HEAD", "OPTIONS")

        # Never allow altering credentials, ITMS sign-in, or profile identity during support mode.
        if any(path.startswith(p) for p in SUPPORT_FORBIDDEN_PREFIXES) or (
            is_unsafe and path.startswith("/api/me/profile/")
        ):
            return JsonResponse(
                {
                    "success": False,
                    "code": "SUPPORT_RESTRICTED_ENDPOINT",
                    "error": "Account credentials and ITMS login cannot be changed during a support session.",
                },
                status=403,
            )

        # Enforce strict Read-Only lock in Inspect mode.
        if info["is_read_only"] and is_unsafe and path not in READ_ONLY_SAFE_POST_PATHS:
            return JsonResponse(
                {
                    "success": False,
                    "code": "SUPPORT_READ_ONLY",
                    "error": f"Support session for {target.username} is Read-Only (Inspect). "
                             "Switch to Assist mode in Backoffice to apply fixes.",
                },
                status=403,
            )

        # Attach in-memory support attribution onto target user instance for downstream views/services.
        target._support_actor = real_user  # type: ignore[attr-defined]
        target._support_reason = info["reason"]  # type: ignore[attr-defined]
        target._support_mode = info["mode"]  # type: ignore[attr-defined]
        target._support_bond_code = info["bond_code"]  # type: ignore[attr-defined]
        request.user = target

        response = self.get_response(request)

        if is_unsafe and not info["is_read_only"] and path not in READ_ONLY_SAFE_POST_PATHS:
            try:
                audit.record(
                    real_user,
                    "support.assist_action",
                    target_type="user",
                    target_id=str(target.pk),
                    target_label=target.username,
                    reason=info["reason"],
                    after={
                        "method": request.method,
                        "path": path,
                        "bond_code": info["bond_code"],
                        "status_code": getattr(response, "status_code", 200),
                    },
                    request=request,
                )
            except Exception:
                pass

        return response
