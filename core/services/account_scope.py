"""Each person sees only the records of their own ITMS account.

Who sees what (decided 2026-12-10):
- Team Leader: records of their own connected ITMS account.
- Helper: records of the Team Leader the administrator assigned them to (per bond).
- Supervisor / Quality Inspector: every account's records in the bonds where they hold that role
  (rows' facility_code), never other bonds. A Supervisor at one bond who is a Team Leader at another
  sees the first bond whole and only their own account at the second.
- Administrator (superuser), Backoffice, admin site, background jobs: everything.
Everyone also sees records they captured themselves (operator = them).

An order or kit is visible to every ITMS account that ITMS showed it to (OrderAccess / KitAccess),
plus the account that first synced it (InstallationOrder.account_email), so ownership never flips.

Mechanics mirror bond_scope: a request-scoped ContextVar set by AccountScopeMiddleware, and default
managers that filter by it. Outside a request (sync daemons, vision pipeline, management commands)
nothing is filtered. System code that must see every record inside a request (sync, unique-key
upserts, matching invariants) runs under `unscoped()` or the `system_task` decorator.
"""
from __future__ import annotations

import functools
from contextlib import contextmanager
from contextvars import ContextVar
from typing import Callable, FrozenSet, Iterable, Optional, Tuple

from django.db import models
from django.db.models import Exists, OuterRef, Q

# None = no filtering. Otherwise (accounts, user_id, open_bonds): accounts is a frozenset of lower-case
# ITMS emails; open_bonds the bonds whose rows they see whatever the account (Supervisor / QI).
Scope = Tuple[FrozenSet[str], Optional[int], FrozenSet[str]]
_scope: ContextVar[Optional[Scope]] = ContextVar("close_account_scope", default=None)

UNSCOPED_PATH_PREFIXES = ("/admin/", "/backoffice/", "/static/", "/media/")
BOND_WIDE_ROLES = ("SUPERVISOR", "QUALITY_INSPECTOR")


def current() -> Optional[Scope]:
    return _scope.get()


def set_scope(scope):
    return _scope.set(scope)


def reset_scope(token) -> None:
    _scope.reset(token)


@contextmanager
def unscoped():
    token = _scope.set(None)
    try:
        yield
    finally:
        _scope.reset(token)


@contextmanager
def scope_of(user):
    """Run code as `user` would see the data (tests, previews)."""
    token = _scope.set(scope_for_user(user))
    try:
        yield
    finally:
        _scope.reset(token)


def system_task(fn: Callable) -> Callable:
    """Decorator: this function maintains data for everyone (sync, upserts), so it sees every record."""
    @functools.wraps(fn)
    def run(*args, **kwargs):
        with unscoped():
            return fn(*args, **kwargs)
    return run


def norm(email: str) -> str:
    return (email or "").strip().lower()


def itms_account_of(user) -> str:
    """The ITMS account (email) a CLOSE account has connected, or ""."""
    if user is None or not getattr(user, "pk", None):
        return ""
    from core.models import OperatorITMSSession
    email = OperatorITMSSession.objects.filter(user_id=user.pk).values_list("itms_email", flat=True).first()
    return norm(email or "")


def capture_account_for(user, bond_code: str = "") -> str:
    """Whose ITMS account a person's captures belong to: their own, or (Helper) their Team Leader's."""
    own = itms_account_of(user)
    if own:
        return own
    try:
        from governance.models import BondMembership
        qs = BondMembership.objects.filter(user_id=user.pk, role="HELPER", status="ACTIVE",
                                           team_leader__isnull=False).select_related("team_leader")
        if bond_code:
            qs = qs.filter(bond_code__iexact=bond_code)
        for m in qs:
            tl_account = itms_account_of(m.team_leader)
            if tl_account:
                return tl_account
    except Exception:
        pass
    return ""


