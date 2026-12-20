"""
Bonded Warehouse & Operational Facility Scoping Service.

Enforces Guardrail A (Strict Scope to Bond AGM / Assigned Warehouse):
- Prevents cross-bond external orders from skewing physical safe room counts.
- Dynamically discovers bonded facilities from ITMS orders and kits.
- Manages active operating bond selection across Web Dashboard and TUI.
"""
import logging
import re
from typing import Any, Dict, List, Optional, Set, Tuple

from core.services import config_service

logger = logging.getLogger(__name__)


def derive_facility_code_from_name(warehouse_name: str) -> str:
    """
    Derives a canonical facility code from an ITMS warehouse name.
    Always checks specific company/facility identifiers BEFORE generic
    '- INSTALLATION' or '- STORAGE' suffixes so non-AGM facilities
    (e.g. 'EAGLE GENERAL TRADERS (HAOJUE) - INSTALLATION') are never
    misclassified as 'AGM'.
    """
    clean = str(warehouse_name or "").strip()
    if not clean or clean.lower() in ("all", "select warehouse", "any", "prompt", "--"):
        return ""
    upper = clean.upper()
    is_storage = "STORAGE" in upper

    if "EAGLE" in upper or "HAOJUE" in upper:
        return "EAGLE_STORAGE" if is_storage else "EAGLE"
    if "AGM" in upper or "SPIRO" in upper or "ASSOCIATED MOTORCYCLES" in upper:
        return "AGM_STORAGE" if is_storage else "AGM"
    if "NAGURU" in upper:
        return "NAGURU_STORAGE" if is_storage else "NAGURU"
    if "CFAO" in upper:
        return "CFAO_STORAGE" if is_storage else "CFAO"
    if "MOTOR CENTER" in upper:
        return "MOTOR_CENTER_STORAGE" if is_storage else "MOTOR_CENTER"
    if "MOWT" in upper:
        return "MOWT_STORAGE" if is_storage else "MOWT"
    if "YUVRAJ" in upper:
        return "YUVRAJ_STORAGE" if is_storage else "YUVRAJ"
    if "KAWEMPE" in upper:
        return "KAWEMPE_STORAGE" if is_storage else "KAWEMPE"
    if "MARKH" in upper:
        return "MARKH_STORAGE" if is_storage else "MARKH"
    if "MAYBACH" in upper:
        return "MAYBACH_STORAGE" if is_storage else "MAYBACH"
    if "BOND" in upper:
        bm = re.search(r"BOND\s*([0-9A-Z]+)", upper)
        base = f"BOND{bm.group(1)}" if bm else "BOND"
        return f"{base}_STORAGE" if is_storage else base
    if is_storage:
        return "AGM_STORAGE"
    if "INSTALLATION" in upper:
        return "AGM"
    return ""


def build_warehouse_code_lookup() -> Dict[str, Dict[str, str]]:
    """
    Preloads a lightweight in-memory lookup table mapping warehouse UUIDs,
    warehouse names, and connected ITMS account emails to canonical facility codes.
    Eliminates N+1 queries during bulk order and kit synchronization.
    """
    by_uuid: Dict[str, str] = {}
    by_name: Dict[str, str] = {}
    by_email: Dict[str, str] = {}

    try:
        from core.models import OperatorITMSSession, Warehouse

        for wh_uuid, wh_name, wh_code in Warehouse.objects.values_list("warehouse_uuid", "name", "code"):
            code_clean = str(wh_code or "").strip().upper()
            if not code_clean:
                continue
            if wh_uuid and str(wh_uuid).strip():
                by_uuid[str(wh_uuid).strip().lower()] = code_clean
            if wh_name and str(wh_name).strip():
                by_name[str(wh_name).strip().upper()] = code_clean

        for email, bond_code in (
            OperatorITMSSession.objects.exclude(itms_email="")
            .exclude(active_bond_code="")
            .order_by("saved_at")
            .values_list("itms_email", "active_bond_code")
        ):
            email_clean = str(email or "").strip().lower()
            bond_clean = str(bond_code or "").strip().upper()
            if email_clean and bond_clean:
                by_email[email_clean] = bond_clean
    except Exception as exc:
        logger.debug("Warehouse code lookup preload note: %s", exc)

    return {
        "by_uuid": by_uuid,
        "by_name": by_name,
        "by_email": by_email,
    }


