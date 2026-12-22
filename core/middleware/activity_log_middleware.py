"""Middleware attaching correlation context to requests and logging HTTP activity/failures to itms.log."""
from __future__ import annotations

import logging
import time
import uuid

from core.services import app_logging, bond_scope

logger = logging.getLogger("itms.http")

_QUIET_PREFIXES = ("/static/", "/media/", "/favicon")
_QUIET_PATHS = ("/api/mobile/ping/", "/api/pipeline/status/")
_SLOW_THRESHOLD_MS = 2000


class ActivityLogMiddleware:
    """Records request IDs, operator/bond context, mutating API actions, errors, and tracebacks."""

    def __init__(self, get_response):
        self.get_response = get_response

    def __call__(self, request):
        path = getattr(request, "path", "") or "/"
        if path.startswith(_QUIET_PREFIXES):
            return self.get_response(request)

        req_id = (request.headers.get("X-Request-ID") or "").strip()[:24] or uuid.uuid4().hex[:8]
        user = getattr(request, "user", None)
        if user and getattr(user, "is_authenticated", False):
            actor = (getattr(user, "email", "") or getattr(user, "username", "") or "op").strip()
        else:
            actor = "anon"
        bond = bond_scope.current_bond() or "-"

        tokens = app_logging.set_log_context(req_id=req_id, actor=actor, bond=bond)
        start = time.monotonic()
        try:
            response = self.get_response(request)
            elapsed_ms = int((time.monotonic() - start) * 1000)
            status = int(getattr(response, "status_code", 200))

            if hasattr(response, "__setitem__"):
                response["X-Request-ID"] = req_id

            if status >= 500:
                app_logging.event("HTTP", f"{request.method} {path} -> {status}", level=logging.ERROR, ms=elapsed_ms)
            elif status >= 400 and path not in _QUIET_PATHS:
                app_logging.event("HTTP", f"{request.method} {path} -> {status}", level=logging.WARNING, ms=elapsed_ms)
            elif request.method in ("POST", "PUT", "PATCH", "DELETE") or elapsed_ms >= _SLOW_THRESHOLD_MS:
                app_logging.event("HTTP", f"{request.method} {path} -> {status}", level=logging.INFO, ms=elapsed_ms)

            return response
        finally:
            app_logging.reset_log_context(tokens)

    def process_exception(self, request, exception):
        path = getattr(request, "path", "") or "/"
        app_logging.event(
            "HTTP",
            f"Unhandled {type(exception).__name__} on {request.method} {path}: {exception}",
            level=logging.ERROR,
            exc_info=True,
        )
        return None
