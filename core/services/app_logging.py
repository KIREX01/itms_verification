"""Centralized application logging helpers with request/job/operator/bond correlation.

Formats sequential, TUI-style stage events into ``logs/itms.log`` (readable both on disk
and via Backoffice Technical -> Application log) while automatically redacting sensitive keys.
"""
from __future__ import annotations

import contextvars
import logging
import logging.handlers
from pathlib import Path
from typing import Any, Optional, Tuple

_SENSITIVE_KEY_FRAGMENTS = ("password", "secret", "token", "cookie", "authorization", "api_key", "key")

_req_id_var: contextvars.ContextVar[str] = contextvars.ContextVar("itms_log_req_id", default="-")
_actor_var: contextvars.ContextVar[str] = contextvars.ContextVar("itms_log_actor", default="-")
_bond_var: contextvars.ContextVar[str] = contextvars.ContextVar("itms_log_bond", default="")


def set_log_context(
    req_id: Optional[str] = None,
    actor: Optional[str] = None,
    bond: Optional[str] = None,
) -> Tuple[Optional[contextvars.Token], Optional[contextvars.Token], Optional[contextvars.Token]]:
    """Bind correlation metadata to the current context; returns tokens for ``reset_log_context``."""
    t_req = _req_id_var.set(str(req_id or "-")[:24]) if req_id is not None else None
    t_act = _actor_var.set(str(actor or "-")[:64]) if actor is not None else None
    t_bnd = _bond_var.set(str(bond or "").strip().upper()[:16]) if bond is not None else None
    return (t_req, t_act, t_bnd)


def reset_log_context(tokens: Tuple[Optional[contextvars.Token], Optional[contextvars.Token], Optional[contextvars.Token]]) -> None:
    """Restore previous logging context values."""
    t_req, t_act, t_bnd = tokens
    if t_req is not None:
        _req_id_var.reset(t_req)
    if t_act is not None:
        _actor_var.reset(t_act)
    if t_bnd is not None:
        _bond_var.reset(t_bnd)


def get_log_context() -> Tuple[str, str, str]:
    """Return ``(req_id, actor, bond)`` for the active context."""
    req_id = _req_id_var.get() or "-"
    actor = _actor_var.get() or "-"
    bond = _bond_var.get()
    if not bond:
        try:
            from core.services import bond_scope
            bond = bond_scope.current_bond() or "-"
        except Exception:
            bond = "-"
    return req_id, actor, bond


class AppContextFilter(logging.Filter):
    """Enrich every LogRecord with ``req_id``, ``actor``, and ``bond`` attributes."""

    def filter(self, record: logging.LogRecord) -> bool:
        req_id, actor, bond = get_log_context()
        if not hasattr(record, "req_id"):
            record.req_id = req_id
        if not hasattr(record, "actor"):
            record.actor = actor
        if not hasattr(record, "bond"):
            record.bond = bond
        return True


class SafeRotatingFileHandler(logging.handlers.RotatingFileHandler):
    """RotatingFileHandler that ensures parent directory exists and tolerates Windows file locks on rollover."""

    def __init__(self, filename: str | Path, *args: Any, **kwargs: Any) -> None:
        path = Path(filename)
        path.parent.mkdir(parents=True, exist_ok=True)
        kwargs.setdefault("encoding", "utf-8")
        kwargs.setdefault("delay", True)
        super().__init__(str(path), *args, **kwargs)

    def doRollover(self) -> None:
        try:
            super().doRollover()
        except (PermissionError, OSError):
            # Another local process on Windows may hold the file open; keep appending cleanly.
            pass


def _sanitize_value(key: str, value: Any) -> str:
    lower_k = key.lower()
    if any(frag in lower_k for frag in _SENSITIVE_KEY_FRAGMENTS):
        return "[REDACTED]"
    text = str(value).replace("\r", " ").replace("\n", " ").strip()
    if len(text) > 180:
        text = text[:177] + "..."
    return text


def event(
    component: str,
    message: str,
    *,
    level: int | str = logging.INFO,
    exc_info: bool = False,
    **fields: Any,
) -> None:
    """Emit a sequential, structured event line into the ``itms.<component>`` logger."""
    comp = (component or "SYSTEM").strip().upper()
    lvl = getattr(logging, level.upper(), logging.INFO) if isinstance(level, str) else int(level)
    logger = logging.getLogger(f"itms.{comp.lower()}")
    suffix = ""
    if fields:
        parts = [f"{k}={_sanitize_value(k, v)}" for k, v in fields.items() if v is not None and v != ""]
        if parts:
            suffix = " | " + " ".join(parts)
    logger.log(lvl, "[%s] %s%s", comp, message, suffix, exc_info=exc_info)