def resolve_facility_code(
    warehouse_name: str = "",
    warehouse_id: str = "",
    account_email: str = "",
    fallback_code: str = "",
    lookup: Optional[Dict[str, Dict[str, str]]] = None,
) -> str:
    """
    Deterministically resolves a record's facility_code from:
      1. Warehouse UUID in the Warehouse table
      2. Exact warehouse name in the Warehouse table
      3. Brand/facility tokens in warehouse_name
      4. Connected OperatorITMSSession.active_bond_code for account_email
      5. Explicit fallback_code or active bond config
    """
    wh_uuid = str(warehouse_id or "").strip().lower()
    wh_name = str(warehouse_name or "").strip()
    acc_email = str(account_email or "").strip().lower()

    if lookup is not None:
        if wh_uuid and wh_uuid in lookup.get("by_uuid", {}):
            return lookup["by_uuid"][wh_uuid]
        if wh_name and wh_name.upper() in lookup.get("by_name", {}):
            return lookup["by_name"][wh_name.upper()]
    else:
        try:
            from core.models import Warehouse

            if wh_uuid:
                code = (
                    Warehouse.objects.filter(warehouse_uuid__iexact=wh_uuid)
                    .exclude(code="")
                    .values_list("code", flat=True)
                    .first()
                )
                if code:
                    return str(code).strip().upper()
            if wh_name:
                code = (
                    Warehouse.objects.filter(name__iexact=wh_name)
                    .exclude(code="")
                    .values_list("code", flat=True)
                    .first()
                )
                if code:
                    return str(code).strip().upper()
        except Exception:
            pass

    derived = derive_facility_code_from_name(wh_name)
    if derived:
        return derived

    if acc_email:
        if lookup is not None:
            if acc_email in lookup.get("by_email", {}):
                return lookup["by_email"][acc_email]
        else:
            try:
                from core.models import OperatorITMSSession

                code = (
                    OperatorITMSSession.objects.filter(itms_email__iexact=acc_email)
                    .exclude(active_bond_code="")
                    .order_by("-saved_at")
                    .values_list("active_bond_code", flat=True)
                    .first()
                )
                if code:
                    return str(code).strip().upper()
            except Exception:
                pass

    if fallback_code and str(fallback_code).strip():
        return str(fallback_code).strip().upper()

    try:
        active_code = get_active_bond_code()
        if active_code and str(active_code).strip():
            return str(active_code).strip().upper()
    except Exception:
        pass
    return "AGM"


def resolve_request_facility_scope(request: Any) -> Tuple[str, str, bool]:
    """
    Resolves (facility_code, itms_email, has_explicit_scope) for an HTTP request.
    Ensures authenticated operators with an OperatorProfile, OperatorITMSSession,
    or valid security envelope remain strictly scoped to their operating bond
    even if their upstream ITMS session cookie is expired or unlinked.
    """
    envelope = getattr(request, "envelope", None)
    if envelope and getattr(envelope, "is_valid", False) and getattr(envelope, "facility_code", ""):
        return (
            str(envelope.facility_code).strip().upper(),
            str(getattr(envelope, "itms_email", "") or "").strip().lower(),
            True,
        )

    user = getattr(request, "user", None)
    if user and getattr(user, "is_authenticated", False):
        fac = ""
        email = ""
        has_explicit = False
        try:
            from core.models import OperatorITMSSession, OperatorProfile

            sess = OperatorITMSSession.objects.filter(user=user).first()
            if sess:
                if sess.itms_email and str(sess.itms_email).strip():
                    email = str(sess.itms_email).strip().lower()
                if sess.active_bond_code and str(sess.active_bond_code).strip():
                    fac = str(sess.active_bond_code).strip().upper()
                    has_explicit = True

            prof = OperatorProfile.objects.filter(user=user).first()
            if prof and prof.active_facility and str(prof.active_facility).strip():
                if not fac:
                    fac = str(prof.active_facility).strip().upper()
                has_explicit = True
        except Exception:
            pass

        if not fac and envelope and getattr(envelope, "facility_code", ""):
            fac = str(envelope.facility_code).strip().upper()
        if not email and envelope and getattr(envelope, "itms_email", ""):
            email = str(envelope.itms_email).strip().lower()
            if email:
                has_explicit = True

        return (fac or get_active_bond_code().strip().upper() or "AGM", email, has_explicit)

    fallback = (
        str(getattr(envelope, "facility_code", "") or "").strip().upper()
        or get_active_bond_code().strip().upper()
        or "AGM"
    )
    return (fallback, "", False)


def get_active_bond() -> Dict[str, str]:
    """Returns currently selected operating bond facility code and name."""
    return config_service.get_active_bond()


def get_active_bond_code() -> str:
    """Returns active operating bond code (e.g. 'AGM')."""
    return config_service.get_active_bond().get("code", "AGM")


def get_active_bond_name() -> str:
    """Returns active operating bond name."""
    return config_service.get_active_bond().get("name", "AGM Bonded Warehouse")


def set_active_bond(code: str, name: Optional[str] = None) -> bool:
    """Sets active operating bond facility code and name."""
    return config_service.set_active_bond(code, name)