def scope_for_user(user):
    """(accounts, user_id, open_bonds) this person may see, or None for everything."""
    if user is None or not getattr(user, "is_authenticated", False):
        return None
    if getattr(user, "is_superuser", False):
        return None
    try:
        from governance.services import authz
        from governance.services.flags import feature_on
        if not authz.enforcement_enabled() or not feature_on("feature.account_scoping"):
            return None
        memberships = authz.effective_memberships(user)
    except Exception:
        return None
    open_bonds = frozenset((m.bond_code or "").upper() for m in memberships
                           if m.role in BOND_WIDE_ROLES and m.bond_code)
    accounts = set()
    own = itms_account_of(user)
    if own:
        accounts.add(own)
    for m in memberships:
        if m.role == "HELPER" and getattr(m, "team_leader_id", None):
            from django.contrib.auth.models import User
            tl = User.objects.filter(pk=m.team_leader_id).first()
            tl_account = itms_account_of(tl)
            if tl_account:
                accounts.add(tl_account)
    return frozenset(accounts), user.pk, open_bonds


def scope_for_request(request):
    path = getattr(request, "path", "") or ""
    if path.startswith(UNSCOPED_PATH_PREFIXES):
        return None
    return scope_for_user(getattr(request, "user", None))


# ---------------------------------------------------------------------------- recording access
def grant_orders(order_numbers: Iterable[str], account_email: str) -> int:
    """Records that `account_email` sees these orders in ITMS. Returns rows created."""
    account = norm(account_email)
    numbers = {str(n).strip() for n in order_numbers if n}
    if not account or not numbers:
        return 0
    from django.utils import timezone
    from core.models import InstallationOrder, OrderAccess
    with unscoped():
        ids = list(InstallationOrder.all_accounts.filter(order_number__in=numbers).values_list("id", flat=True))
        if not ids:
            return 0
        now = timezone.now()
        known = set(OrderAccess.objects.filter(order_id__in=ids, account_email=account).values_list("order_id", flat=True))
        OrderAccess.objects.filter(order_id__in=known, account_email=account).update(last_seen_at=now)
        rows = [OrderAccess(order_id=i, account_email=account, first_seen_at=now, last_seen_at=now)
                for i in ids if i not in known]
        OrderAccess.objects.bulk_create(rows, ignore_conflicts=True, batch_size=500)
        return len(rows)


def grant_kits(kit_codes: Iterable[str], account_email: str) -> int:
    account = norm(account_email)
    codes = {str(c).strip() for c in kit_codes if c}
    if not account or not codes:
        return 0
    from django.utils import timezone
    from core.models import InstallationKit, KitAccess
    with unscoped():
        ids = list(InstallationKit.all_accounts.filter(kit_code__in=codes).values_list("id", flat=True))
        if not ids:
            return 0
        now = timezone.now()
        known = set(KitAccess.objects.filter(kit_id__in=ids, account_email=account).values_list("kit_id", flat=True))
        KitAccess.objects.filter(kit_id__in=known, account_email=account).update(last_seen_at=now)
        rows = [KitAccess(kit_id=i, account_email=account, first_seen_at=now, last_seen_at=now)
                for i in ids if i not in known]
        KitAccess.objects.bulk_create(rows, ignore_conflicts=True, batch_size=500)
        return len(rows)


def grant_kits_from_orders(kit_codes: Iterable[str]) -> int:
    """Kits created locally (provisioning) inherit the accounts of the orders for the same plate."""
    from core.models import InstallationKit, InstallationOrder, OrderAccess
    made = 0
    with unscoped():
        for kit in InstallationKit.all_accounts.filter(kit_code__in=list(kit_codes)).exclude(registration_number=""):
            orders = InstallationOrder.all_accounts.filter(registration_number__iexact=kit.registration_number)
            accounts = set(OrderAccess.objects.filter(order__in=orders).values_list("account_email", flat=True))
            accounts |= {norm(a) for a in orders.values_list("account_email", flat=True) if a}
            for account in accounts:
                made += grant_kits([kit.kit_code], account)
    return made


# ---------------------------------------------------------------------------- managers
class AccountScopedManager(models.Manager):
    """Default manager: rows visible to the request's accounts; everything outside a request."""

    def visible_q(self, accounts: FrozenSet[str], user_id: Optional[int]):  # pragma: no cover - abstract
        raise NotImplementedError

    def get_queryset(self):
        qs = super().get_queryset()
        scope = _scope.get()
        if scope is None:
            return qs
        accounts, user_id, open_bonds = scope
        q = self.visible_q(accounts, user_id)
        if open_bonds:   # Supervisor / QI: every account's rows in their bonds
            q = q | Q(facility_code__in=list(open_bonds))
        return qs.filter(q)


