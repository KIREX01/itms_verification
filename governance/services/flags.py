"""
Central feature flags & kill switches.

Flags live in governance.FeatureFlag (edited only from the backoffice and synced to installs).
A bond-specific row overrides the global row. Unknown keys fall back to the registered default.
"""
from __future__ import annotations

from typing import Any, Dict, Optional

from django.db.utils import OperationalError, ProgrammingError

# key -> (default value, description)
FLAG_REGISTRY: Dict[str, tuple] = {
    "governance.enforce": (True, "Enforce role/capability checks (False = legacy: any signed-in user may act)."),
    "identity.company_domains": (["itms-ug.com"], "Company email domains accepted for TL / QI / Supervisor."),
    "identity.company_email_grace_days": (14, "Days existing users have to attach a company email after upgrade."),
    "onboarding.invite_valid_hours": (72, "Hours an access grant invite (code + link) stays valid."),
    "onboarding.max_code_attempts": (5, "Wrong signup codes allowed before an invite is locked."),
    "sync.policy_offline_grace_hours": (24, "Hours an install may run on cached policy without reaching the central server."),
    "resilience.circuit_breakers": (True, "Stop calling ITMS / email / the central server for a short while after repeated failures."),
    "security.max_devices_per_account": (2, "Maximum approved devices allowed per user account (default 2: 1 laptop + 1 phone/tablet)."),
    "security.max_desktop_devices": (1, "Maximum laptop/desktop browsers allowed per user account (0 = total cap only)."),
    "security.max_mobile_devices": (1, "Maximum phones or tablets allowed per user account (0 = total cap only)."),
    "security.helper_access_hours": (12, "Default temporary access window in hours for Helper accounts and QR-paired phones (0 = no auto-expiry)."),
}

# Human-readable policy parameter definitions shown in Backoffice -> Kill switches & policy
POLICY_METADATA: Dict[str, Dict[str, Any]] = {
    "identity.company_domains": {
        "label": "Allowed company email domains",
        "help": "Comma-separated email domains accepted for Team Leader, Quality Inspector, and Supervisor accounts.",
        "unit": "domains",
        "type": "domains",
        "placeholder": "itms-ug.com",
    },
    "identity.company_email_grace_days": {
        "label": "Company email grace period",
        "help": "Days existing privileged users can keep working after upgrade before verifying a company email.",
        "unit": "days",
        "type": "int",
        "min": 1,
        "max": 365,
    },
    "onboarding.invite_valid_hours": {
        "label": "Invite link & code expiry",
        "help": "Hours an approved access-request invite link and 6-digit signup code remain valid.",
        "unit": "hours",
        "type": "int",
        "min": 1,
        "max": 720,
    },
    "onboarding.max_code_attempts": {
        "label": "Maximum signup code attempts",
        "help": "Wrong 6-digit verification entries allowed before an invite is locked and must be reissued.",
        "unit": "attempts",
        "type": "int",
        "min": 1,
        "max": 20,
    },
    "sync.policy_offline_grace_hours": {
        "label": "Offline policy cache window",
        "help": "Hours an enrolled workstation may run on cached policy while unable to reach Backoffice.",
        "unit": "hours",
        "type": "int",
        "min": 1,
        "max": 720,
    },
    "security.max_devices_per_account": {
        "label": "Max devices per account",
        "help": "Total approved devices allowed per system account (default 2: 1 laptop/desktop + 1 phone/tablet).",
        "unit": "devices",
        "type": "int",
        "min": 1,
        "max": 20,
    },
    "security.max_desktop_devices": {
        "label": "Max laptops / desktops per account",
        "help": "Maximum laptop or desktop browsers allowed per account (0 = no separate desktop cap).",
        "unit": "laptops",
        "type": "int",
        "min": 0,
        "max": 10,
    },
    "security.max_mobile_devices": {
        "label": "Max phones / tablets per account",
        "help": "Maximum phones or tablets allowed per account, including QR-paired devices (0 = no separate mobile cap).",
        "unit": "phones/tablets",
        "type": "int",
        "min": 0,
        "max": 10,
    },
    "security.helper_access_hours": {
        "label": "Helper temporary access window",
        "help": "Default time-limited access window (in hours) for Helper accounts and Helper QR-paired phones (0 = permanent).",
        "unit": "hours",
        "type": "int",
        "min": 0,
        "max": 720,
    },
}