def get_all_discovered_warehouses() -> List[Dict[str, Any]]:
    """
    Returns unified list of bonded warehouse facilities by combining:
    1. Warehouse model entities in the database (synced from https://stock.itms.ug/warehouses).
    2. Pre-configured standard bonds from config.json.
    3. Dynamic warehouses discovered in local InstallationOrder and InstallationKit tables.
    """
    result_map: Dict[str, Dict[str, Any]] = {}

    # 1. Query database Warehouse model (primary source of truth)
    try:
        from core.models import Warehouse
        db_warehouses = Warehouse.objects.all().order_by("code", "name")
        for wh in db_warehouses:
            code_key = wh.code.upper()
            result_map[code_key] = {
                "code": wh.code,
                "name": wh.name,
                "warehouse_id": wh.warehouse_uuid,
                "warehouse_uuid": wh.warehouse_uuid,
                "address": wh.address,
                "city": wh.city,
                "zip_code": wh.zip_code,
                "company": wh.company,
                "status": wh.status,
                "group_name": wh.group_name,
                "itms_url": wh.itms_url,
                "is_active_bond": wh.is_active_bond,
                "source": "DATABASE_WAREHOUSE",
            }
    except Exception as exc:
        logger.warning("Error loading warehouses from Warehouse model: %s", exc)

    # 2. Layer with config.json available bonds
    known_bonds = config_service.get_available_bonds()
    for b in known_bonds:
        if "code" in b:
            code_upper = b["code"].upper()
            if code_upper not in result_map:
                result_map[code_upper] = dict(b)
            else:
                for k, v in b.items():
                    if k not in result_map[code_upper] or not result_map[code_upper][k]:
                        result_map[code_upper][k] = v

    try:
        from core.models import InstallationOrder, InstallationKit
        order_warehouses = set(
            InstallationOrder.objects.exclude(warehouse_name="")
            .values_list("warehouse_name", flat=True)
            .distinct()
        )
        kit_warehouses = set(
            InstallationKit.objects.exclude(warehouse="")
            .values_list("warehouse", flat=True)
            .distinct()
        )
        discovered_names = order_warehouses.union(kit_warehouses)

        for name in discovered_names:
            name_clean = str(name).strip()
            if not name_clean:
                continue

            # Derive uppercase code or check if already mapped
            matched_code = None
            for code, b in result_map.items():
                if code in name_clean.upper() or b["name"].upper() == name_clean.upper():
                    matched_code = code
                    break

            if not matched_code:
                # Generate slug/code
                words = name_clean.split()
                derived_code = (
                    "".join(w[0] for w in words if w.isalnum())[:8].upper()
                    or name_clean[:8].upper()
                )
                if derived_code not in result_map:
                    result_map[derived_code] = {
                        "code": derived_code,
                        "name": name_clean,
                        "warehouse_id": derived_code.lower(),
                        "is_discovered": True,
                    }
    except Exception as exc:
        logger.warning("Error discovering warehouses from database: %s", exc)

    # Ensure currently active bond facility is sorted to the top
    active_code = get_active_bond_code().strip().upper()
    all_bonds = list(result_map.values())
    all_bonds.sort(key=lambda b: (0 if b.get("code", "").upper() == active_code else 1, b.get("name", "")))
    return all_bonds


def classify_order_bond_scope(order_or_warehouse: Any, active_code: Optional[str] = None) -> str:
    """
    Classifies an order or warehouse as 'ACTIVE_BOND' or 'CROSS_BOND_EXTERNAL'.
    If warehouse is not specified, it is treated as local/active.
    If warehouse belongs to another facility (e.g. 'Jinja' when working 'AGM'),
    it is tagged as 'CROSS_BOND_EXTERNAL' to prevent skewing AGM's floor counts.
    """
    active = active_code or get_active_bond()["code"]
    active_upper = active.strip().upper()

    wh_raw = ""
    if hasattr(order_or_warehouse, "warehouse_name"):
        wh_raw = getattr(order_or_warehouse, "warehouse_name") or ""
    elif hasattr(order_or_warehouse, "warehouse"):
        wh_raw = getattr(order_or_warehouse, "warehouse") or ""
    elif isinstance(order_or_warehouse, str):
        wh_raw = order_or_warehouse
    elif isinstance(order_or_warehouse, dict):
        wh_raw = order_or_warehouse.get("warehouse_name") or order_or_warehouse.get("warehouse") or ""

    wh = str(wh_raw).strip().upper()
    if not wh:
        # Default / unspecified orders are assumed part of active shift
        return "ACTIVE_BOND"

    # Exact or substring match for active bond code (e.g. AGM)
    if active_upper in wh:
        return "ACTIVE_BOND"

    active_name = get_active_bond()["name"].strip().upper()
    if active_name and (active_name in wh or wh in active_name):
        return "ACTIVE_BOND"

    return "CROSS_BOND_EXTERNAL"
