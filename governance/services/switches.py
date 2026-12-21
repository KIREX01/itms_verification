"""
Kill switches & safety modes, controlled from the backoffice.

The central FeatureFlag row is the source of truth (it is what policy sync pushes to installs);
`apply_locally` writes the value into this machine's runtime config so it takes effect now.
"""
from __future__ import annotations

from typing import Any, Dict, List, Optional

from governance.services import flags

# key -> metadata. Optional "flag_key" overrides the default "switch.<key>" FeatureFlag row;
# "flag_only": True indicates the switch lives strictly in FeatureFlag (not config.json).
SWITCHES: Dict[str, Dict[str, Any]] = {
    "itms.enabled": {
        "label": "ITMS master switch",
        "help": "On = orders, kits, and uploads talk to stock.itms.ug normally. Off = all outbound ITMS traffic pauses and work is held locally.",
        "default": True, "danger_when": False,
    },
    "maintenance.enabled": {
        "label": "Maintenance mode",
        "help": "On = everyone except platform administrators sees the HTTP 503 maintenance page while Backoffice stays open.",
        "default": False, "danger_when": True,
    },
    "submission.dry_run_mode": {
        "label": "Dry run (simulate submissions)",
        "help": "On = locks simulation globally so submissions never modify stock.itms.ug. Off = live mode allowed.",
        "default": True, "danger_when": None,
    },
    "sync.auto_sync_enabled": {
        "label": "Automatic ITMS sync",
        "help": "On = background order, archive, and kit sync daemons run on schedule. Off = manual sync only.",
        "default": True, "danger_when": None,
    },
    "outbox.enabled": {
        "label": "Offline outbox",
        "help": "On = network-dropped submissions queue into OFFLINE_OUTBOX and auto-send later. Off = failed sends stay in Failed.",
        "default": True, "danger_when": None,
    },
    "signup.device_enabled": {
        "label": "Self-service device sign-up",
        "help": "On = new users can create an account after an emailed device code. Off = existing accounts and admin invites only.",
        "default": True, "danger_when": None,
    },
    "access.requests_enabled": {
        "label": "Public access requests",
        "help": "On = people can submit new access requests from sign-in. Off = request forms and links are closed.",
        "default": True, "danger_when": None,
    },
    "resilience.circuit_breakers": {
        "label": "Circuit breakers",
        "help": "On = temporarily pauses repeated calls to ITMS, email, or the central server after consecutive outages. Off = every call retries directly.",
        "default": True, "danger_when": False,
        "flag_key": "resilience.circuit_breakers", "flag_only": True,
    },
    "governance.enforce": {
        "label": "Role & permission enforcement",
        "help": "On = enforces bond memberships, role capabilities, and company email rules. Off = legacy open access for any signed-in user (emergency only).",
        "default": True, "danger_when": False,
        "flag_key": "governance.enforce", "flag_only": True,
    },
}

SIGNUP_CLOSED_MESSAGE = ("New accounts can't be created here right now. "
                         "Ask your Team Leader or the administrator for an invite.")
REQUESTS_CLOSED_MESSAGE = "Access requests are closed right now. Ask your Team Leader or the administrator."


def _flag_key(key: str) -> str:
    return str(SWITCHES[key].get("flag_key") or f"switch.{key}")


def is_on(key: str) -> bool:
    """Switch value for gating code paths; an unreadable switch keeps its default."""
    try:
        return current_value(key)
    except Exception:
        return bool(SWITCHES[key]["default"])


def current_value(key: str) -> bool:
    """Effective value: central flag if set, else this machine's config (or switch default)."""
    from core.services import config_service

    meta = SWITCHES[key]
    central = flags.get_flag(_flag_key(key), default=None)
    if central is not None and not isinstance(central, dict):
        return bool(central)
    if meta.get("flag_only"):
        return bool(meta["default"])
    if key == "maintenance.enabled":
        return bool(config_service.is_maintenance_enabled())
    return bool(config_service.get_setting(key, default=meta["default"]))


def apply_locally(key: str, value: bool, actor_label: str = "", reason: str = "", extra: Optional[dict] = None) -> None:
    from core.services import config_service

    extra = extra or {}
    meta = SWITCHES.get(key, {})
    if key == "itms.enabled":
        config_service.set_itms_enabled(bool(value), paused_by=actor_label, reason=reason)
    elif key == "maintenance.enabled":
        config_service.set_maintenance_mode(
            enabled=bool(value),
            title=extra.get("title", ""),
            message=extra.get("message", ""),
            estimated_duration=extra.get("estimated_duration", ""),
        )
    elif key == "resilience.circuit_breakers":
        try:
            from core.services import circuit_breaker
            circuit_breaker._enabled_cache["value"] = bool(value)
            circuit_breaker._enabled_cache["at"] = 0.0
        except Exception:
            pass
    elif meta.get("flag_only"):
        return
    else:
        config_service.set_setting(key, bool(value))
        if key == "submission.dry_run_mode":
            try:
                from django.conf import settings
                settings.ITMS_WEB_DRY_RUN = bool(value)
            except Exception:
                pass


def set_switch(key: str, value: bool, actor, reason: str = "", request=None, extra: Optional[dict] = None) -> None:
    if key not in SWITCHES:
        raise ValueError(f"Unknown switch {key}")
    flags.set_flag(_flag_key(key), bool(value), actor=actor, reason=reason, request=request)
    apply_locally(key, bool(value), actor_label=getattr(actor, "username", "admin"), reason=reason, extra=extra)


def all_switches() -> List[Dict[str, Any]]:
    out = []
    for key, meta in SWITCHES.items():
        value = current_value(key)
        out.append({
            "key": key,
            "flag_key": _flag_key(key),
            "label": meta["label"],
            "help": meta["help"],
            "value": value,
            "status_label": "ON" if value else "OFF",
            "danger": meta["danger_when"] is not None and value == meta["danger_when"],
        })
    return out