# Features: product behaviour an administrator can turn off (globally or for one bond) without a
# release. key -> metadata. "safe" is the value used if the flag table can't be read.
FEATURES: Dict[str, Dict[str, Any]] = {
    "feature.stock_auto_receive": {
        "label": "Auto-receive kits from ITMS sync",
        "help": "Kits that arrive at a bond in the ITMS kit sync are recorded as received stock.",
        "default": True, "safe": True, "owner": "stock", "added": "2026-12-09", "per_bond": True,
    },
    "feature.bond_stock_scoping": {
        "label": "Stock belongs to a bond",
        "help": "Stock screens show only the bond the person works in. Off = every bond's stock (emergency only).",
        "default": True, "safe": True, "owner": "stock", "added": "2026-12-09", "per_bond": False,
    },
    "feature.account_scoping": {
        "label": "Each person sees only their ITMS account",
        "help": "Team Leaders see their own ITMS account's orders, kits and photos; Helpers their Team Leader's; "
                "Supervisors and QIs their bond. Off = everyone in a bond sees every account (emergency only).",
        "default": True, "safe": True, "owner": "governance", "added": "2026-12-10", "per_bond": False,
    },
    "feature.backoffice_photos": {
        "label": "Backoffice photo browser",
        "help": "The Photos page in Backoffice for checking uploaded photos across accounts.",
        "default": True, "safe": True, "owner": "backoffice", "added": "2026-12-09", "per_bond": False,
    },
    "feature.self_update": {
        "label": "Self-update",
        "help": "Installs may download and apply new releases (and roll back). Off = updates are refused.",
        "default": True, "safe": True, "owner": "platform", "added": "2026-12-10", "per_bond": False,
    },
}

for _key, _meta in FEATURES.items():
    FLAG_REGISTRY.setdefault(_key, (_meta["default"], _meta["help"]))

_feature_cache: Dict[tuple, tuple] = {}
_FEATURE_CACHE_SECONDS = 30.0


def _cache_enabled() -> bool:
    from django.conf import settings
    return not getattr(settings, "IS_TESTING", False)


def feature_on(key: str, bond_code: Optional[str] = None) -> bool:
    """Is this feature on? A bond row overrides the global row. `bond_code` defaults to the
    request's bond. Read at most every 30 s per process; if the table can't be read, the
    feature's safe value is used."""
    import time
    meta = FEATURES.get(key, {"default": False, "safe": False, "per_bond": False})
    if bond_code is None and meta.get("per_bond"):
        try:
            from core.services import bond_scope
            bond_code = bond_scope.current_bond() or ""
        except Exception:
            bond_code = ""
    bond_code = (bond_code or "").upper() if meta.get("per_bond") else ""
    cache_key, now = (key, bond_code), time.time()
    if _cache_enabled():
        hit = _feature_cache.get(cache_key)
        if hit and now - hit[1] < _FEATURE_CACHE_SECONDS:
            _count_use(key)
            return hit[0]
    try:
        value = _lookup(key, bond_code, raise_errors=True)
        value = meta["default"] if value is None else bool(value)
    except Exception:
        value = meta["safe"]
    if _cache_enabled():
        _feature_cache[cache_key] = (value, now)
    _count_use(key)
    return value


_usage: Dict[str, int] = {}
_usage_state = {"flushed_at": 0.0}
_USAGE_FLUSH_SECONDS = 60.0
STALE_AFTER_DAYS = 90


def _count_use(key: str) -> None:
    """Counts one check in memory; writes the counts at most once a minute (cheap on hot paths)."""
    import time
    _usage[key] = _usage.get(key, 0) + 1
    if time.time() - _usage_state["flushed_at"] >= _USAGE_FLUSH_SECONDS and _cache_enabled():
        flush_usage()


def flush_usage() -> int:
    """Writes the in-memory check counts to FeatureUsageDay. Never raises. Returns rows written."""
    import time

    from django.db.models import F
    from django.utils import timezone

    _usage_state["flushed_at"] = time.time()
    pending = dict(_usage)
    if not pending:
        return 0
    for key in pending:
        _usage[key] = _usage.get(key, 0) - pending[key]
        if _usage[key] <= 0:
            _usage.pop(key, None)
    try:
        from governance.models import FeatureUsageDay
        now = timezone.now()
        day = timezone.localdate(now)
        for key, n in pending.items():
            updated = FeatureUsageDay.objects.filter(key=key, day=day).update(
                checks=F("checks") + n, last_checked_at=now)
            if not updated:
                FeatureUsageDay.objects.get_or_create(
                    key=key, day=day, defaults={"checks": n, "last_checked_at": now})
        return len(pending)
    except Exception:  # usage numbers must never break a request; these counts are lost
        return 0