class OrderScopedManager(AccountScopedManager):
    def visible_q(self, accounts, user_id):
        from core.models import OrderAccess
        if not accounts:
            return Q(pk__in=[])
        return (Q(account_email__in=accounts)
                | Q(Exists(OrderAccess.objects.filter(order_id=OuterRef("pk"), account_email__in=accounts))))


class KitScopedManager(AccountScopedManager):
    def visible_q(self, accounts, user_id):
        from core.models import KitAccess
        if not accounts:
            return Q(pk__in=[])
        return Q(Exists(KitAccess.objects.filter(kit_id=OuterRef("pk"), account_email__in=accounts)))


class PairScopedManager(AccountScopedManager):
    def visible_q(self, accounts, user_id):
        q = Q(operator_id=user_id) if user_id else Q(pk__in=[])
        return q | Q(account_email__in=accounts) if accounts else q


class BatchScopedManager(AccountScopedManager):
    def visible_q(self, accounts, user_id):
        q = Q(operator_id=user_id) if user_id else Q(pk__in=[])
        return q | Q(account_email__in=accounts) if accounts else q


def image_visible(image, user) -> bool:
    """Photos are scoped through their batch (their file hash must stay globally unique for dedupe)."""
    scope = scope_for_user(user)
    if scope is None:
        return True
    accounts, user_id, open_bonds = scope
    batch = getattr(image, "batch", None)
    if batch is None:
        return False
    return (batch.operator_id == user_id or norm(batch.account_email) in accounts
            or (batch.facility_code or "").upper() in open_bonds)


def report_account_for(user, facility_code: str = "") -> Optional[str]:
    """Whose account a person's report totals cover at a bond: None = the whole bond (Supervisor / QI
    there); otherwise their own ITMS account or, for a Helper, their Team Leader's."""
    if user is None:
        return None
    try:
        from governance.services import authz
        roles = {m.role for m in authz.effective_memberships(user)
                 if not facility_code or (m.bond_code or "").upper() == facility_code.upper()}
    except Exception:
        roles = set()
    if roles & set(BOND_WIDE_ROLES):
        return None
    return capture_account_for(user, facility_code) or None


def submission_user_for(operator):
    """Whose ITMS session submits a pair: the operator's own if they are signed in to ITMS, else (Helper)
    the assigned Team Leader whose account the capture belongs to. Never an unrelated account."""
    if operator is None:
        return None
    from core.models import OperatorITMSSession
    if OperatorITMSSession.objects.filter(user_id=operator.pk, is_authenticated=True).exclude(itms_email="").exists():
        return operator
    account = capture_account_for(operator)
    if not account:
        return operator
    sess = (OperatorITMSSession.objects.filter(itms_email__iexact=account, is_authenticated=True)
            .select_related("user").order_by("-saved_at").first())
    return sess.user if sess and sess.user_id else operator


def account_sees_order(account_email: str, order) -> bool:
    """True if ITMS showed this order to the account (its first owner or a recorded access)."""
    account = norm(account_email)
    if not account or order is None:
        return False
    if norm(getattr(order, "account_email", "")) == account:
        return True
    from core.models import OrderAccess
    return OrderAccess.objects.filter(order_id=order.pk, account_email=account).exists()


def expired_itms_signins(limit: int = 50) -> list:
    """People whose connected ITMS account is no longer signed in (expired cookies or ITMS sent them to
    its login page). Their orders, kits and outbox stop syncing until they sign in again."""
    from django.db.models import Q
    from django.utils import timezone
    from core.models import OperatorITMSSession
    rows = (OperatorITMSSession.objects.exclude(itms_email="")
            .filter(user__is_active=True)
            .filter(Q(is_authenticated=False) | Q(expires_at__lte=timezone.now()))
            .exclude(last_status_message__iexact="Logged out")   # signed out on purpose
            .select_related("user").order_by("-saved_at")[:limit])
    return [{"user": r.user, "email": r.itms_email, "since": r.saved_at,
             "message": r.last_status_message or "ITMS sign-in expired."} for r in rows]
