"""The bond a web request works in, for stock tables that must never mix bonds (MUST_FIX 6).

Dispatches, deliveries, returns, safe-room counts, bond transfers and the daily ledger belong to one
bond each. BondScopeMiddleware sets the bond for each operator request (like the working day), and:

- BondScopedManager (the default manager of those tables) only returns rows of that bond, so every
  existing query is scoped without changing it;
- `request_bond_or_default()` is the column default, so new rows are stamped with that bond.

Outside a request (terminal app, background jobs, migrations) and on /admin/ and /backoffice/ no bond
is set: queries see every bond and new rows get DEFAULT_BOND. Use `bond_scope(code)` to scope a block,
`carry(fn)` to keep the request's bond in a background thread, and `Model.all_bonds` for an explicit
cross-bond query.
"""
from __future__ import annotations

import functools
from contextlib import contextmanager
from contextvars import ContextVar, copy_context
from typing import Callable, Iterator, Optional

from django.db import models

DEFAULT_BOND = "AGM"

_request_bond: ContextVar[str] = ContextVar("close_request_bond", default="")
_request_bond_name: ContextVar[Optional[tuple]] = ContextVar("close_request_bond_name", default=None)


def current_bond() -> str:
    """The request's bond code, or "" when unscoped (all bonds)."""
    return _request_bond.get()


def current_bond_name(lookup: Callable[[str], str]) -> str:
    """Display name of the request's bond, looked up once per request."""
    code = _request_bond.get()
    cached = _request_bond_name.get()
    if cached and cached[0] == code:
        return cached[1]
    name = lookup(code) or code
    _request_bond_name.set((code, name))
    return name


def request_bond_or_default() -> str:
    """Column default for bond-scoped stock rows."""
    return _request_bond.get() or DEFAULT_BOND


def set_request_bond(code: Optional[str]):
    """Returns tokens for reset_request_bond(); also clears the cached bond name."""
    return _request_bond.set((code or "").strip().upper()), _request_bond_name.set(None)


def reset_request_bond(tokens) -> None:
    _request_bond.reset(tokens[0])
    _request_bond_name.reset(tokens[1])


@contextmanager
def bond_scope(code: Optional[str]) -> Iterator[None]:
    token = set_request_bond(code)
    try:
        yield
    finally:
        reset_request_bond(token)


def carry(fn: Callable) -> Callable:
    """Wraps a background-thread target so it keeps the bond of the request that started it."""
    ctx = copy_context()

    @functools.wraps(fn)
    def run(*args, **kwargs):
        def _target():
            # Background work maintains data for everyone: keep the bond, drop the person's account view.
            from core.services import account_scope, itms_web_client
            page_token = itms_web_client.set_page_request(False)   # background: full ITMS retries
            try:
                with account_scope.unscoped():
                    return fn(*args, **kwargs)
            finally:
                itms_web_client.reset_page_request(page_token)
        return ctx.run(_target)
    return run


class BondScopedQuerySet(models.QuerySet):
    pass


class BondScopedManager(models.Manager.from_queryset(BondScopedQuerySet)):
    """Rows of the request's bond only; every bond when no bond is set."""

    def get_queryset(self):
        qs = super().get_queryset()
        code = current_bond()
        if not code:
            return qs
        from governance.services.flags import feature_on
        return qs.filter(facility_code=code) if feature_on("feature.bond_stock_scoping") else qs


UNSCOPED_PATH_PREFIXES = ("/admin/", "/backoffice/", "/static/", "/media/")


def bond_for_request(request) -> str:
    """The bond an operator request works in: support-session / membership scope, else their active bond."""
    path = getattr(request, "path", "") or ""
    if path.startswith(UNSCOPED_PATH_PREFIXES):
        return ""
    user = getattr(request, "user", None)
    if not (user and getattr(user, "is_authenticated", False)):
        return ""
    from core.services import bond_service
    try:
        from core.services import config_service
        code = bond_service.get_user_scoped_bond_code(user) or config_service.get_active_bond().get("code", "")
        return (code or "").strip().upper()
    except Exception:
        return ""