def usage_summary() -> Dict[str, Dict[str, Any]]:
    """Per feature: checks in the last 7 days, when it was last checked, and whether it looks stale."""
    from datetime import date, timedelta

    from django.db.models import Max, Sum
    from django.utils import timezone

    from governance.models import FeatureUsageDay

    today = timezone.localdate()
    week = dict(FeatureUsageDay.objects.filter(day__gt=today - timedelta(days=7))
                .values_list("key").annotate(n=Sum("checks")))
    last = dict(FeatureUsageDay.objects.values_list("key").annotate(at=Max("last_checked_at")))
    out = {}
    for key, meta in FEATURES.items():
        try:
            added = date.fromisoformat(meta.get("added", ""))
        except ValueError:
            added = today
        last_at = last.get(key)
        reference = timezone.localdate(last_at) if last_at else added
        out[key] = {"checks_7d": week.get(key, 0), "last_checked_at": last_at,
                    "stale": (today - reference).days >= STALE_AFTER_DAYS}
    return out


def feature_rows() -> list:
    """For Backoffice: each feature with its global value and per-bond overrides."""
    from governance.models import FeatureFlag
    flush_usage()
    try:
        usage = usage_summary()
    except Exception:
        usage = {}
    out = []
    for key, meta in FEATURES.items():
        rows = list(FeatureFlag.objects.filter(key=key).values("bond_code", "value"))
        glob = next((r["value"] for r in rows if not r["bond_code"]), None)
        out.append({
            "key": key, **meta, **usage.get(key, {}),
            "value": meta["default"] if glob is None else bool(glob),
            "overrides": sorted(({"bond": r["bond_code"], "value": bool(r["value"])}
                                 for r in rows if r["bond_code"]), key=lambda r: r["bond"]),
        })
    return out


def clear_flag(key: str, bond_code: str, actor=None, reason: str = "", request=None) -> bool:
    """Removes one bond's override (the bond follows the global value again)."""
    from governance.models import FeatureFlag
    from governance.services import audit

    bond_code = (bond_code or "").strip().upper()
    row = FeatureFlag.objects.filter(key=key, bond_code=bond_code).first()
    if row is None:
        return False
    before = row.value
    row.delete()
    _feature_cache.clear()
    audit.record(actor, "flag.clear", target_type="flag", target_id=key, target_label=key,
                 bond_code=bond_code, before={"value": before}, after={"value": None}, reason=reason, request=request)
    return True


def _lookup(key: str, bond_code: str, raise_errors: bool = False) -> Optional[Any]:
    from governance.models import FeatureFlag

    try:
        if bond_code:
            row = FeatureFlag.objects.filter(key=key, bond_code=bond_code.upper()).values_list("value", flat=True).first()
            if row is not None:
                return row
        return FeatureFlag.objects.filter(key=key, bond_code="").values_list("value", flat=True).first()
    except (OperationalError, ProgrammingError):
        # Table not migrated yet (first boot / during migrate): use defaults.
        if raise_errors:
            raise
        return None


def get_flag(key: str, bond_code: str = "", default: Any = None) -> Any:
    value = _lookup(key, bond_code or "")
    if value is not None:
        return value
    if default is not None:
        return default
    return FLAG_REGISTRY.get(key, (None, ""))[0]


def is_enabled(key: str, bond_code: str = "", default: bool = False) -> bool:
    return bool(get_flag(key, bond_code, default))


def set_flag(key: str, value: Any, actor=None, bond_code: str = "", reason: str = "", request=None):
    from governance.models import FeatureFlag
    from governance.services import audit

    bond_code = (bond_code or "").strip().upper()
    row, _ = FeatureFlag.objects.get_or_create(
        key=key, bond_code=bond_code,
        defaults={"value": value, "description": FLAG_REGISTRY.get(key, (None, ""))[1]},
    )
    before = row.value
    _feature_cache.clear()
    row.value = value
    row.updated_by = actor if getattr(actor, "pk", None) else None
    row.save()
    audit.record(
        actor, "flag.set", target_type="flag", target_id=key, target_label=key,
        bond_code=bond_code, before={"value": before}, after={"value": value}, reason=reason, request=request,
    )
    return row
