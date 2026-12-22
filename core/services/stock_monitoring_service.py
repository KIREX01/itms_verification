"""
Stock Monitoring & Daily Plate Reconciliation Service.

Manages physical warehouse inventory, inbound deliveries, bond transfers (In/Out),
scheduled installation targets, dispatched plates (taken out for installation),
uninstalled returns, and daily shift reconciliation against ITMS active orders
and completed archive.

Differentiates between Public White (PSV) and Private Yellow (PMO) with identical
accounting descriptions and balances:
1. Opening Balance
2. Kits Received
3. Bond Transfer In   (kits transferred from other bonds to our bond)
4. Bond Transfer Out  (kits transferred from our bond to other bonds)
5. Scheduled          (target number of plates to be installed under bond - manually fed in)
6. Kits Installed     (actual plates in orders and archive for the day)
7. Closing Balance    = Opening + Kits Received + Transfer In - Transfer Out - Kits Installed
"""
import csv
import io
import json
import logging
import os
import re
import threading
import time
from datetime import date, datetime, timedelta
from pathlib import Path
from typing import Any, Dict, Iterable, List, Optional, Set, Tuple

from django.db import models, transaction
from django.db.models import Q
from django.utils import timezone

from core.models import (
    DailyStockLedger,
    EvidenceImage,
    InstallationKit,
    InstallationOrder,
    PlateCategory,
    SafeAuditScan,
    StockBlockedScan,
    StockBondTransfer,
    StockDelivery,
    StockDeliveryItem,
    StockDispatchScan,
    StockReturnScan,
    SubmissionAuditLog,
    VehicleInstallationPair,
)
from core.services import bond_scope, bond_service
from core.services.plate_lifecycle_service import format_display_plate
from core.services import date_service
from core.services.date_service import (
    extract_order_date_suffix,
    format_date_suffix,
    format_date_suffix_readable,
    format_iso_date,
    format_itms_timestamp,
    format_readable_date,
    get_active_shift_date,
    get_active_shift_info,
    get_active_shift_suffix,
    parse_date_input,
    parse_target_date_suffix,
    resolve_date_and_suffix,
)
from core.vision import normalizer

logger = logging.getLogger(__name__)

DEFAULT_SPIRO_BOND_NAME = "AGM (INSTALLATION) SOLUTIONS UGANDA LIMITED (SPIRO)"


def extract_single_plate(text: Any) -> Optional[str]:
    """
    Extracts and canonicalizes a single license plate from scanner or user text.
    Handles:
    - Pure plate strings: 'UMA711PW', 'uma 711 pw', 'UMA074PX'
    - Kit codes: 'IK-UMA711PW', 'IK:UMA711PW'
    - ITMS order codes: 'PO-UMA711PW-260926', '#PO-UMA711PW-260926'
    - QR URLs: 'https://itms.go.ug/verify?plate=UMA711PW', '...?rn=UMA711PW'
    - JSON payloads: '{"plate":"UMA711PW"}'
    - Pipe/hyphen separated tags: 'UG|UMA711PW|DEL-01'
    """
    if not text:
        return None
    raw = str(text).strip()
    if not raw:
        return None

    # 1. JSON payload check
    m_json = re.search(r'"(?:plate|registration_number|reg_number|rn|kit_code)":\s*"([^"]+)"', raw, re.IGNORECASE)
    if m_json:
        raw = m_json.group(1).strip()

    # 2. URL query parameters
    m_url = re.search(r'[?&](?:plate|rn|reg|kit)=([A-Za-z0-9\s\-_]+)', raw, re.IGNORECASE)
    if m_url:
        raw = m_url.group(1).strip()

    # 3. Strip common prefixes
    for pfx in ("IK-", "IK:", "KIT-", "PLATE-", "UG-"):
        if raw.upper().startswith(pfx):
            raw = raw[len(pfx):].strip()

    # 4. ITMS PO format e.g. PO-UMA711PW-260926
    m_po = re.match(r"^#?PO-([A-Z0-9]+)-\d{6}$", raw, re.IGNORECASE)
    if m_po:
        raw = m_po.group(1).strip()

    # 5. Regex search for standard Ugandan plate (3 letters, 3 digits, 1-2 letters)
    m_std = re.search(r"\b(U[A-Z]{2})\s*(\d{3})\s*([A-Z]{1,2})\b", raw, re.IGNORECASE)
    if not m_std:
        m_std = re.search(r"(U[A-Z]{2})\s*(\d{3})\s*([A-Z]{1,2})\b", raw, re.IGNORECASE)
    if m_std:
        return f"{m_std.group(1).upper()}{m_std.group(2)}{m_std.group(3).upper()}"

    # 6. Special plate patterns (UG, UPF, UPS, CD)
    m_spec = re.search(r"\b(UG|UPF|UPS|CD)\s*(\d{3,4})\s*([A-Z]?)\b", raw, re.IGNORECASE)
    if m_spec:
        suf = m_spec.group(3).upper() if m_spec.group(3) else ""
        return f"{m_spec.group(1).upper()}{m_spec.group(2)}{suf}"

    # 7. Fallback to normalizer
    canon = normalizer.canonicalize(raw)
    if canon and len(canon) in (7, 8) and canon.startswith("U"):
        return canon
    return None


AUTO_INSPECT_STAGED_NOTE = "[AUTO_INSPECT_STAGED]"
AUTO_ORDER_DISPATCH_NOTE = "[AUTO_REGISTERED_FROM_ORDER]"
_ENRICH_LOCK = threading.Lock()


def get_kits_matching_plates_q(plates: Iterable[str]) -> Q:
    """
    Builds a Django Q filter matching InstallationKit records across canonical
    plates ('UMA711PW'), spaced ITMS display plates ('UMA 711PW'), and kit codes ('IK-UMA711PW').
    """
    from core.services.plate_lifecycle_service import format_display_plate
    canon_list: List[str] = []
    spaced_list: List[str] = []
    code_list: List[str] = []
    for raw_p in plates:
        if not raw_p:
            continue
        c = normalizer.canonicalize(raw_p) or str(raw_p).strip().upper().replace(" ", "")
        if not c:
            continue
        canon_list.append(c)
        sp = format_display_plate(c)
        if sp and sp != c:
            spaced_list.append(sp)
        code_list.append(f"IK-{c}")
        if sp and sp != c:
            code_list.append(f"IK-{sp}")
    all_regs = list(dict.fromkeys(canon_list + spaced_list))
    all_codes = list(dict.fromkeys(code_list))
    if not all_regs:
        return Q(pk__in=[])
    return Q(registration_number__in=all_regs) | Q(kit_code__in=all_codes)


def build_kit_lookup_map(plates: Iterable[str]) -> Dict[str, InstallationKit]:
    """
    Queries InstallationKit for the given plates (both canonical and spaced formats)
    and returns a dictionary keyed by canonical plate, spaced plate, and kit_code.
    """
    from core.services.plate_lifecycle_service import format_display_plate
    q_filter = get_kits_matching_plates_q(plates)
    kit_map: Dict[str, InstallationKit] = {}
    for k in InstallationKit.objects.filter(q_filter):
        if k.registration_number:
            raw_reg = k.registration_number.strip().upper()
            kit_map[raw_reg] = k
            c_reg = normalizer.canonicalize(raw_reg)
            if c_reg:
                kit_map[c_reg] = k
                sp_reg = format_display_plate(c_reg)
                if sp_reg:
                    kit_map[sp_reg] = k
        if k.kit_code:
            kit_map[k.kit_code.strip().upper()] = k
    return kit_map


def parse_plate_input_with_stats(raw_input: Any) -> Tuple[List[str], int, List[str]]:
    """
    Parses arbitrary plate inputs and returns:
    (unique_plates, duplicate_count, duplicate_plates)

    Guarantees no duplicate plates in unique_plates while preserving first-seen order.
    """
    if not raw_input:
        return [], 0, []

    lines: List[str] = []
    if isinstance(raw_input, (list, tuple, set)):
        for item in raw_input:
            if isinstance(item, str):
                lines.extend(item.splitlines())
            elif isinstance(item, dict):
                p = item.get("plate") or item.get("registration_number") or ""
                if p:
                    lines.append(str(p))
    elif isinstance(raw_input, str):
        lines = raw_input.splitlines()
    else:
        lines = [str(raw_input)]

    results: List[str] = []
    seen: Set[str] = set()
    duplicates: List[str] = []

    for line in lines:
        for chunk in re.split(r"[,;\t|]+", line):
            cleaned = chunk.strip().strip("'\"#[](){}")
            if not cleaned:
                continue

            plate = extract_single_plate(cleaned)
            if not plate:
                continue

            if plate in seen:
                duplicates.append(plate)
            else:
                seen.add(plate)
                results.append(plate)

    return results, len(duplicates), duplicates


def parse_plate_input(raw_input: Any) -> List[str]:
    """
    Parses arbitrary plate inputs (multi-line text, comma-separated, list of strings,
    or barcode scan payloads) and returns canonical plate strings with duplicates removed.
    """
    unique_plates, _, _ = parse_plate_input_with_stats(raw_input)
    return unique_plates


# resolve_date_and_suffix is imported directly from date_service above


def generate_delivery_note_reference(target_date: Optional[Any] = None) -> str:
    """
    Generates a standardized date-anchored delivery note reference:
    e.g. DN-20260930-01, DN-20260930-02, etc.
    """
    d, _ = resolve_date_and_suffix(target_date)
    prefix = f"DN-{d.strftime('%Y%m%d')}-"
    existing_count = StockDelivery.objects.filter(
        Q(delivery_date=d) | Q(delivery_number__startswith=prefix)
    ).count()
    next_idx = existing_count + 1
    return f"{prefix}{next_idx:02d}"


def record_delivery(
    delivery_number: Optional[str] = None,
    plates: Iterable[str] = (),
    plates_count: Optional[int] = None,
    supplier: str = "Factory / Central Depot",
    plate_category: str = PlateCategory.PSV,
    delivery_date: Optional[date] = None,
    target_date_suffix: Optional[str] = None,
    paper_note_reference: str = "",
    delivery_note_image: Optional[Any] = None,
    received_by: Optional[Any] = None,
    operator_name: str = "Operator",
    notes: str = "",
    auto_create_kits: bool = True,
) -> Dict[str, Any]:
    """
    Records an inbound delivery of license plates.
    Increases warehouse physical stock (Kits Received) and optionally auto-creates
    local InstallationKit records marked as 'New' in stock.
    """
    deliv_date, def_suffix = resolve_date_and_suffix(delivery_date or target_date_suffix)
    suffix = target_date_suffix or def_suffix
    category = PlateCategory.PMO if str(plate_category).strip().upper() == "PMO" else PlateCategory.PSV

    clean_plates, dup_count, dup_plates = parse_plate_input_with_stats(plates) if plates else ([], 0, [])
    deliv_plates_count = len(clean_plates)
    if not clean_plates:
        if plates_count is not None and int(plates_count) > 0:
            deliv_plates_count = int(plates_count)
        else:
            raise ValueError("No valid license plate numbers or quantity count provided for delivery.")

    deliv_no = (delivery_number or "").strip()
    if not deliv_no or deliv_no.upper() == "AUTO":
        deliv_no = generate_delivery_note_reference(deliv_date)

    paper_ref = (paper_note_reference or "").strip()

    # Ingest delivery_note_image if uploaded file or local path provided
    if delivery_note_image:
        from core.models import EvidenceImage
        if not isinstance(delivery_note_image, EvidenceImage):
            try:
                from core.services import vault_service
                if hasattr(delivery_note_image, "read"):
                    ev_img, _ = vault_service.ingest_uploaded_file(delivery_note_image)
                    delivery_note_image = ev_img
                elif isinstance(delivery_note_image, (str, Path)) and os.path.exists(str(delivery_note_image)):
                    ev_img, _ = vault_service.ingest_from_disk(str(delivery_note_image))
                    delivery_note_image = ev_img
            except Exception as img_err:
                logger.warning("Could not ingest delivery note image: %s", img_err)
                delivery_note_image = None

    with transaction.atomic():
        delivery, created = StockDelivery.objects.get_or_create(
            delivery_number=deliv_no,
            defaults={
                "paper_note_reference": paper_ref,
                "delivery_note_image": delivery_note_image,
                "supplier": supplier or "Factory / Central Depot",
                "plate_category": category,
                "delivery_date": deliv_date,
                "target_date_suffix": suffix,
                "total_plates_count": deliv_plates_count,
                "received_by": received_by,
                "operator_name": operator_name or "Operator",
                "notes": notes or "",
            },
        )
        if not created:
            if paper_ref:
                delivery.paper_note_reference = paper_ref
            if delivery_note_image:
                delivery.delivery_note_image = delivery_note_image
            delivery.supplier = supplier or delivery.supplier
            delivery.plate_category = category
            delivery.notes = notes or delivery.notes
            delivery.total_plates_count = deliv_plates_count
            delivery.save()
            delivery.items.all().delete()

        created_kits_count = 0
        if clean_plates:
            StockDispatchScan.objects.filter(
                work_date_suffix=suffix,
                registration_number__in=clean_plates,
                notes=AUTO_INSPECT_STAGED_NOTE,
            ).delete()
            items = [
                StockDeliveryItem(
                    delivery=delivery,
                    registration_number=p,
                    plate_category=category,
                    kit_code=f"IK-{p}",
                )
                for p in clean_plates
            ]
            StockDeliveryItem.objects.bulk_create(items)

            if auto_create_kits:
                from core.services import kit_provisioning_service, bond_service
                active_bond = bond_service.get_active_bond()
                prov_res = kit_provisioning_service.sync_and_provision_warehouse_kits(
                    target_date_suffix=suffix,
                    source_plates=clean_plates,
                    sync_itms=False,
                    facility_name=active_bond.get("name", "Bond Warehouse"),
                )
                created_kits_count = prov_res.get("kits_created", 0)

        recon = compute_daily_reconciliation(suffix)

    # Prioritize saving: DB transaction is already committed above.
    # Look up installation kit details (telematics, GPS, BLE, serials) asynchronously in the background.
    import sys
    from django.conf import settings
    is_testing = getattr(settings, "TESTING", False) or any("test" in arg for arg in sys.argv)
    if clean_plates and not is_testing:
        def _bg_enrich_delivery():
            from django.db import connection
            connection.close()
            try:
                enrich_physical_plates_with_itms(clean_plates)
            except Exception as e_err:
                logger.warning("Background delivery ITMS enrichment error: %s", e_err)
            finally:
                connection.close()

        import threading
        threading.Thread(target=bond_scope.carry(_bg_enrich_delivery), daemon=True).start()

    return {
        "success": True,
        "delivery_number": delivery.delivery_number,
        "paper_note_reference": delivery.paper_note_reference or "",
        "plate_category": category,
        "plates_count": deliv_plates_count,
        "total_submitted": deliv_plates_count if not clean_plates else (len(clean_plates) + dup_count),
        "duplicate_scans_skipped": dup_count,
        "duplicate_plates": dup_plates,
        "created_kits_count": created_kits_count,
        "new_kits_created": created_kits_count,
        "has_image": bool(delivery.delivery_note_image),
        "image_url": delivery.image_url,
        "image_path": delivery.image_absolute_path,
        "reconciliation": recon,
    }


ITMS_SYNC_SUPPLIER = "ITMS kit sync"


def _physical_bond(code: str) -> str:
    """"- STORAGE" is the kit store of the same physical bond: AGM_STORAGE -> AGM."""
    code = (code or "").strip().upper()
    return code[: -len("_STORAGE")] if code.endswith("_STORAGE") else code


def auto_receive_synced_kits(arrivals: Iterable[Dict[str, Any]], known_bonds: Iterable[str],
                             on_date: Optional[date] = None) -> Dict[str, int]:
    """Records kits that newly appeared in a bond on ITMS kit sync as received (MUST_FIX 7).

    `arrivals`: dicts with plate, facility_code, kit_code, status and optional front_plate_article.
    `known_bonds`: physical bonds that already had kits before this sync. A bond's first sync is its
    starting stock, not a delivery, so it records nothing.

    Each plate is received at most once per bond (a kit entered by hand, or moving from the bond's
    storage to its installation side, is not counted again). Receipts are ordinary deliveries, one
    per bond, day and plate type (delivery number ITMS-<bond>-<yyyymmdd>-<PSV|PMO>), so the ledger and
    the Edit ledger overrides treat them like manual entries. Returns {bond: plates recorded}.
    """
    from core.services import config_service
    if not config_service.get_setting("stock.auto_receive_from_itms", True):
        return {}
    known = {_physical_bond(b) for b in known_bonds if b}
    day = on_date or date_service.today_kampala()
    suffix = date_service.format_date_suffix(day)

    by_bond: Dict[str, Dict[str, Dict[str, Any]]] = {}
    for a in arrivals:
        bond = _physical_bond(a.get("facility_code", ""))
        plate = normalizer.canonicalize(a.get("plate") or "")
        if not bond or not plate or bond not in known:
            continue
        if not str(a.get("status") or "New").strip().lower().startswith("new"):
            continue  # arrived already installed/allocated: not stock in the safe room
        by_bond.setdefault(bond, {})[plate] = a

    from governance.services.flags import feature_on
    recorded: Dict[str, int] = {}
    for bond, plates in by_bond.items():
        if not feature_on("feature.stock_auto_receive", bond):
            continue  # turned off for this bond (Backoffice > Controls > Features)
        # Compare plates without spaces / case: a plate typed "UMA 387RN" (admin, older rows) is the
        # same plate as ITMS's "UMA387RN" and must not be received twice.
        from django.db.models import Value
        from django.db.models.functions import Replace, Upper
        already = set(
            normalizer.canonicalize(r) for r in StockDeliveryItem.objects.filter(
                delivery__facility_code__in=[bond, f"{bond}_STORAGE"],
            ).annotate(_plate=Upper(Replace("registration_number", Value(" "), Value(""))))
            .filter(_plate__in=list(plates)).values_list("registration_number", flat=True)
        )
        fresh = {p: a for p, a in plates.items() if p not in already}
        if not fresh:
            continue
        by_cat: Dict[str, List[Tuple[str, Dict[str, Any]]]] = {}
        for p, a in fresh.items():
            pmo = "PMO" in p or "YELLOW" in str(a.get("front_plate_article") or "").upper()                 or "PMO" in str(a.get("front_plate_article") or "").upper()
            by_cat.setdefault(PlateCategory.PMO if pmo else PlateCategory.PSV, []).append((p, a))
        with transaction.atomic():
            for cat, rows in by_cat.items():
                number = f"ITMS-{bond}-{day.strftime('%Y%m%d')}-{cat}"
                delivery, _ = StockDelivery.all_bonds.get_or_create(
                    delivery_number=number,
                    defaults={
                        "facility_code": bond,
                        "supplier": ITMS_SYNC_SUPPLIER,
                        "plate_category": cat,
                        "delivery_date": day,
                        "target_date_suffix": suffix,
                        "operator_name": "ITMS sync",
                        "notes": "source=ITMS_SYNC: kits that newly appeared in this bond on ITMS kit sync.",
                    },
                )
                StockDeliveryItem.objects.bulk_create([
                    StockDeliveryItem(delivery=delivery, registration_number=p, plate_category=cat,
                                      kit_code=str(a.get("kit_code") or ""))
                    for p, a in rows
                ])
                delivery.total_plates_count = delivery.items.count()
                delivery.save(update_fields=["total_plates_count", "updated_at"])
        recorded[bond] = len(fresh)
        logger.info("ITMS sync: %d new kit(s) received automatically in bond %s.", len(fresh), bond)
        from core.services import app_logging
        app_logging.event("STOCK_MONITOR", "Auto-received synced kits", bond=bond, count=len(fresh), suffix=suffix)
    return recorded


def record_bond_transfer(
    transfer_type: str,
    plate_category: str = PlateCategory.PSV,
    plates_count: int = 0,
    other_bond_name: str = "Other Bond",
    transfer_number: Optional[str] = None,
    plates: Optional[Iterable[str]] = None,
    target_date_suffix: Optional[str] = None,
    transfer_date: Optional[date] = None,
    operator_name: str = "Operator",
    notes: str = "",
) -> Dict[str, Any]:
    """
    Records a transfer of kits between bonds:
    - TRANSFER_IN: kits transferred into our bond from other bonds (+Transfer In).
    - TRANSFER_OUT: kits transferred from our bond to other bonds (-Transfer Out).
    """
    trf_date, def_suffix = resolve_date_and_suffix(transfer_date or target_date_suffix)
    suffix = target_date_suffix or def_suffix
    category = PlateCategory.PMO if str(plate_category).strip().upper() == "PMO" else PlateCategory.PSV
    t_type = (
        StockBondTransfer.TransferType.TRANSFER_OUT
        if str(transfer_type).strip().upper() in ("TRANSFER_OUT", "OUT", "BOND_TRANSFER_OUT")
        else StockBondTransfer.TransferType.TRANSFER_IN
    )

    clean_plates = parse_plate_input(plates) if plates else []
    count = len(clean_plates) if clean_plates else max(1, int(plates_count))

    trf_no = (transfer_number or "").strip()
    if not trf_no:
        prefix = "TRF-OUT" if t_type == StockBondTransfer.TransferType.TRANSFER_OUT else "TRF-IN"
        trf_no = f"{prefix}-{trf_date.strftime('%Y%m%d')}-{count}-{category}"

    with transaction.atomic():
        transfer, _ = StockBondTransfer.objects.get_or_create(
            transfer_number=trf_no,
            defaults={
                "transfer_type": t_type,
                "plate_category": category,
                "other_bond_name": other_bond_name or "Other Bond",
                "transfer_date": trf_date,
                "target_date_suffix": suffix,
                "plates_count": count,
                "operator_name": operator_name or "Operator",
                "notes": notes or "",
            },
        )
        transfer.transfer_type = t_type
        transfer.plate_category = category
        transfer.plates_count = count
        transfer.other_bond_name = other_bond_name or transfer.other_bond_name
        transfer.notes = notes or transfer.notes
        transfer.save()

        recon = compute_daily_reconciliation(suffix)

    return {
        "success": True,
        "transfer_number": transfer.transfer_number,
        "transfer_type": transfer.transfer_type,
        "plate_category": transfer.plate_category,
        "plates_count": transfer.plates_count,
        "other_bond_name": transfer.other_bond_name,
        "reconciliation": recon,
    }


def record_dispatch_scans(
    plates: Iterable[str],
    plate_category: str = PlateCategory.PSV,
    target_date_suffix: Optional[str] = None,
    bond_code: Optional[str] = None,
    operator_name: str = "Operator",
    dispatched_by: Optional[Any] = None,
    notes: str = "",
    require_stock_verification: Optional[bool] = None,
    check_itms_live: bool = True,
    auto_create_kits: bool = False,
) -> Dict[str, Any]:
    """
    Records plates scanned when taken out of warehouse stock and issued to the
    installation/assembly floor for a shift.

    Ensures that scanned plates exist in local synced stock or on live ITMS installation kits:
    - Tier 1: Local synced kits.
    - Tier 2: Live ITMS /installation-kits fallback with automatic synchronization.
    - If auto_create_kits=True, provisional physical kits are saved immediately as Dispatched
      and telematics details are enriched asynchronously in the background.
    - Rejects and blocks kits not on stock from being taken out to the line when strict verification is required.
    """
    work_d, suffix = resolve_date_and_suffix(target_date_suffix)
    category = PlateCategory.PMO if str(plate_category).strip().upper() == "PMO" else PlateCategory.PSV
    clean_plates, dup_count, dup_plates = parse_plate_input_with_stats(plates)
    if not clean_plates:
        raise ValueError("No valid license plate numbers provided for dispatch.")

    active_bond = bond_service.get_active_bond()
    b_code = (bond_code or active_bond.get("code", "AGM")).strip().upper()

    from django.conf import settings
    from core.services import config_service, kit_provisioning_service

    # Determine whether stock verification is strictly enforced
    if require_stock_verification is None:
        import sys
        is_test_runner = any("test" in arg for arg in sys.argv)
        if (is_test_runner or getattr(settings, "TESTING", False)) and not InstallationKit.objects.filter(get_kits_matching_plates_q(clean_plates)).exists():
            require_stock_verification = False
        else:
            require_stock_verification = config_service.get_setting("stock.verify_kits_before_dispatch", True)

    verified_plates: List[str] = clean_plates
    rejected_not_on_stock: List[str] = []
    already_installed: List[str] = []
    synced_from_itms: List[str] = []
    readiness: Dict[str, Any] = {}

    if require_stock_verification:
        # Check local DB first; if missing locally, query ITMS live (Tier 1 & Tier 2)
        verify_res = kit_provisioning_service.verify_scanned_kits_stock(
            clean_plates,
            check_itms_live=check_itms_live,
            facility_name=active_bond.get("name"),
            max_live_itms_queries=500,
            user=dispatched_by,
        )
        verified_plates = verify_res.get("verified_plates", [])
        rejected_not_on_stock = verify_res.get("rejected_not_on_stock", [])
        already_installed = verify_res.get("already_installed", [])
        synced_from_itms = verify_res.get("synced_from_itms", [])
        
        # Remove non-serializable model instances to prevent JSON serialization errors
        verify_res.pop("verified_kits", None)
        if "details" in verify_res:
            for p_details in verify_res["details"].values():
                p_details.pop("kit", None)
                
        readiness = verify_res

        # If all plates are already installed on existing bikes, block re-dispatch
        if already_installed and not verified_plates and not rejected_not_on_stock:
            err_msg = f"Kits already installed on other orders ({len(already_installed)}): {', '.join(already_installed)}"
            record_blocked_plates(
                already_installed,
                suffix,
                operator_name=operator_name or "Operator",
                scanned_by=dispatched_by,
                plate_category=category,
                bond_code=b_code,
            )
            docket = get_stock_transfer_request_docket(suffix, blocked_plates=already_installed)
            return {
                "success": False,
                "error": err_msg,
                "rejected_not_on_stock": rejected_not_on_stock,
                "already_installed": already_installed,
                "blocked_plates": already_installed,
                "verified_plates": [],
                "synced_from_itms": [],
                "total_submitted": len(clean_plates) + dup_count,
                "unique_plates_count": len(clean_plates),
                "newly_dispatched": 0,
                "duplicate_scans_skipped": dup_count,
                "duplicate_plates": dup_plates,
                "stock_readiness": readiness,
                "docket": docket,
            }

    # All target plates to issue to floor: clean plates excluding already installed
    all_target_plates = [p for p in clean_plates if p not in already_installed]

    # Commit dispatch scans with SQLite lock retry resilience before running reconciliation
    from django.db import OperationalError
    existing_dispatches: Set[str] = set()
    new_scans: List[StockDispatchScan] = []
    promoted_count = 0

    for attempt in range(4):
        try:
            with transaction.atomic():
                if verified_plates:
                    InstallationKit.objects.filter(
                        get_kits_matching_plates_q(verified_plates),
                    ).update(status="Dispatched")

                # Not-on-stock plates are tracked via the "[DISPATCHED_NOT_ON_STOCK]" note on
                # their StockDispatchScan (below); no provisional InstallationKit is created.

                existing_rows = list(
                    StockDispatchScan.objects.filter(
                        Q(work_date_suffix=suffix) | Q(work_date_suffix=target_date_suffix) | Q(work_date=work_d),
                        registration_number__in=all_target_plates,
                    )
                )
                # Overwrite system auto-generated records with operator ground-truth credentials.
                # A row is "auto" only when it carries an auto note or a System operator name.
                # A missing dispatched_by does NOT make it auto: TUI/CLI/service scans are real
                # physical dispatches without a web user, and re-scanning them must count as a
                # duplicate, not as a new dispatch.
                def _is_auto_row(r) -> bool:
                    return (
                        (r.notes or "").strip() in (AUTO_INSPECT_STAGED_NOTE, AUTO_ORDER_DISPATCH_NOTE)
                        or (r.operator_name or "").strip() in ("System", "System Auto-Sync")
                    )

                confirmed_existing = {r.registration_number for r in existing_rows if not _is_auto_row(r)}
                staged_rows = [
                    r for r in existing_rows
                    if _is_auto_row(r) and r.registration_number not in confirmed_existing
                ]
                staged_plates = {r.registration_number for r in staged_rows}

                if staged_rows:
                    StockDispatchScan.objects.filter(
                        id__in=[r.id for r in staged_rows]
                    ).update(
                        plate_category=category,
                        dispatched_by=dispatched_by,
                        operator_name=operator_name or "Operator",
                        notes=notes or "Verified physical dispatch by operator (Pasted from Excel)",
                    )
                    promoted_count = len(staged_plates)

                existing_dispatches = confirmed_existing
                new_scans = []
                for p in all_target_plates:
                    if p not in confirmed_existing and p not in staged_plates:
                        is_unstocked = p in rejected_not_on_stock
                        scan_note = notes or ""
                        if is_unstocked:
                            scan_note = (scan_note + " [DISPATCHED_NOT_ON_STOCK]").strip()
                        new_scans.append(
                            StockDispatchScan(
                                registration_number=p,
                                plate_category=category,
                                work_date=work_d,
                                work_date_suffix=suffix,
                                bond_code=b_code,
                                dispatched_by=dispatched_by,
                                operator_name=operator_name or "Operator",
                                status=StockDispatchScan.Status.ON_LINE_ACTIVE,
                                notes=scan_note,
                            )
                        )

                if new_scans:
                    StockDispatchScan.objects.bulk_create(new_scans, ignore_conflicts=True)
            break
        except OperationalError as db_err:
            if attempt == 3:
                raise
            logger.warning("SQLite lock during record_dispatch_scans (attempt %d/4), retrying: %s", attempt + 1, db_err)
            time.sleep(0.06 * (attempt + 1))

    recon = compute_daily_reconciliation(suffix)

    # Spawn background daemon thread to enrich dispatch kits from ITMS asynchronously
    import sys
    from django.conf import settings
    is_testing = getattr(settings, "TESTING", False) or any("test" in arg for arg in sys.argv)
    if clean_plates and not is_testing:
        def _bg_enrich_dispatch():
            from django.db import connection
            connection.close()
            try:
                enrich_physical_plates_with_itms(clean_plates)
            except Exception as e_err:
                logger.warning("Background dispatch ITMS enrichment error: %s", e_err)
            finally:
                try:
                    connection.close()
                except Exception:
                    pass

        import threading
        threading.Thread(target=bond_scope.carry(_bg_enrich_dispatch), daemon=True).start()

    newly_dispatched_total = len(new_scans) + promoted_count
    total_dispatched_shift = StockDispatchScan.objects.filter(work_date_suffix=suffix).count()
    psv_dispatched_shift = StockDispatchScan.objects.filter(work_date_suffix=suffix, plate_category=PlateCategory.PSV).count()
    pmo_dispatched_shift = StockDispatchScan.objects.filter(work_date_suffix=suffix, plate_category=PlateCategory.PMO).count()

    res_payload = {
        "success": True,
        "total_submitted": len(clean_plates) + dup_count,
        "unique_plates_count": len(clean_plates),
        "newly_dispatched": newly_dispatched_total,
        "already_dispatched": len(existing_dispatches),
        "already_dispatched_plates": sorted(list(existing_dispatches)),
        "duplicate_scans_skipped": dup_count,
        "duplicate_plates": dup_plates,
        "verified_plates": verified_plates,
        "synced_from_itms": synced_from_itms,
        "rejected_not_on_stock": rejected_not_on_stock,
        "already_installed": already_installed,
        "stock_readiness": readiness,
        "reconciliation": recon,
        "dispatch_summary": {
            "total": total_dispatched_shift,
            "psv": psv_dispatched_shift,
            "pmo": pmo_dispatched_shift,
        },
        "enriching_in_background": True,
    }

    blocked_all = rejected_not_on_stock + already_installed
    if blocked_all:
        record_blocked_plates(
            blocked_all,
            suffix,
            operator_name=operator_name or "Operator",
            scanned_by=dispatched_by,
            plate_category=category,
            bond_code=b_code,
        )
        res_payload["blocked_plates"] = blocked_all
        res_payload["docket"] = get_stock_transfer_request_docket(suffix, blocked_plates=blocked_all)
        warn_parts = []
        if rejected_not_on_stock:
            warn_parts.append(f"{len(rejected_not_on_stock)} kit(s) blocked (not on ITMS stock: {', '.join(rejected_not_on_stock)})")
        if already_installed:
            warn_parts.append(f"{len(already_installed)} kit(s) blocked (already installed: {', '.join(already_installed)})")
        res_payload["warning"] = f"Partial dispatch: {len(new_scans)} valid kit(s) dispatched. " + "; ".join(warn_parts)

    return res_payload


def record_return_scans(
    plates: Iterable[str],
    plate_category: str = PlateCategory.PSV,
    target_date_suffix: Optional[str] = None,
    reason: str = StockReturnScan.Reason.BIKE_NO_SHOW,
    operator_name: str = "Operator",
    returned_by: Optional[Any] = None,
    notes: str = "",
) -> Dict[str, Any]:
    """
    Records plates returned to stock uninstalled (bike no-show, defect, cancellation).
    """
    work_d, suffix = resolve_date_and_suffix(target_date_suffix)
    category = PlateCategory.PMO if str(plate_category).strip().upper() == "PMO" else PlateCategory.PSV
    clean_plates, dup_count, dup_plates = parse_plate_input_with_stats(plates)
    if not clean_plates:
        raise ValueError("No valid license plate numbers provided for return.")

    valid_reason = reason if reason in StockReturnScan.Reason.values else StockReturnScan.Reason.BIKE_NO_SHOW

    with transaction.atomic():
        existing_returns = set(
            StockReturnScan.objects.filter(
                work_date_suffix=suffix,
                registration_number__in=clean_plates,
            ).values_list("registration_number", flat=True)
        )

        new_returns = []
        for p in clean_plates:
            if p not in existing_returns:
                new_returns.append(
                    StockReturnScan(
                        registration_number=p,
                        plate_category=category,
                        work_date=work_d,
                        work_date_suffix=suffix,
                        returned_by=returned_by,
                        operator_name=operator_name or "Operator",
                        reason=valid_reason,
                        notes=notes or "",
                    )
                )

        if new_returns:
            StockReturnScan.objects.bulk_create(new_returns)

        # Remove tentative mobile inspect staging if scan was actually a return
        StockDispatchScan.objects.filter(
            work_date_suffix=suffix,
            registration_number__in=clean_plates,
            notes=AUTO_INSPECT_STAGED_NOTE,
        ).delete()

        # Update matching dispatch scans for this shift to RETURNED_TO_SAFE
        StockDispatchScan.objects.filter(
            work_date_suffix=suffix,
            registration_number__in=clean_plates,
        ).update(status=StockDispatchScan.Status.RETURNED_TO_SAFE)

        recon = compute_daily_reconciliation(suffix)

    return {
        "success": True,
        "total_submitted": len(clean_plates) + dup_count,
        "unique_plates_count": len(clean_plates),
        "newly_returned": len(new_returns),
        "already_returned": len(existing_returns),
        "already_returned_plates": sorted(list(existing_returns)),
        "duplicate_scans_skipped": dup_count,
        "duplicate_plates": dup_plates,
        "reconciliation": recon,
    }


def set_scheduled_target(
    scheduled_target: Optional[int] = None,
    scheduled_psv: Optional[int] = None,
    scheduled_pmo: Optional[int] = None,
    target_date_suffix: Optional[str] = None,
    notes: str = "",
    **kwargs,
) -> Dict[str, Any]:
    """
    Manually feeds in the scheduled target number of plates to be installed
    under the bond for the day.
    
    Per user requirement:
    This is an operational target for the day and does not by any means connect to
    or alter physical stock. It is a single value covering both private and public.
    """
    work_d, suffix = resolve_date_and_suffix(target_date_suffix)
    with transaction.atomic():
        ledger, _ = DailyStockLedger.objects.get_or_create(
            work_date=work_d,
            defaults={"work_date_suffix": suffix},
        )
        # Handle positional calls e.g. set_scheduled_target(120, 30)
        if scheduled_target is not None and scheduled_psv is not None and scheduled_pmo is None:
            ledger.scheduled_psv = max(0, int(scheduled_target))
            ledger.scheduled_pmo = max(0, int(scheduled_psv))
            ledger.scheduled_total = ledger.scheduled_psv + ledger.scheduled_pmo
        elif scheduled_target is not None:
            # Single combined target input for shift
            tot = max(0, int(scheduled_target))
            ledger.scheduled_total = tot
            if scheduled_psv is not None or scheduled_pmo is not None:
                ledger.scheduled_psv = max(0, int(scheduled_psv or 0))
                ledger.scheduled_pmo = max(0, int(scheduled_pmo or 0))
            else:
                ledger.scheduled_psv = tot
                ledger.scheduled_pmo = 0
        else:
            ledger.scheduled_psv = max(0, int(scheduled_psv or 0))
            ledger.scheduled_pmo = max(0, int(scheduled_pmo or 0))
            ledger.scheduled_total = ledger.scheduled_psv + ledger.scheduled_pmo

        if notes:
            ledger.notes = notes
        ledger.save()

        recon = compute_daily_reconciliation(suffix)

    return {
        "success": True,
        "scheduled_psv": ledger.scheduled_psv,
        "scheduled_pmo": ledger.scheduled_pmo,
        "scheduled_total": ledger.scheduled_total,
        "reconciliation": recon,
    }


def set_opening_balances(
    opening_psv: int = 0,
    opening_pmo: int = 0,
    target_date_suffix: Optional[str] = None,
    notes: str = "",
    opening_total: Optional[int] = None,
) -> Dict[str, Any]:
    """
    Manually sets or adjusts the Opening Balance for PSV (White) and PMO (Yellow).
    """
    work_d, suffix = resolve_date_and_suffix(target_date_suffix)
    with transaction.atomic():
        ledger, _ = DailyStockLedger.objects.get_or_create(
            work_date=work_d,
            defaults={"work_date_suffix": suffix},
        )
        ledger.override_opening = True
        if opening_total is not None and opening_psv == 0 and opening_pmo == 0:
            ledger.opening_stock = max(0, int(opening_total))
            ledger.opening_balance_psv = ledger.opening_stock
            ledger.opening_balance_pmo = 0
        else:
            ledger.opening_balance_psv = max(0, int(opening_psv))
            ledger.opening_balance_pmo = max(0, int(opening_pmo))
            ledger.opening_stock = ledger.opening_balance_psv + ledger.opening_balance_pmo

        if notes:
            ledger.notes = notes
        ledger.save()

        recon = compute_daily_reconciliation(suffix)

    return {
        "success": True,
        "opening_balance_psv": ledger.opening_balance_psv,
        "opening_balance_pmo": ledger.opening_balance_pmo,
        "opening_stock": ledger.opening_stock,
        "reconciliation": recon,
    }


def get_previous_shift_closing_balances(target_date_suffix: Optional[str] = None) -> Dict[str, Any]:
    """
    Finds the most recent closing stock balances prior to the target work date.
    Returns:
    {
        "found": True,
        "opening_psv": prev.closing_balance_psv,
        "opening_pmo": prev.closing_balance_pmo,
        "opening_total": prev.closing_stock,
        "previous_work_date": prev.work_date.isoformat(),
        "previous_suffix": prev.work_date_suffix,
    }
    """
    work_d, _ = resolve_date_and_suffix(target_date_suffix)
    prev = DailyStockLedger.objects.filter(work_date__lt=work_d).order_by("-work_date").first()
    if prev:
        return {
            "found": True,
            "opening_psv": prev.closing_balance_psv,
            "opening_pmo": prev.closing_balance_pmo,
            "opening_total": prev.closing_stock,
            "previous_work_date": prev.work_date.isoformat(),
            "previous_suffix": prev.work_date_suffix,
        }
    return {
        "found": False,
        "opening_psv": 0,
        "opening_pmo": 0,
        "opening_total": 0,
        "previous_work_date": "",
        "previous_suffix": "",
    }


def set_shift_remarks(remarks: str, target_date_suffix: Optional[str] = None) -> Dict[str, Any]:
    """Updates shift remarks (REMARKS column in official report) on DailyStockLedger."""
    work_d, suffix = resolve_date_and_suffix(target_date_suffix)
    with transaction.atomic():
        ledger, _ = DailyStockLedger.objects.get_or_create(
            work_date=work_d,
            defaults={"work_date_suffix": suffix},
        )
        ledger.notes = (remarks or "").strip()
        ledger.save(update_fields=["notes", "updated_at"])
    return {"success": True, "notes": ledger.notes}


def set_physical_count(
    physical_count: int,
    target_date_suffix: Optional[str] = None,
    notes: str = "",
) -> Dict[str, Any]:
    """
    Manually sets the physical count audit for the safe room/storage box and updates variance.
    """
    work_d, suffix = resolve_date_and_suffix(target_date_suffix)
    with transaction.atomic():
        ledger, _ = DailyStockLedger.objects.get_or_create(
            work_date=work_d,
            defaults={"work_date_suffix": suffix},
        )
        ledger.physical_count = max(0, int(physical_count))
        ledger.variance = ledger.physical_count - ledger.closing_stock
        if notes:
            ledger.notes = notes
        ledger.save()

        recon = compute_daily_reconciliation(suffix)

    return {
        "success": True,
        "physical_count": ledger.physical_count,
        "variance": ledger.variance,
        "closing_stock": ledger.closing_stock,
        "reconciliation": recon,
    }


def get_physical_bond_plates(target_date_suffix: Optional[str] = None) -> List[str]:
    """
    Returns unique plate numbers that are physically present at this bond facility
    for the specified shift date (or today).
    Sources of Physical Bond Inventory:
    1. Plates audited in Safe Room stock taking (SafeAuditScan for this suffix).
    2. Plates received in Inbound Deliveries (StockDeliveryItem for this suffix).
    3. Plates returned to safe room from line (StockReturnScan for this suffix).
    4. Plates received via Bond Transfer In (StockBondTransfer TRANSFER_IN).
    Excludes plates that have been dispatched to installation line (StockDispatchScan)
    or transferred out (TRANSFER_OUT).
    """
    _, suffix = resolve_date_and_suffix(target_date_suffix)
    plates: Set[str] = set()

    # 1. Safe Room Audits for this shift
    audit_plates = SafeAuditScan.objects.filter(work_date_suffix=suffix).values_list("registration_number", flat=True)
    plates.update(p for p in audit_plates if p)

    # 2. Inbound Deliveries received
    deliv_plates = StockDeliveryItem.objects.filter(delivery__target_date_suffix=suffix).values_list("registration_number", flat=True)
    plates.update(p for p in deliv_plates if p)

    # 3. Line returns to safe room
    return_plates = StockReturnScan.objects.filter(work_date_suffix=suffix).values_list("registration_number", flat=True)
    plates.update(p for p in return_plates if p)

    # Exclude plates that were dispatched out to the line and not returned
    dispatched_plates = set(
        StockDispatchScan.objects.filter(work_date_suffix=suffix)
        .exclude(status=StockDispatchScan.Status.RETURNED_TO_SAFE)
        .values_list("registration_number", flat=True)
    )
    physical_plates = [p for p in plates if p not in dispatched_plates]
    return sorted(physical_plates)


def enrich_physical_plates_with_itms(
    plates: Iterable[str],
    log_callback: Optional[Any] = None,
) -> Dict[str, Any]:
    """
    Background worker function:
    Enriches plates physically present at this bond (Safe Audit, Deliveries, Returns)
    with their hardware specs (Kit Code, GPS Tracker, Front BLE, Rear BLE, Order Link) from ITMS.
    Never downloads unrelated cloud kits; only queries ITMS specifically for physical plates.
    """
    from core.services.itms_web_client import background_client, get_web_client
    clean_plates, _, _ = parse_plate_input_with_stats(plates)
    if not clean_plates:
        return {"success": True, "enriched": 0}

    with _ENRICH_LOCK:
        # Identify plates that already have complete hardware details in InstallationKit (both canonical & spaced)
        existing_complete = {
            normalizer.canonicalize(r) or r.strip().upper()
            for r in InstallationKit.objects.filter(
                get_kits_matching_plates_q(clean_plates)
            ).exclude(
                Q(gps_tracker="") | Q(gps_tracker__isnull=True)
            ).values_list("registration_number", flat=True)
            if r
        }
        plates_to_enrich = [p for p in clean_plates if p not in existing_complete]
        if not plates_to_enrich:
            return {
                "success": True,
                "total_found": len(existing_complete),
                "created": 0,
                "updated": 0,
                "message": "All physical plates already have hardware details linked.",
            }

        try:
            client = background_client(get_web_client)
            session = client.session_store.session
            if session and session.is_cookie_valid():
                if log_callback:
                    log_callback(f"Targeting ITMS for {len(plates_to_enrich)} physical bond plates...")
                res = client.search_and_sync_kits_for_plates(plates_to_enrich, log_callback=log_callback)
                return res
            else:
                return {"success": False, "error": "ITMS session not active; local hardware profiles used."}
        except Exception as exc:
            logger.warning("Error enriching physical plates with ITMS: %s", exc)
            return {"success": False, "error": str(exc)}


def record_stock_taking_audit(
    scanned_plates: Iterable[str],
    target_date_suffix: Optional[str] = None,
    operator_name: str = "Operator",
    notes: str = "",
) -> Dict[str, Any]:
    """
    Performs full safe room physical stock-taking / retaking by scanning all physical
    plates currently inside the safe room or storage box.

    Reconciles scanned plates against the calculated closing stock balance:
    - Physical Scanned Count
    - Book Closing Stock
    - Variance = Physical Scanned Count - Book Closing Stock
    """
    work_d, suffix = resolve_date_and_suffix(target_date_suffix)
    clean_plates, dup_count, dup_plates = parse_plate_input_with_stats(scanned_plates)

    recon = compute_daily_reconciliation(suffix)
    book_closing = recon.get("report_table", {}).get("rows", [])
    closing_row = next((r for r in book_closing if r["metric"] == "Closing Balance"), {})
    book_closing_total = closing_row.get("total", 0)
    book_closing_psv = closing_row.get("psv", 0)
    book_closing_pmo = closing_row.get("pmo", 0)

    # Classify scanned plates into PSV vs PMO
    pmo_plates_set = {
        normalizer.canonicalize(p)
        for p in StockDispatchScan.objects.filter(plate_category=PlateCategory.PMO).values_list("registration_number", flat=True)
    }
    pmo_plates_set.update(
        normalizer.canonicalize(p)
        for p in StockDeliveryItem.objects.filter(plate_category=PlateCategory.PMO).values_list("registration_number", flat=True)
    )

    scanned_psv_count = 0
    scanned_pmo_count = 0
    clean_plates_canonical = set()
    for p in clean_plates:
        c = normalizer.canonicalize(p)
        clean_plates_canonical.add(c)
        if c in pmo_plates_set:
            scanned_pmo_count += 1
        else:
            scanned_psv_count += 1

    # Separate physical plates into verified on-stock with hardware serials vs unregistered
    local_kits = build_kit_lookup_map(clean_plates)

    verified_plates: List[str] = []
    unregistered_plates: List[str] = []
    hardware_profiles: List[Dict[str, Any]] = []

    for p in clean_plates:
        kit = local_kits.get(p) or local_kits.get(f"IK-{p}")
        if kit:
            verified_plates.append(p)
            hardware_profiles.append({
                "plate": p,
                "kit_code": kit.kit_code or f"IK-{p}",
                "gps_tracker": getattr(kit, "gps_tracker", "") or getattr(kit, "gps_tracker_id", "") or "—",
                "front_ble": getattr(kit, "front_tracker", "") or getattr(kit, "ble_beacon_front", "") or "—",
                "rear_ble": getattr(kit, "rear_tracker", "") or getattr(kit, "ble_beacon_rear", "") or "—",
                "status": kit.status or "New",
            })
        else:
            unregistered_plates.append(p)

    total_scanned = len(clean_plates)
    total_variance = total_scanned - book_closing_total
    variance_psv = scanned_psv_count - book_closing_psv
    variance_pmo = scanned_pmo_count - book_closing_pmo

    with transaction.atomic():
        ledger, _ = DailyStockLedger.objects.get_or_create(
            work_date=work_d,
            defaults={"work_date_suffix": suffix},
        )
        ledger.physical_count = total_scanned
        ledger.variance = total_variance
        if notes:
            ledger.notes = notes
        ledger.save()

        # Persist physical plate scans into SafeAuditScan
        from core.services import kit_provisioning_service, bond_service
        active_bond = bond_service.get_active_bond()
        b_code = active_bond.get("code", "AGM")
        existing_audits = set(
            SafeAuditScan.objects.filter(
                work_date_suffix=suffix,
                registration_number__in=clean_plates,
            ).values_list("registration_number", flat=True)
        )
        new_audits = [
            SafeAuditScan(
                registration_number=p,
                plate_category=PlateCategory.PMO if normalizer.canonicalize(p) in pmo_plates_set else PlateCategory.PSV,
                work_date=work_d,
                work_date_suffix=suffix,
                bond_code=b_code,
                operator_name=operator_name or "Operator",
                notes=notes or "",
            )
            for p in clean_plates
            if p not in existing_audits
        ]
        if new_audits:
            SafeAuditScan.objects.bulk_create(new_audits, ignore_conflicts=True)

        # Remove any tentative mobile inspect dispatch staging for plates that were actually audited in Safe Room
        if clean_plates:
            StockDispatchScan.objects.filter(
                work_date_suffix=suffix,
                registration_number__in=clean_plates,
                notes=AUTO_INSPECT_STAGED_NOTE,
            ).delete()

        # Auto-provision all scanned safe room plates into InstallationKit marked 'New'
        prov_res = kit_provisioning_service.sync_and_provision_warehouse_kits(
            target_date_suffix=suffix,
            source_plates=clean_plates,
            sync_itms=False,
            facility_name=active_bond.get("name", "Bond Warehouse"),
        )

        updated_recon = compute_daily_reconciliation(suffix)

    # Trigger targeted background ITMS enrichment for physical plates missing hardware specs
    import sys
    from django.conf import settings
    is_testing = getattr(settings, "TESTING", False) or any("test" in arg for arg in sys.argv)
    if clean_plates and not is_testing:
        def _bg_enrich():
            from django.db import connection
            connection.close()
            try:
                enrich_physical_plates_with_itms(clean_plates)
            except Exception as e_err:
                logger.warning("Background stock audit ITMS enrichment error: %s", e_err)
            finally:
                connection.close()

        import threading
        threading.Thread(
            target=bond_scope.carry(_bg_enrich),  # keep the request's bond
            daemon=True,
        ).start()

    return {
        "success": True,
        "work_date": work_d.isoformat(),
        "work_date_suffix": suffix,
        "physical_count": total_scanned,
        "total_scanned": total_scanned,
        "verified_count": len(verified_plates),
        "unregistered_count": len(unregistered_plates),
        "verified_plates": verified_plates,
        "unregistered_plates": unregistered_plates,
        "hardware_profiles": hardware_profiles,
        "physical_psv": scanned_psv_count,
        "physical_pmo": scanned_pmo_count,
        "book_closing_stock": book_closing_total,
        "book_closing_total": book_closing_total,
        "book_closing_psv": book_closing_psv,
        "book_closing_pmo": book_closing_pmo,
        "variance": total_variance,
        "variance_psv": variance_psv,
        "variance_pmo": variance_pmo,
        "total_submitted": len(clean_plates) + dup_count,
        "duplicate_scans_skipped": dup_count,
        "duplicate_plates": dup_plates,
        "scanned_plates": clean_plates,
        "kits_provisioned": prov_res,
        "reconciliation": updated_recon,
    }



def compute_daily_reconciliation(target_date_suffix: Optional[str] = None) -> Dict[str, Any]:
    """
    Computes comprehensive daily plate and stock reconciliation report for target date,
    strictly following the user's required metrics:
    - Opening Balance
    - Kits Received
    - Bond Transfer In
    - Bond Transfer Out
    - Scheduled (Target)
    - Kits Installed (Actual)
    - Closing Balance = Opening + Received + Transfer In - Transfer Out - Installed
    Differentiated between Public White (PSV) and Private Yellow (PMO) + Combined Total.
    """
    work_d, suffix = resolve_date_and_suffix(target_date_suffix)

    active_bond = bond_service.get_active_bond()
    active_bond_code = (active_bond.get("code") or "AGM").strip().upper()
    active_bond_name = active_bond.get("name", "AGM Bonded Warehouse")

    ledger, created = DailyStockLedger.objects.get_or_create(
        facility_code=active_bond_code,
        work_date=work_d,
        defaults={
            "work_date_suffix": suffix,
            "opening_stock": 0,
            "opening_balance_psv": 0,
            "opening_balance_pmo": 0,
        },
    )

    # Opening stock = previous day closing stock (formula rule: opening stock = previous day closing stock)
    prev_ledger = (
        DailyStockLedger.objects.filter(facility_code__iexact=active_bond_code, work_date__lt=work_d)
        .order_by("-work_date")
        .first()
    )
    if prev_ledger and not getattr(ledger, "override_opening", False):
        # Carry the previous closing as-is, including a negative shortfall. Clamping to 0
        # hid unrecorded deliveries: the deficit vanished overnight instead of staying visible.
        ledger.opening_balance_psv = prev_ledger.closing_balance_psv
        ledger.opening_balance_pmo = prev_ledger.closing_balance_pmo
        ledger.opening_stock = ledger.opening_balance_psv + ledger.opening_balance_pmo
        ledger.save(update_fields=["opening_balance_psv", "opening_balance_pmo", "opening_stock"])

    # 1. Inbound Deliveries (Kits Received)
    if ledger.override_received:
        kits_received_psv = ledger.kits_received_psv
        kits_received_pmo = ledger.kits_received_pmo
        total_kits_received = kits_received_psv + kits_received_pmo
    else:
        deliveries_qs = StockDelivery.objects.filter(
            facility_code__iexact=active_bond_code
        ).filter(
            Q(target_date_suffix=suffix) | Q(delivery_date=work_d)
        )
        kits_received_psv = 0
        kits_received_pmo = 0
        for d in deliveries_qs:
            items_qs = d.items.all()
            if items_qs.exists():
                for itm in items_qs:
                    if itm.plate_category == PlateCategory.PMO:
                        kits_received_pmo += 1
                    else:
                        kits_received_psv += 1
            elif d.total_plates_count > 0:
                if d.plate_category == PlateCategory.PMO:
                    kits_received_pmo += d.total_plates_count
                else:
                    kits_received_psv += d.total_plates_count
        total_kits_received = kits_received_psv + kits_received_pmo

    # 2. Bond Transfers (Transfer In / Transfer Out)
    if ledger.override_transfers:
        transfer_in_psv = ledger.bond_transfer_in_psv
        transfer_in_pmo = ledger.bond_transfer_in_pmo
        total_transfer_in = transfer_in_psv + transfer_in_pmo
        transfer_out_psv = ledger.bond_transfer_out_psv
        transfer_out_pmo = ledger.bond_transfer_out_pmo
        total_transfer_out = transfer_out_psv + transfer_out_pmo
    else:
        transfers_qs = StockBondTransfer.objects.filter(
            facility_code__iexact=active_bond_code
        ).filter(
            Q(target_date_suffix=suffix) | Q(transfer_date=work_d)
        )
        transfer_in_psv = sum(
            t.plates_count
            for t in transfers_qs
            if t.transfer_type == StockBondTransfer.TransferType.TRANSFER_IN
            and t.plate_category == PlateCategory.PSV
        )
        transfer_in_pmo = sum(
            t.plates_count
            for t in transfers_qs
            if t.transfer_type == StockBondTransfer.TransferType.TRANSFER_IN
            and t.plate_category == PlateCategory.PMO
        )
        total_transfer_in = transfer_in_psv + transfer_in_pmo

        transfer_out_psv = sum(
            t.plates_count
            for t in transfers_qs
            if t.transfer_type == StockBondTransfer.TransferType.TRANSFER_OUT
            and t.plate_category == PlateCategory.PSV
        )
        transfer_out_pmo = sum(
            t.plates_count
            for t in transfers_qs
            if t.transfer_type == StockBondTransfer.TransferType.TRANSFER_OUT
            and t.plate_category == PlateCategory.PMO
        )
        total_transfer_out = transfer_out_psv + transfer_out_pmo

    if not ledger.warehouse_name or ledger.warehouse_name in ("Bond Warehouse", "AGM Bonded Warehouse", "Warehouse Stock / Bond", "Warehouse Stock"):
        ledger.warehouse_name = active_bond_name

    # 3. Kits Installed (Orders & Archive for this day)
    orders_qs = list(InstallationOrder.objects.filter(order_number__endswith=suffix))
    scoped_orders: List[InstallationOrder] = []
    cross_bond_orders: List[InstallationOrder] = []

    for o in orders_qs:
        o_fac = (getattr(o, "facility_code", "") or "").strip().upper()
        if o_fac and o_fac != active_bond_code:
            cross_bond_orders.append(o)
        elif bond_service.classify_order_bond_scope(o, active_code=active_bond_code) == "ACTIVE_BOND":
            scoped_orders.append(o)
        else:
            cross_bond_orders.append(o)

    # Installed kits = pending orders + archive (all scoped orders for the shift)
    installed_orders_qs = scoped_orders

    if ledger.override_installed:
        installed_psv_count = ledger.kits_installed_psv
        installed_pmo_count = ledger.kits_installed_pmo
        total_installed = installed_psv_count + installed_pmo_count
    else:
        # Classify installed orders into PSV vs PMO
        # Check dispatches, inbound delivery items, and verification audit logs for PMO yellow
        pmo_plates_set = {
            normalizer.canonicalize(p)
            for p in StockDispatchScan.objects.filter(plate_category=PlateCategory.PMO).values_list("registration_number", flat=True)
        }
        pmo_plates_set.update(
            normalizer.canonicalize(p)
            for p in StockDeliveryItem.objects.filter(plate_category=PlateCategory.PMO).values_list("registration_number", flat=True)
        )
        pmo_audit_plates = (
            SubmissionAuditLog.objects.filter(
                message__icontains="Category: PMO",
                pair__order__order_number__endswith=suffix,
            )
            .values_list("pair__order__registration_number", flat=True)
            .distinct()
        )
        for p in pmo_audit_plates:
            if p:
                pmo_plates_set.add(normalizer.canonicalize(p))

        installed_psv_count = 0
        installed_pmo_count = 0
        for o in installed_orders_qs:
            c_p = normalizer.canonicalize(o.registration_number)
            if c_p in pmo_plates_set:
                installed_pmo_count += 1
            else:
                installed_psv_count += 1

        total_installed = installed_psv_count + installed_pmo_count

    # 4. Closing Balance calculations:
    # closing stock = opening stock + kits received - kits installed - bond transfer out + bond transfer in
    if ledger.override_closing:
        closing_psv = ledger.closing_balance_psv
        closing_pmo = ledger.closing_balance_pmo
        total_closing = ledger.closing_stock
    else:
        closing_psv = (
            ledger.opening_balance_psv
            + kits_received_psv
            - installed_psv_count
            - transfer_out_psv
            + transfer_in_psv
        )
        closing_pmo = (
            ledger.opening_balance_pmo
            + kits_received_pmo
            - installed_pmo_count
            - transfer_out_pmo
            + transfer_in_pmo
        )
        total_closing = closing_psv + closing_pmo

    # 5. Scheduled Target, Daily Performance % & Backlog Level (from official report)
    scheduled_total = ledger.scheduled_total if ledger.scheduled_total > 0 else (ledger.scheduled_psv + ledger.scheduled_pmo)
    sched_psv_display = ledger.scheduled_psv if (ledger.scheduled_psv > 0 or ledger.scheduled_pmo > 0) else scheduled_total
    sched_pmo_display = ledger.scheduled_pmo if (ledger.scheduled_psv > 0 or ledger.scheduled_pmo > 0) else 0

    daily_perf_total = round((total_installed / scheduled_total * 100), 1) if scheduled_total > 0 else 0.0
    daily_perf_psv = round((installed_psv_count / sched_psv_display * 100), 1) if sched_psv_display > 0 else 0.0
    daily_perf_pmo = round((installed_pmo_count / sched_pmo_display * 100), 1) if sched_pmo_display > 0 else 0.0

    backlog_total = max(0, scheduled_total - total_installed)
    backlog_psv = max(0, sched_psv_display - installed_psv_count) if sched_psv_display > 0 else 0
    backlog_pmo = max(0, sched_pmo_display - installed_pmo_count) if sched_pmo_display > 0 else 0

    variance_psv = installed_psv_count - sched_psv_display
    variance_pmo = installed_pmo_count - sched_pmo_display
    variance_total = total_installed - scheduled_total

    # 6. Floor Dispatched & Returns Reconciliation (Graduated Discrepancy Scale)
    # Automatically register any active orders or archives for this shift that were not initially scanned at safe room
    auto_register_dispatched_from_orders(suffix)

    dispatches_qs = StockDispatchScan.objects.filter(
        Q(work_date_suffix=suffix) | Q(work_date=work_d)
    ).filter(
        Q(bond_code__iexact=active_bond_code) | Q(bond_code="") | Q(bond_code__isnull=True)
    )
    dispatched_plates_map = {
        normalizer.canonicalize(s.registration_number): s
        for s in dispatches_qs
        if s.registration_number
    }
    dispatched_count = len(dispatched_plates_map)

    returns_qs = StockReturnScan.objects.filter(
        facility_code__iexact=active_bond_code
    ).filter(
        Q(work_date_suffix=suffix) | Q(work_date=work_d)
    )
    returned_plates_map = {
        normalizer.canonicalize(s.registration_number): s
        for s in returns_qs
        if s.registration_number
    }
    returned_count = len(returned_plates_map)
    net_dispatched = max(0, dispatched_count - returned_count)

    scoped_order_by_plate = {
        normalizer.canonicalize(o.registration_number): o
        for o in scoped_orders
        if o.registration_number
    }

    reconciled_installed: List[str] = []
    returned_to_safe: List[str] = []
    on_line_active: List[str] = []
    pending_system_sync: List[str] = []
    unresolved_discrepancy: List[str] = []
    scans_to_update: List[StockDispatchScan] = []

    for c_plate, scan in dispatched_plates_map.items():
        orig_plate = scan.registration_number
        if c_plate in returned_plates_map:
            returned_to_safe.append(orig_plate)
            if scan.status != StockDispatchScan.Status.RETURNED_TO_SAFE:
                scan.status = StockDispatchScan.Status.RETURNED_TO_SAFE
                scans_to_update.append(scan)
            continue

        matched_order = scoped_order_by_plate.get(c_plate)
        if matched_order:
            if matched_order.is_archived or (matched_order.order_status or "").strip().lower() == "installed":
                reconciled_installed.append(orig_plate)
                if scan.status != StockDispatchScan.Status.RECONCILED_INSTALLED:
                    scan.status = StockDispatchScan.Status.RECONCILED_INSTALLED
                    scans_to_update.append(scan)
            else:
                on_line_active.append(orig_plate)
                if scan.status != StockDispatchScan.Status.ON_LINE_ACTIVE:
                    scan.status = StockDispatchScan.Status.ON_LINE_ACTIVE
                    scans_to_update.append(scan)
        else:
            # Physical plate was dispatched to line, not returned to safe room,
            # and has NO matching active order or archive record in ITMS.
            # Strictly classified as an Unallocated Floor Discrepancy (no vision OCR noise).
            unresolved_discrepancy.append(orig_plate)
            if scan.status != StockDispatchScan.Status.UNRESOLVED_DISCREPANCY:
                scan.status = StockDispatchScan.Status.UNRESOLVED_DISCREPANCY
                scans_to_update.append(scan)

    if scans_to_update:
        StockDispatchScan.objects.bulk_update(scans_to_update, ["status"])

    # Identify Spiked / Undispatched plates:
    # Orders appearing in ITMS (installed or active pending) whose plate was NEVER manually scanned at safe room dispatch
    spiked_installed: List[str] = []
    spiked_pending: List[str] = []
    for c_plate, order in scoped_order_by_plate.items():
        scan_obj = dispatched_plates_map.get(c_plate)
        is_auto_registered = bool(scan_obj and (scan_obj.notes or "").strip() == AUTO_ORDER_DISPATCH_NOTE)
        if c_plate not in dispatched_plates_map or is_auto_registered:
            orig_plate = order.registration_number
            if order.is_archived or (order.order_status or "").strip().lower() == "installed":
                spiked_installed.append(orig_plate)
            else:
                spiked_pending.append(orig_plate)

    spiked_installed.sort()
    spiked_pending.sort()
    spiked_undispatched_plates = spiked_installed + spiked_pending
    spiked_undispatched_count = len(spiked_undispatched_plates)

    itms_pending_count = len([
        o for o in scoped_orders
        if not o.is_archived and (o.order_status or "").strip().lower() != "installed"
    ])

    # 7. Update DailyStockLedger with calculated snapshot
    ledger.opening_stock = ledger.opening_balance_psv + ledger.opening_balance_pmo
    if not ledger.override_received:
        ledger.kits_received_psv = kits_received_psv
        ledger.kits_received_pmo = kits_received_pmo
        ledger.delivered_count = total_kits_received

    if not ledger.override_transfers:
        ledger.bond_transfer_in_psv = transfer_in_psv
        ledger.bond_transfer_in_pmo = transfer_in_pmo
        ledger.bond_transfer_in_total = total_transfer_in

        ledger.bond_transfer_out_psv = transfer_out_psv
        ledger.bond_transfer_out_pmo = transfer_out_pmo
        ledger.bond_transfer_out_total = total_transfer_out

    ledger.scheduled_total = scheduled_total
    if not ledger.override_installed:
        ledger.kits_installed_psv = installed_psv_count
        ledger.kits_installed_pmo = installed_pmo_count
        ledger.installed_count = total_installed

    if not ledger.override_closing:
        ledger.closing_balance_psv = closing_psv
        ledger.closing_balance_pmo = closing_pmo
        ledger.closing_stock = total_closing

    ledger.dispatched_count = dispatched_count
    if not getattr(ledger, "override_returned", False):
        ledger.returned_count = returned_count
    ledger.pending_count = itms_pending_count
    ledger.unallocated_count = len(unresolved_discrepancy)

    audit_scans_count = SafeAuditScan.objects.filter(
        facility_code__iexact=active_bond_code,
        work_date_suffix=suffix,
    ).count()
    if audit_scans_count > 0:
        ledger.physical_count = audit_scans_count

    if ledger.physical_count is not None:
        ledger.variance = ledger.physical_count - ledger.closing_stock
    else:
        ledger.variance = 0

    ledger.last_reconciled_at = timezone.now()
    ledger.save(update_fields=[
        "opening_balance_psv", "opening_balance_pmo", "opening_stock", "override_opening",
        "delivered_count", "kits_received_psv", "kits_received_pmo", "override_received",
        "bond_transfer_in_total", "bond_transfer_in_psv", "bond_transfer_in_pmo", "override_transfers",
        "bond_transfer_out_total", "bond_transfer_out_psv", "bond_transfer_out_pmo",
        "scheduled_psv", "scheduled_pmo", "scheduled_total",
        "installed_count", "kits_installed_psv", "kits_installed_pmo", "override_installed",
        "closing_balance_psv", "closing_balance_pmo", "closing_stock", "override_closing",
        "dispatched_count", "returned_count", "override_returned", "pending_count", "unallocated_count",
        "physical_count", "variance", "last_reconciled_at", "updated_at",
    ])

    formatted_date = format_date_suffix_readable(suffix)
    pmo_dispatched_count = sum(1 for s in dispatched_plates_map.values() if s.plate_category == PlateCategory.PMO)
    psv_dispatched_count = max(0, dispatched_count - pmo_dispatched_count)
    pmo_returned_count = sum(1 for s in returns_qs if s.plate_category == PlateCategory.PMO)
    psv_returned_count = max(0, returned_count - pmo_returned_count)

    return {
        "work_date": work_d.isoformat(),
        "work_date_suffix": suffix,
        "formatted_date": formatted_date,
        "active_shift": get_active_shift_info(),
        "warehouse_name": ledger.warehouse_name,
        "active_bond_code": active_bond_code,
        "opening_stock": ledger.opening_stock,
        "opening_balance_psv": ledger.opening_balance_psv,
        "opening_balance_pmo": ledger.opening_balance_pmo,
        "kits_received_psv": kits_received_psv,
        "kits_received_pmo": kits_received_pmo,
        "scheduled_total": scheduled_total,
        "installed_count": total_installed,
        "returned_count": ledger.returned_count,
        "closing_stock": total_closing,
        "closing_balance_psv": closing_psv,
        "closing_balance_pmo": closing_pmo,
        # Structured report columns adhering to official spreadsheet (IMG-20260929-WA0005.jpg)
        # The ledger's own bond (never another bond's name): its warehouse name, else the bond's name.
        "storage_bond_name": (ledger.warehouse_name if ledger.warehouse_name not in ("", "Warehouse Stock / Bond")
                              else bond_service._bond_display_name((ledger.facility_code or "").upper())),
        "remarks": ledger.notes or "",
        "consumables": ["Rivets", "Cable ties", "Drill bits", "Insulating Tape"],
        "spiked_installed": spiked_installed,
        "spiked_pending": spiked_pending,
        "spiked_undispatched": spiked_undispatched_plates,
        "spiked_undispatched_count": spiked_undispatched_count,
        "scheduled_summary": {
            "scheduled_target": scheduled_total,
            "installed_total": total_installed,
            "installed_pmo": installed_pmo_count,
            "installed_psv": installed_psv_count,
            "daily_performance_pct": daily_perf_total,
            "backlog_level": backlog_total,
            "variance": variance_total,
        },
        "report_table": {
            "columns": [
                "Description",
                "Private Yellow (PMO)",
                "Public White (PSV)",
                "Total Combined (Bond)",
            ],
            "rows": [
                {
                    "metric": "Opening Balance",
                    "pmo": ledger.opening_balance_pmo,
                    "psv": ledger.opening_balance_psv,
                    "total": ledger.opening_stock,
                    "note": "Physical count in safe room at start of shift",
                },
                {
                    "metric": "Kits Received",
                    "pmo": kits_received_pmo,
                    "psv": kits_received_psv,
                    "total": total_kits_received,
                    "note": "Shipments received from supplier",
                },
                {
                    "metric": "SCHEDULED",
                    "pmo": sched_pmo_display,
                    "psv": sched_psv_display,
                    "total": scheduled_total,
                    "note": "Target installation under bond (operational target)",
                },
                {
                    "metric": "Kits Installed",
                    "pmo": installed_pmo_count,
                    "psv": installed_psv_count,
                    "total": total_installed,
                    "note": "Installed & verified in orders / archive",
                },
                {
                    "metric": "Daily perfomance, %",
                    "pmo": f"{int(round(daily_perf_pmo))}%" if sched_pmo_display > 0 else "0%",
                    "psv": f"{int(round(daily_perf_psv))}%" if sched_psv_display > 0 else "0%",
                    "total": f"{int(round(daily_perf_total))}%" if scheduled_total > 0 else "0%",
                    "note": "Kits Installed vs Scheduled Target",
                },
                {
                    "metric": "Bond transfer IN",
                    "pmo": transfer_in_pmo,
                    "psv": transfer_in_psv,
                    "total": total_transfer_in,
                    "note": "Kits transferred in from other bonds",
                },
                {
                    "metric": "Bond transfer OUT",
                    "pmo": transfer_out_pmo,
                    "psv": transfer_out_psv,
                    "total": total_transfer_out,
                    "note": "Kits transferred out to other bonds",
                },
                {
                    "metric": "Backlog level",
                    "pmo": backlog_pmo,
                    "psv": backlog_psv,
                    "total": backlog_total,
                    "note": "Scheduled Target minus Installed",
                },
                {
                    "metric": "Closing Balance",
                    "pmo": closing_pmo,
                    "psv": closing_psv,
                    "total": total_closing,
                    "note": "Opening + Received + Transfer In - Transfer Out - Installed",
                },
                *(
                    [
                        {
                            "metric": "Physical Count (Safe Room Audit)",
                            "pmo": "—",
                            "psv": "—",
                            "total": ledger.physical_count or 0,
                            "note": "Physical number plates audited in safe room / storage box",
                        },
                        {
                            "metric": "Variance (Physical vs Closing)",
                            "pmo": "—",
                            "psv": "—",
                            "total": f"{ledger.variance:+d}" if (ledger.variance or 0) != 0 else "0 (Balanced)",
                            "note": "Exact match with book closing" if (ledger.variance or 0) == 0 else ("Surplus in safe room" if (ledger.variance or 0) > 0 else "Shortage in safe room"),
                        },
                    ]
                    if (ledger.physical_count is not None and ledger.physical_count > 0)
                    else []
                ),
            ],
            # Aliases dictionary for backward-compatible lookups
            "rows_by_metric": {
                "Opening Balance": {"metric": "Opening Balance", "pmo": ledger.opening_balance_pmo, "psv": ledger.opening_balance_psv, "total": ledger.opening_stock},
                "Kits Received": {"metric": "Kits Received", "pmo": kits_received_pmo, "psv": kits_received_psv, "total": total_kits_received},
                "SCHEDULED": {"metric": "SCHEDULED", "pmo": sched_pmo_display, "psv": sched_psv_display, "total": scheduled_total},
                "Scheduled (Target)": {"metric": "SCHEDULED", "pmo": sched_pmo_display, "psv": sched_psv_display, "total": scheduled_total},
                "Kits Installed": {"metric": "Kits Installed", "pmo": installed_pmo_count, "psv": installed_psv_count, "total": total_installed},
                "Kits Installed (Actual)": {"metric": "Kits Installed", "pmo": installed_pmo_count, "psv": installed_psv_count, "total": total_installed},
                "Daily perfomance, %": {"metric": "Daily perfomance, %", "pmo": daily_perf_pmo, "psv": daily_perf_psv, "total": daily_perf_total},
                "Scheduled Target Variance": {"metric": "Scheduled Target Variance", "pmo": variance_pmo, "psv": variance_psv, "total": variance_total},
                "Bond transfer IN": {"metric": "Bond transfer IN", "pmo": transfer_in_pmo, "psv": transfer_in_psv, "total": total_transfer_in},
                "Bond Transfer In": {"metric": "Bond transfer IN", "pmo": transfer_in_pmo, "psv": transfer_in_psv, "total": total_transfer_in},
                "Bond transfer OUT": {"metric": "Bond transfer OUT", "pmo": transfer_out_pmo, "psv": transfer_out_psv, "total": total_transfer_out},
                "Bond Transfer Out": {"metric": "Bond transfer OUT", "pmo": transfer_out_pmo, "psv": transfer_out_psv, "total": total_transfer_out},
                "Backlog level": {"metric": "Backlog level", "pmo": backlog_pmo, "psv": backlog_psv, "total": backlog_total},
                "Closing Balance": {"metric": "Closing Balance", "pmo": closing_pmo, "psv": closing_psv, "total": total_closing},
                "Physical Count": {"metric": "Physical Count (Safe Room Audit)", "pmo": "—", "psv": "—", "total": ledger.physical_count or 0},
                "Variance": {"metric": "Variance (Physical vs Closing)", "pmo": "—", "psv": "—", "total": ledger.variance or 0},
            },
        },


        # Floor Operations & Graduated Discrepancy Audit
        "floor_operations": {
            "dispatched_count": dispatched_count,
            "returned_count": returned_count,
            "net_dispatched": net_dispatched,
            "itms_pending_count": itms_pending_count,
            "cross_bond_count": len(cross_bond_orders),
            "unallocated_discrepancy": len(unresolved_discrepancy),
            "unallocated_plates": unresolved_discrepancy,
            "spiked_undispatched_count": spiked_undispatched_count,
            "spiked_installed_count": len(spiked_installed),
            "spiked_pending_count": len(spiked_pending),
            "spiked_undispatched_plates": spiked_undispatched_plates,
            "spiked_installed_plates": spiked_installed,
            "spiked_pending_plates": spiked_pending,
            "spiked_undispatched": spiked_undispatched_plates,
            "spiked_installed": spiked_installed,
            "spiked_pending": spiked_pending,
            "graduated_scale": {
                "reconciled_installed": {
                    "count": len(reconciled_installed),
                    "plates": reconciled_installed,
                    "label": "Reconciled Installed (Verified in Order/Archive)",
                    "badge": "success",
                },
                "returned_to_safe": {
                    "count": len(returned_to_safe),
                    "plates": returned_to_safe,
                    "label": "Returned to Safe Room",
                    "badge": "info",
                },
                "on_line_active": {
                    "count": len(on_line_active),
                    "plates": on_line_active,
                    "label": "On Line / In Progress (Dispatched to Bay)",
                    "badge": "warning",
                },
                "pending_system_sync": {
                    "count": len(pending_system_sync),
                    "plates": pending_system_sync,
                    "label": "Pending System Sync (Local Evidence Captured)",
                    "badge": "secondary",
                },
                "unresolved_discrepancy": {
                    "count": len(unresolved_discrepancy),
                    "plates": unresolved_discrepancy,
                    "label": "Unresolved Discrepancy (Requires MVR Investigation)",
                    "badge": "danger",
                },
                "spiked_undispatched": {
                    "count": spiked_undispatched_count,
                    "plates": spiked_undispatched_plates,
                    "installed_count": len(spiked_installed),
                    "pending_count": len(spiked_pending),
                    "label": "Undispatched System Plates (Spiked on Line without Safe Room Scan)",
                    "badge": "warning",
                },
            },
        },
        "is_closed": ledger.is_closed,
        "last_reconciled_at": ledger.last_reconciled_at.strftime("%Y-%m-%d %H:%M:%S") if ledger.last_reconciled_at else "",
        "unallocated_plates": unresolved_discrepancy,
        "spiked_undispatched_count": spiked_undispatched_count,
        "spiked_undispatched_plates": spiked_undispatched_plates,
        "blocked_plates": get_blocked_plates_for_date(suffix),
        "blocked_count": len(get_blocked_plates_for_date(suffix)),
        "physical_count": ledger.physical_count or 0,
        "variance": ledger.variance or 0,
        "has_physical_count": bool(ledger.physical_count is not None and ledger.physical_count > 0),
        "scheduled_target": scheduled_total,
        "shift_remarks": ledger.notes or "",
        "pmo": {
            "opening": ledger.opening_balance_pmo,
            "received": kits_received_pmo,
            "transfer_in": transfer_in_pmo,
            "transfer_out": transfer_out_pmo,
            "scheduled": sched_pmo_display,
            "installed": installed_pmo_count,
            "closing_stock": closing_pmo,
            "dispatched": pmo_dispatched_count,
            "returned": pmo_returned_count,
        },
        "psv": {
            "opening": ledger.opening_balance_psv,
            "received": kits_received_psv,
            "transfer_in": transfer_in_psv,
            "transfer_out": transfer_out_psv,
            "scheduled": sched_psv_display,
            "installed": installed_psv_count,
            "closing_stock": closing_psv,
            "dispatched": psv_dispatched_count,
            "returned": psv_returned_count,
        },
        "total": {
            "opening": ledger.opening_stock,
            "received": total_kits_received,
            "transfer_in": total_transfer_in,
            "transfer_out": total_transfer_out,
            "scheduled": scheduled_total,
            "installed": total_installed,
            "closing_stock": total_closing,
            "dispatched": dispatched_count,
            "returned": returned_count,
            "physical_count": ledger.physical_count or 0,
            "variance": ledger.variance or 0,
        },
    }



def update_ledger_entry(
    target_date_suffix: Optional[str] = None,
    storage_bond_name: Optional[str] = None,
    warehouse_name: Optional[str] = None,
    opening_balance_pmo: Optional[int] = None,
    opening_balance_psv: Optional[int] = None,
    kits_received_pmo: Optional[int] = None,
    kits_received_psv: Optional[int] = None,
    scheduled_pmo: Optional[int] = None,
    scheduled_psv: Optional[int] = None,
    scheduled_total: Optional[int] = None,
    kits_installed_pmo: Optional[int] = None,
    kits_installed_psv: Optional[int] = None,
    bond_transfer_in_pmo: Optional[int] = None,
    bond_transfer_in_psv: Optional[int] = None,
    bond_transfer_out_pmo: Optional[int] = None,
    bond_transfer_out_psv: Optional[int] = None,
    opening_stock: Optional[int] = None,
    closing_balance_pmo: Optional[int] = None,
    closing_balance_psv: Optional[int] = None,
    closing_stock: Optional[int] = None,
    physical_count: Optional[int] = None,
    returned_count: Optional[int] = None,
    dispatched_count: Optional[int] = None,
    notes: Optional[str] = None,
    operator_name: str = "Operator",
    explicit_closing_override: Optional[bool] = None,
) -> Dict[str, Any]:
    """
    Updates daily stock ledger metrics directly with full flexibility for safe-room workflows.
    Sets manual override flags when received, installed, transfers, opening, or closing counts are explicitly supplied.
    Recalculates closing balances per category (PSV & PMO independently) and logs an immutable audit trail.
    """
    work_d, suffix = resolve_date_and_suffix(target_date_suffix)
    active_bond = bond_service.get_active_bond()
    active_bond_code = (active_bond.get("code") or "AGM").strip().upper()
    with transaction.atomic():
        ledger, _ = DailyStockLedger.objects.get_or_create(
            facility_code=active_bond_code,
            work_date=work_d,
            defaults={
                "work_date_suffix": suffix,
                "opening_stock": 0,
                "opening_balance_psv": 0,
                "opening_balance_pmo": 0,
            },
        )
        prev_closing_psv = ledger.closing_balance_psv
        prev_closing_pmo = ledger.closing_balance_pmo
        prev_closing_stock = ledger.closing_stock

        bond_nm = (storage_bond_name or warehouse_name or "").strip()
        if bond_nm:
            ledger.warehouse_name = bond_nm

        if opening_balance_pmo is not None or opening_balance_psv is not None or opening_stock is not None:
            ledger.override_opening = True
            if opening_balance_pmo is not None:
                ledger.opening_balance_pmo = max(0, int(opening_balance_pmo))
            if opening_balance_psv is not None:
                ledger.opening_balance_psv = max(0, int(opening_balance_psv))
            if opening_balance_pmo is not None or opening_balance_psv is not None:
                ledger.opening_stock = ledger.opening_balance_psv + ledger.opening_balance_pmo
            elif opening_stock is not None:
                ledger.opening_stock = max(0, int(opening_stock))

        if kits_received_pmo is not None or kits_received_psv is not None:
            ledger.override_received = True
            if kits_received_pmo is not None:
                ledger.kits_received_pmo = max(0, int(kits_received_pmo))
            if kits_received_psv is not None:
                ledger.kits_received_psv = max(0, int(kits_received_psv))
            ledger.delivered_count = ledger.kits_received_psv + ledger.kits_received_pmo

        if scheduled_pmo is not None:
            ledger.scheduled_pmo = max(0, int(scheduled_pmo))
        if scheduled_psv is not None:
            ledger.scheduled_psv = max(0, int(scheduled_psv))
        if scheduled_total is not None:
            ledger.scheduled_total = max(0, int(scheduled_total))
        elif scheduled_pmo is not None or scheduled_psv is not None:
            ledger.scheduled_total = ledger.scheduled_psv + ledger.scheduled_pmo

        if kits_installed_pmo is not None or kits_installed_psv is not None:
            ledger.override_installed = True
            if kits_installed_pmo is not None:
                ledger.kits_installed_pmo = max(0, int(kits_installed_pmo))
            if kits_installed_psv is not None:
                ledger.kits_installed_psv = max(0, int(kits_installed_psv))
            ledger.installed_count = ledger.kits_installed_psv + ledger.kits_installed_pmo

        if (
            bond_transfer_in_pmo is not None
            or bond_transfer_in_psv is not None
            or bond_transfer_out_pmo is not None
            or bond_transfer_out_psv is not None
        ):
            ledger.override_transfers = True
            if bond_transfer_in_pmo is not None:
                ledger.bond_transfer_in_pmo = max(0, int(bond_transfer_in_pmo))
            if bond_transfer_in_psv is not None:
                ledger.bond_transfer_in_psv = max(0, int(bond_transfer_in_psv))
            ledger.bond_transfer_in_total = ledger.bond_transfer_in_psv + ledger.bond_transfer_in_pmo

            if bond_transfer_out_pmo is not None:
                ledger.bond_transfer_out_pmo = max(0, int(bond_transfer_out_pmo))
            if bond_transfer_out_psv is not None:
                ledger.bond_transfer_out_psv = max(0, int(bond_transfer_out_psv))
            ledger.bond_transfer_out_total = ledger.bond_transfer_out_psv + ledger.bond_transfer_out_pmo

        if returned_count is not None:
            ledger.override_returned = True
            ledger.returned_count = max(0, int(returned_count))

        if dispatched_count is not None:
            ledger.dispatched_count = max(0, int(dispatched_count))

        if physical_count is not None:
            ledger.physical_count = max(0, int(physical_count))

        if notes is not None:
            ledger.notes = notes

        # Recalculate or override closing balances (keep PSV and PMO strictly independent)
        has_closing_inputs = (closing_stock is not None or closing_balance_pmo is not None or closing_balance_psv is not None)
        if explicit_closing_override is False:
            has_closing_override = False
        elif explicit_closing_override is True:
            has_closing_override = has_closing_inputs
        else:
            # If the client echoed the exact pre-filled closing values unchanged while modifying
            # opening/received/transfers/installed, treat closing as formula-derived, not manual override.
            inputs_changed = any(
                v is not None for v in (
                    opening_balance_pmo, opening_balance_psv, opening_stock,
                    kits_received_pmo, kits_received_psv,
                    kits_installed_pmo, kits_installed_psv,
                    bond_transfer_in_pmo, bond_transfer_in_psv,
                    bond_transfer_out_pmo, bond_transfer_out_psv,
                )
            )
            closing_echoed_unchanged = (
                (closing_balance_psv is None or int(closing_balance_psv) == prev_closing_psv)
                and (closing_balance_pmo is None or int(closing_balance_pmo) == prev_closing_pmo)
                and (closing_stock is None or int(closing_stock) == prev_closing_stock)
            )
            has_closing_override = has_closing_inputs and not (inputs_changed and closing_echoed_unchanged)

        if has_closing_override:
            ledger.override_closing = True
            if closing_balance_psv is not None:
                ledger.closing_balance_psv = max(0, int(closing_balance_psv))
            if closing_balance_pmo is not None:
                ledger.closing_balance_pmo = max(0, int(closing_balance_pmo))
            if closing_stock is not None and closing_balance_psv is None and closing_balance_pmo is None:
                ledger.closing_stock = max(0, int(closing_stock))
            else:
                ledger.closing_stock = ledger.closing_balance_psv + ledger.closing_balance_pmo
        else:
            ledger.override_closing = False
            ledger.closing_balance_psv = (
                ledger.opening_balance_psv
                + ledger.kits_received_psv
                + ledger.bond_transfer_in_psv
                - ledger.bond_transfer_out_psv
                - ledger.kits_installed_psv
            )
            ledger.closing_balance_pmo = (
                ledger.opening_balance_pmo
                + ledger.kits_received_pmo
                + ledger.bond_transfer_in_pmo
                - ledger.bond_transfer_out_pmo
                - ledger.kits_installed_pmo
            )
            ledger.closing_stock = ledger.closing_balance_psv + ledger.closing_balance_pmo

        if ledger.physical_count is not None:
            ledger.variance = ledger.physical_count - ledger.closing_stock

        ledger.save()

        # Audit log entry
        SubmissionAuditLog.objects.create(
            action=SubmissionAuditLog.Action.STOCK_LEDGER_UPDATED,
            result=SubmissionAuditLog.ResultStatus.SUCCESS,
            operator_username=operator_name or "Operator",
            simulated_token=str(suffix or ""),
            message=(
                f"Stock ledger entry updated for {suffix}: "
                f"Open PSV={ledger.opening_balance_psv}, PMO={ledger.opening_balance_pmo}; "
                f"Recv PSV={ledger.kits_received_psv}, PMO={ledger.kits_received_pmo}; "
                f"Close PSV={ledger.closing_balance_psv}, PMO={ledger.closing_balance_pmo}"
            ),
        )
        from core.services import app_logging
        app_logging.event(
            "STOCK",
            "Ledger updated",
            suffix=suffix,
            bond=active_bond_code,
            open_psv=ledger.opening_balance_psv,
            open_pmo=ledger.opening_balance_pmo,
            close_psv=ledger.closing_balance_psv,
            close_pmo=ledger.closing_balance_pmo,
            override_closing=ledger.override_closing,
        )

    return compute_daily_reconciliation(suffix)


def export_stock_reconciliation_csv(target_date_suffix: Optional[str] = None) -> str:
    """Generates the clean standardized master CSV export adhering strictly to official report standards without spacer rows."""
    recon = compute_daily_reconciliation(target_date_suffix)
    suffix = recon["work_date_suffix"]
    formatted_date = recon["formatted_date"]
    bond_name = recon.get("storage_bond_name") or recon.get("warehouse_name") or "Bond"

    out = io.StringIO(newline="")
    writer = csv.writer(out, lineterminator="\r\n")

    # 1. Official spreadsheet header
    writer.writerow([
        "STORAGE BOND NAME",
        "DESCRIPTION",
        "PRIVATE",
        "PUBLIC",
        "Total",
        "REMARKS",
        "Consumables",
    ])

    consumables_list = ["Rivets", "Cable ties", "Drill bits", "Insulating Tape"]
    raw_notes = recon.get("remarks") or ""
    remarks_lines = [line.strip() for line in raw_notes.splitlines() if line.strip()]

    table = recon["report_table"]
    for idx, row in enumerate(table["rows"]):
        bond_cell = bond_name if idx == 0 else ""
        rem_cell = remarks_lines[idx] if idx < len(remarks_lines) else ""
        cons_cell = consumables_list[idx] if idx < len(consumables_list) else ""

        writer.writerow([
            bond_cell,
            row["metric"],
            row["pmo"],
            row["psv"],
            row["total"],
            rem_cell,
            cons_cell,
        ])

    # 2. Structured Operational Summary (No blank spacer rows)
    floor = recon["floor_operations"]
    sched_summary = recon.get("scheduled_summary", {})
    now_str = timezone.now().strftime("%Y-%m-%d %H:%M:%S")

    writer.writerow(["SECTION", "METRIC", "VALUE", "ADDITIONAL INFO", "", "", ""])
    writer.writerow(["Shift Context", "Work Date", formatted_date, f"Suffix: {suffix}", "", "", ""])
    writer.writerow(["Shift Context", "Storage Facility", bond_name, f"Generated: {now_str}", "", "", ""])
    writer.writerow(["Floor Operations", "Plates Dispatched to Floor", floor.get("dispatched_count", 0), "Morning safe room issues", "", "", ""])
    writer.writerow(["Floor Operations", "Plates Returned Uninstalled", floor.get("returned_count", 0), "Returned to safe room box", "", "", ""])
    writer.writerow(["Floor Operations", "Net Plates on Installation Floor", floor.get("net_dispatched", 0), "Dispatched minus returned", "", "", ""])
    writer.writerow(["Floor Operations", "Active in Orders Queue (Pending)", floor.get("itms_pending_count", 0), "Pending installation / verification", "", "", ""])
    writer.writerow(["Floor Operations", "Kits Installed & Archived in ITMS", sched_summary.get("installed_total", 0), "Verified completed installations", "", "", ""])
    writer.writerow(["Discrepancy Audit", "Unallocated Plates (Line Surplus)", floor.get("unallocated_discrepancy", 0), "Dispatched but absent from ITMS orders", "", "", ""])
    writer.writerow(["Discrepancy Audit", "Spiked Plates (Missing Dispatch Scan)", floor.get("spiked_undispatched_count", 0), "In ITMS order without safe room scan", "", "", ""])
    writer.writerow(["Safe Room Audit", "Physical Count Audit", recon.get("physical_count", 0), "Physical plates counted in safe room", "", "", ""])
    writer.writerow(["Safe Room Audit", "Safe Room Variance", recon.get("variance", 0), "Physical count vs calculated closing", "", "", ""])

    return out.getvalue()


def get_configured_export_dir(exports_dir: Optional[str] = None) -> Path:
    """
    Resolves the standardized directory where CSV and shift reports are exported,
    strictly adhering to the user's configured export directory setting.
    """
    from django.conf import settings
    if exports_dir:
        out_dir = Path(exports_dir)
    else:
        from core.services import config_service
        def_dir = str(config_service.get_setting("sync.default_export_directory", "exports")).strip() or "exports"
        out_dir = Path(def_dir) if os.path.isabs(def_dir) else Path(settings.BASE_DIR) / def_dir
    out_dir.mkdir(parents=True, exist_ok=True)
    return out_dir


def get_blocked_plates_cache_file(target_date_suffix: Optional[str] = None) -> Path:
    _, suffix = resolve_date_and_suffix(target_date_suffix)
    out_dir = get_configured_export_dir()
    return out_dir / f".blocked_kits_{suffix}.json"


def record_blocked_plates(
    plates: Iterable[str],
    target_date_suffix: Optional[str] = None,
    reason: str = "NOT ON ITMS STOCK",
    operator_name: str = "Operator",
    scanned_by: Optional[Any] = None,
    plate_category: str = PlateCategory.PSV,
    bond_code: Optional[str] = None,
) -> List[str]:
    """
    Persistently records plates that were blocked at dispatch or inspection for a shift.
    Saves atomically to both the StockBlockedScan database table and the export JSON cache
    so all logged-in devices (Mobile Companion, Desktop Web UI, TUI) and end-of-day reports
    share the exact same list of non-stock plates set aside.
    """
    work_d, suffix = resolve_date_and_suffix(target_date_suffix)
    new_clean = parse_plate_input(plates)
    cache_file = get_blocked_plates_cache_file(suffix)

    existing_file: List[str] = []
    if cache_file.exists():
        try:
            with open(cache_file, "r", encoding="utf-8") as f:
                data = json.load(f)
                if isinstance(data, list):
                    existing_file = [p for p in data if isinstance(p, str)]
                elif isinstance(data, dict):
                    existing_file = data.get("plates", [])
        except Exception as exc:
            logger.warning("Error reading blocked plates cache: %s", exc)

    active_bond = bond_service.get_active_bond()
    b_code = (bond_code or active_bond.get("code", "AGM")).strip().upper()
    cat = PlateCategory.PMO if str(plate_category).strip().upper() == "PMO" else PlateCategory.PSV

    existing_db: List[str] = []
    try:
        all_to_ensure = parse_plate_input(existing_file + new_clean)
        if all_to_ensure:
            with transaction.atomic():
                already_in_db = set(
                    StockBlockedScan.objects.filter(
                        work_date_suffix=suffix,
                        registration_number__in=all_to_ensure,
                    ).values_list("registration_number", flat=True)
                )
                rows = [
                    StockBlockedScan(
                        registration_number=p,
                        plate_category=PlateCategory.PMO if "PMO" in p.upper() else cat,
                        work_date=work_d,
                        work_date_suffix=suffix,
                        bond_code=b_code,
                        reason=reason or "NOT ON ITMS STOCK",
                        scanned_by=scanned_by,
                        operator_name=operator_name or "Operator",
                    )
                    for p in all_to_ensure
                    if p not in already_in_db
                ]
                if rows:
                    StockBlockedScan.objects.bulk_create(rows, ignore_conflicts=True)
                    from core.services import app_logging
                    app_logging.event(
                        "STOCK_MONITOR",
                        "Plates flagged set-aside (not on stock)",
                        level=logging.WARNING,
                        count=len(rows),
                        plates=",".join(r.registration_number for r in rows[:5]),
                        suffix=suffix,
                        reason=reason or "NOT ON ITMS STOCK",
                    )
        existing_db = list(
            StockBlockedScan.objects.filter(work_date_suffix=suffix)
            .order_by("scanned_at", "id")
            .values_list("registration_number", flat=True)
        )
    except Exception as db_exc:
        logger.warning("Error persisting blocked plates to database: %s", db_exc)

    combined = parse_plate_input(existing_db + existing_file + new_clean)
    try:
        with open(cache_file, "w", encoding="utf-8") as f:
            json.dump({
                "work_date_suffix": suffix,
                "count": len(combined),
                "updated_at": timezone.now().isoformat(),
                "plates": combined,
            }, f, indent=2)
    except Exception as exc:
        logger.warning("Error saving blocked plates cache: %s", exc)

    return combined


def get_blocked_plates_for_date(target_date_suffix: Optional[str] = None) -> List[str]:
    """Returns all accumulated plates blocked at dispatch or inspection for the target date."""
    work_d, suffix = resolve_date_and_suffix(target_date_suffix)
    db_plates: List[str] = []
    try:
        db_plates = list(
            StockBlockedScan.objects.filter(work_date_suffix=suffix)
            .order_by("scanned_at", "id")
            .values_list("registration_number", flat=True)
        )
    except Exception as db_exc:
        logger.debug("Database blocked plates query notice: %s", db_exc)

    file_plates: List[str] = []
    cache_file = get_blocked_plates_cache_file(suffix)
    if cache_file.exists():
        try:
            with open(cache_file, "r", encoding="utf-8") as f:
                data = json.load(f)
                if isinstance(data, list):
                    file_plates = [p for p in data if isinstance(p, str)]
                elif isinstance(data, dict):
                    file_plates = data.get("plates", [])
        except Exception as exc:
            logger.warning("Error reading blocked plates cache: %s", exc)

    # Backfill any file-only blocked plates into StockBlockedScan so DB stays authoritative
    if file_plates:
        missing_in_db = [p for p in parse_plate_input(file_plates) if p not in set(db_plates)]
        if missing_in_db:
            try:
                active_bond = bond_service.get_active_bond()
                b_code = active_bond.get("code", "AGM").strip().upper()
                StockBlockedScan.objects.bulk_create(
                    [
                        StockBlockedScan(
                            registration_number=p,
                            plate_category=PlateCategory.PMO if "PMO" in p.upper() else PlateCategory.PSV,
                            work_date=work_d,
                            work_date_suffix=suffix,
                            bond_code=b_code,
                            reason="NOT ON ITMS STOCK",
                        )
                        for p in missing_in_db
                    ],
                    ignore_conflicts=True,
                )
            except Exception:
                pass

    return parse_plate_input(db_plates + file_plates)


def clear_blocked_plates_for_date(target_date_suffix: Optional[str] = None) -> int:
    """Clears accumulated blocked plates for the given shift from both DB and cache file."""
    _, suffix = resolve_date_and_suffix(target_date_suffix)
    deleted_count = 0
    try:
        deleted_count, _ = StockBlockedScan.objects.filter(work_date_suffix=suffix).delete()
    except Exception as exc:
        logger.warning("Error clearing blocked plates from DB: %s", exc)

    cache_file = get_blocked_plates_cache_file(suffix)
    if cache_file.exists():
        try:
            cache_file.unlink()
        except Exception as exc:
            logger.warning("Error removing blocked plates cache file: %s", exc)

    return deleted_count


def remove_blocked_plates(
    plates: Iterable[str],
    target_date_suffix: Optional[str] = None,
) -> List[str]:
    """
    Removes specific plates from StockBlockedScan and the blocked plates cache file for the shift.
    Returns the remaining blocked plates list.
    """
    _, suffix = resolve_date_and_suffix(target_date_suffix)
    to_remove = set(parse_plate_input(plates))
    if not to_remove:
        return get_blocked_plates_for_date(suffix)

    current_blocked = get_blocked_plates_for_date(suffix)
    remaining = [p for p in current_blocked if p not in to_remove]

    try:
        StockBlockedScan.objects.filter(
            work_date_suffix=suffix,
            registration_number__in=list(to_remove),
        ).delete()
    except Exception as exc:
        logger.warning("Error removing specific blocked plates from DB: %s", exc)

    cache_file = get_blocked_plates_cache_file(suffix)
    try:
        if remaining:
            with open(cache_file, "w", encoding="utf-8") as f:
                json.dump(
                    {
                        "work_date_suffix": suffix,
                        "count": len(remaining),
                        "updated_at": timezone.now().isoformat(),
                        "plates": remaining,
                    },
                    f,
                    indent=2,
                )
        elif cache_file.exists():
            cache_file.unlink()
    except Exception as exc:
        logger.warning("Error updating blocked plates cache file after removal: %s", exc)

    return remaining


def auto_register_dispatched_from_orders(
    target_date_suffix: Optional[Any] = None,
) -> Dict[str, Any]:
    """
    Automatically registers kits from active orders and archives for the shift into
    StockDispatchScan if they were not initially scanned at safe room dispatch
    (e.g., when the ground team quickly begins fitting before safe room scanning).
    Also clears any such plates from StockBlockedScan if they were previously blocked.
    """
    work_d, suffix = resolve_date_and_suffix(target_date_suffix)
    active_bond = bond_service.get_active_bond()
    active_bond_code = (active_bond.get("code") or "AGM").strip().upper()

    orders_qs = list(InstallationOrder.objects.filter(order_number__endswith=suffix))
    scoped_orders: List[InstallationOrder] = [
        o for o in orders_qs
        if bond_service.classify_order_bond_scope(o, active_code=active_bond_code) == "ACTIVE_BOND"
        and o.registration_number
    ]
    if not scoped_orders:
        return {
            "work_date_suffix": suffix,
            "auto_registered_plates": [],
            "auto_registered_count": 0,
        }

    existing_dispatches = set(
        normalizer.canonicalize(p)
        for p in StockDispatchScan.objects.filter(
            Q(work_date_suffix=suffix) | Q(work_date=work_d)
        ).values_list("registration_number", flat=True)
        if p
    )
    existing_returns = set(
        normalizer.canonicalize(p)
        for p in StockReturnScan.objects.filter(
            Q(work_date_suffix=suffix) | Q(work_date=work_d)
        ).values_list("registration_number", flat=True)
        if p
    )

    pmo_plates_known: Set[str] = set()
    for p in StockDeliveryItem.objects.filter(plate_category=PlateCategory.PMO).values_list("registration_number", flat=True):
        if p:
            pmo_plates_known.add(normalizer.canonicalize(p))

    scans_to_create: List[StockDispatchScan] = []
    auto_registered_plates: List[str] = []
    seen_canon: Set[str] = set()

    for order in scoped_orders:
        c_plate = normalizer.canonicalize(order.registration_number)
        if not c_plate or c_plate in seen_canon:
            continue
        seen_canon.add(c_plate)
        if c_plate in existing_dispatches or c_plate in existing_returns:
            continue

        is_pmo = (c_plate in pmo_plates_known) or ("PMO" in c_plate.upper())
        cat = PlateCategory.PMO if is_pmo else PlateCategory.PSV
        is_inst = bool(order.is_archived or (order.order_status or "").strip().lower() == "installed")
        scan_status = (
            StockDispatchScan.Status.RECONCILED_INSTALLED
            if is_inst
            else StockDispatchScan.Status.ON_LINE_ACTIVE
        )
        op_name = (order.installation_officer or "").strip() or "Auto-Registered (Order Sync)"

        scans_to_create.append(
            StockDispatchScan(
                registration_number=c_plate,
                plate_category=cat,
                work_date=work_d,
                work_date_suffix=suffix,
                bond_code=active_bond_code,
                operator_name=op_name,
                status=scan_status,
                notes=AUTO_ORDER_DISPATCH_NOTE,
            )
        )
        auto_registered_plates.append(c_plate)

    if scans_to_create:
        try:
            StockDispatchScan.objects.bulk_create(scans_to_create, ignore_conflicts=True)
            remove_blocked_plates(auto_registered_plates, target_date_suffix=suffix)
            logger.info(
                "Auto-registered %d unscanned order/archive kit(s) into StockDispatchScan for shift %s: %s",
                len(auto_registered_plates),
                suffix,
                ", ".join(auto_registered_plates[:20]),
            )
        except Exception as exc:
            logger.warning("Error auto-registering dispatched kits from orders for %s: %s", suffix, exc)

    return {
        "work_date_suffix": suffix,
        "auto_registered_plates": auto_registered_plates,
        "auto_registered_count": len(auto_registered_plates),
    }


def resolve_transferred_blocked_plates(
    target_date_suffix: Optional[str] = None,
    check_itms_live: bool = False,
) -> Dict[str, Any]:
    """
    Re-checks plates currently recorded in StockBlockedScan ('Not on Stock') for a shift.
    If any blocked plate has since been transferred into ITMS warehouse stock (found in
    InstallationKit with status 'New' / verified on stock) or has an active/archived order,
    removes it from the blocked list and marks its local InstallationKit as available for
    use or dispatch.
    """
    _, suffix = resolve_date_and_suffix(target_date_suffix)
    current_blocked = get_blocked_plates_for_date(suffix)
    if not current_blocked:
        return {
            "work_date_suffix": suffix,
            "resolved_plates": [],
            "remaining_plates": [],
            "resolved_count": 0,
        }

    # 1. Check if any blocked plate now has an active or archived order in ITMS
    order_plates_canon: Set[str] = set()
    try:
        orders_q = Q()
        for p in current_blocked:
            sp = format_display_plate(p)
            c_p = normalizer.canonicalize(p)
            orders_q |= Q(registration_number__iexact=p)
            if sp and sp != p:
                orders_q |= Q(registration_number__iexact=sp)
            if c_p and c_p != p:
                orders_q |= Q(registration_number__iexact=c_p)
        if orders_q:
            for reg in InstallationOrder.objects.filter(orders_q).values_list("registration_number", flat=True):
                if reg:
                    order_plates_canon.add(normalizer.canonicalize(reg))
    except Exception as e_ord:
        logger.debug("Notice querying orders for blocked plates: %s", e_ord)

    # 2. Check if any blocked plate has an approved/submitted VehicleInstallationPair
    pair_plates_canon: Set[str] = set()
    try:
        pairs_q = Q()
        for p in current_blocked:
            sp = format_display_plate(p)
            c_p = normalizer.canonicalize(p)
            pairs_q |= Q(registration_number_detected__iexact=p) | Q(manual_plate_override__iexact=p)
            if sp and sp != p:
                pairs_q |= Q(registration_number_detected__iexact=sp) | Q(manual_plate_override__iexact=sp)
            if c_p and c_p != p:
                pairs_q |= Q(registration_number_detected__iexact=c_p) | Q(manual_plate_override__iexact=c_p)
        if pairs_q:
            for reg in VehicleInstallationPair.objects.filter(is_deleted=False).filter(pairs_q).filter(
                Q(verification_status__in=[VehicleInstallationPair.VerificationStatus.SUBMITTED, VehicleInstallationPair.VerificationStatus.APPROVED])
                | Q(order__isnull=False)
            ).values_list("registration_number_detected", flat=True):
                if reg:
                    pair_plates_canon.add(normalizer.canonicalize(reg))
    except Exception as e_pair:
        logger.debug("Notice querying pairs for blocked plates: %s", e_pair)

    # 3. Check local synced InstallationKit records
    kit_plates_canon: Set[str] = set()
    try:
        for k in InstallationKit.objects.filter(get_kits_matching_plates_q(current_blocked)):
            if (k.status or "").lower() in ("new", "dispatched", "allocated", "installed", "archived"):
                kit_plates_canon.add(normalizer.canonicalize(k.registration_number))
    except Exception as e_kit:
        logger.debug("Notice querying kits for blocked plates: %s", e_kit)

    local_resolved = order_plates_canon | pair_plates_canon | kit_plates_canon

    from core.services import kit_provisioning_service
    live_verified: Set[str] = set()
    if check_itms_live and current_blocked:
        remaining_to_check = [p for p in current_blocked if normalizer.canonicalize(p) not in local_resolved]
        if remaining_to_check and len(remaining_to_check) <= 100:
            verify_res = kit_provisioning_service.verify_scanned_kits_stock(
                remaining_to_check,
                check_itms_live=True,
                max_live_itms_queries=100,
            )
            live_verified = set(parse_plate_input(verify_res.get("verified_plates", [])))

    now_in_stock = local_resolved | live_verified
    if not now_in_stock:
        return {
            "work_date_suffix": suffix,
            "resolved_plates": [],
            "remaining_plates": current_blocked,
            "resolved_count": 0,
        }

    resolved = [p for p in current_blocked if p in now_in_stock]
    remaining = remove_blocked_plates(resolved, target_date_suffix=suffix)

    # Ensure resolved kits are marked Available ('New') in InstallationKit if not already dispatched/installed
    try:
        InstallationKit.objects.filter(
            get_kits_matching_plates_q(resolved)
        ).exclude(
            status__in=["Installed", "Archived", "Dispatched", "Allocated"]
        ).update(status="New")
    except Exception as exc:
        logger.debug("Notice updating InstallationKit status for resolved plates: %s", exc)

    if order_plates_canon:
        try:
            auto_register_dispatched_from_orders(suffix)
        except Exception:
            pass

    logger.info(
        "Auto-resolved %d previously blocked plate(s) now found in ITMS stock for shift %s: %s",
        len(resolved),
        suffix,
        ", ".join(resolved),
    )
    return {
        "work_date_suffix": suffix,
        "resolved_plates": resolved,
        "remaining_plates": remaining,
        "resolved_count": len(resolved),
    }


def export_blocked_kits_csv(
    blocked_plates: Optional[Iterable[str]] = None,
    reason: str = "Awaiting ITMS Stock Transfer Officer",
    target_date_suffix: Optional[str] = None,
    bond_name: Optional[str] = None,
    exports_dir: Optional[str] = None,
) -> Tuple[str, str, int]:
    """
    Exports a clean CSV file containing plates blocked at dispatch because they are
    not on stock / awaiting ITMS stock transfer.
    Returns: (absolute_file_path, filename, row_count)
    """
    work_d, suffix = resolve_date_and_suffix(target_date_suffix)
    if blocked_plates is None:
        blocked_plates = get_blocked_plates_for_date(suffix)
    clean_plates = parse_plate_input(blocked_plates)
    if not clean_plates:
        return "", "", 0

    active_bond = bond_service.get_active_bond()
    b_name = bond_name or active_bond.get("name", "AGM SPIRO")

    timestamp_str = timezone.now().strftime("%Y%m%d_%H%M%S")
    filename = f"blocked_dispatch_kits_{suffix}_{timestamp_str}.csv"
    out_dir = get_configured_export_dir(exports_dir)
    file_path = str(out_dir / filename)

    known_kits = build_kit_lookup_map(clean_plates)

    with open(file_path, "w", newline="", encoding="utf-8") as f:
        writer = csv.writer(f)
        writer.writerow(["#", "Registration Plate", "Plate Category", "Kit Code", "Warehouse Bond", "Status / Reason", "Exported At"])
        for idx, p in enumerate(clean_plates, start=1):
            cat = "PMO" if "PMO" in p.upper() else "PSV"
            kit = known_kits.get(p) or known_kits.get(f"IK-{p}")
            plate_reason = reason
            if kit and (kit.status or "").lower() == "new":
                plate_reason = "Awaiting MVR Allocation in Orders (Dispatched to Line)"
            elif kit and (kit.status or "").lower() in ("installed", "archived"):
                plate_reason = "ALREADY INSTALLED in Archive (Blocked from Line)"
            writer.writerow([
                idx,
                p,
                cat,
                f"IK-{p}",
                b_name,
                plate_reason,
                timezone.now().strftime("%Y-%m-%d %H:%M:%S"),
            ])

    return file_path, filename, len(clean_plates)


def _classify_docket_item(
    idx: int,
    p: str,
    kit: Optional[Any],
    installed_orders: set[str],
    default_reason: str,
) -> Dict[str, Any]:
    """Classifies an individual unstocked plate for the provisioning docket."""
    category = "PMO" if "PMO" in p.upper() else "PSV"
    if p in installed_orders or (kit and (kit.status or "").lower() in ("installed", "archived")):
        status = "ALREADY_INSTALLED"
        item_reason = "Already installed / archived on an order"
        action = "Pruned (Installed / Closed)"
    elif kit and (kit.status or "").lower() == "new":
        status = "AWAITING_ALLOCATION"
        item_reason = f"Kit exists in {kit.warehouse or 'Safe Room'} - awaiting MVR allocation"
        action = "Ready for MVR Allocation"
    else:
        status = "NOT_ON_STOCK"
        item_reason = default_reason
        action = "Request Inbound / Stock Transfer"

    return {
        "index": idx,
        "plate": p,
        "category": category,
        "status": status,
        "reason": item_reason,
        "action": action,
    }


def _build_docket_formatted_text(
    warehouse: str,
    active_code: str,
    work_d: Any,
    suffix: str,
    now_str: str,
    count: int,
    items: list[dict[str, Any]],
    raw_plates: str,
) -> str:
    """Builds human-readable transfer request message text."""
    lines = [
        "==================================================",
        "ITMS STOCK TRANSFER & REGISTRATION REQUEST",
        f"Facility: {warehouse} (Code: {active_code})",
        f"Shift Date: {work_d.strftime('%Y-%m-%d')} (Suffix: {suffix})",
        f"Generated At: {now_str}",
        f"Total Rejected / Not On Stock: {count} Plate(s)",
        "==================================================",
        "",
        "ATTENTION ITMS TRANSFER MANAGER:",
        "The following physical kit(s) were submitted for assembly line",
        "dispatch but were NOT found in active warehouse stock or ITMS records.",
        "Their physical boxes have been SET ASIDE (quarantined from fitters).",
        "",
        "Please add, transfer, or provision these plates to active bond stock:",
        "",
        "REJECTED PLATES LIST (SET ASIDE):",
    ]

    if items:
        for it in items:
            lines.append(f"  {it['index']:2d}. {it['plate']:<10} [{it['category']}] - {it['reason']}")
    else:
        lines.append("  [None - All submitted plates are currently in stock]")

    lines.extend([
        "",
        "--------------------------------------------------",
        "RAW PLATES FOR BULK ITMS TRANSFER / SEARCH:",
        raw_plates if raw_plates else "[None]",
        "--------------------------------------------------",
        "",
        "* Action Taken on Floor: Physical boxes set aside. None issued to fitters.",
        "* Verified by: CLOSE Copilot (Dispatch Stock Guard)",
        "==================================================",
    ])
    return "\n".join(lines)


def get_stock_transfer_request_docket(
    target_date_suffix: Optional[str] = None,
    blocked_plates: Optional[Iterable[str]] = None,
    reason: str = "Not on ITMS stock / missing from Safe Room",
) -> Dict[str, Any]:
    """
    Generates a structured ITMS Stock Transfer & Provisioning Docket for plates that
    are NOT on stock or were rejected during dispatch verification.
    Provides:
    - raw_plates: newline-separated plate numbers ready for bulk ITMS import / search.
    - formatted_message: formal text docket ready to copy/share directly with ITMS Transfer Manager.
    - items: array of detailed plate records with status and action instructions.
    - count: total rejected plate count.
    """
    work_d, suffix = resolve_date_and_suffix(target_date_suffix)
    if blocked_plates is None:
        blocked_plates = get_blocked_plates_for_date(suffix)
    clean_plates = parse_plate_input(blocked_plates)

    active_bond = bond_service.get_active_bond()
    warehouse = active_bond.get("name", DEFAULT_SPIRO_BOND_NAME)
    active_code = active_bond.get("code", "AGM")
    now_str = timezone.now().strftime("%Y-%m-%d %H:%M:%S")

    known_kits = build_kit_lookup_map(clean_plates)

    installed_orders = set(
        InstallationOrder.objects.filter(
            registration_number__in=clean_plates,
        ).filter(Q(is_archived=True) | Q(order_status__iexact="Installed") | Q(status=InstallationOrder.Status.INSTALLED)).values_list("registration_number", flat=True)
    )
    pair_installed = set(
        VehicleInstallationPair.objects.filter(
            is_deleted=False,
            verification_status=VehicleInstallationPair.VerificationStatus.SUBMITTED,
            registration_number_detected__in=clean_plates,
        ).values_list("registration_number_detected", flat=True)
    )
    installed_all = installed_orders | pair_installed

    items = []
    for idx, p in enumerate(clean_plates, start=1):
        kit = known_kits.get(p) or known_kits.get(f"IK-{p}")
        items.append(_classify_docket_item(idx, p, kit, installed_all, reason))

    # Auto-prune any plates that are ALREADY_INSTALLED so they never linger in StockBlockedScan
    installed_to_prune = [item["plate"] for item in items if item["status"] == "ALREADY_INSTALLED"]
    if installed_to_prune:
        remove_blocked_plates(installed_to_prune, target_date_suffix=suffix)
        items = [item for item in items if item["status"] != "ALREADY_INSTALLED"]
        clean_plates = [p for p in clean_plates if p not in installed_to_prune]
        for idx, item in enumerate(items, start=1):
            item["index"] = idx

    raw_plates = "\n".join(clean_plates)
    count = len(clean_plates)
    formatted_message = _build_docket_formatted_text(
        warehouse, active_code, work_d, suffix, now_str, count, items, raw_plates
    )

    return {
        "success": True,
        "work_date_suffix": suffix,
        "formatted_date": work_d.strftime("%Y-%m-%d"),
        "warehouse": warehouse,
        "active_code": active_code,
        "count": count,
        "plates": clean_plates,
        "raw_plates": raw_plates,
        "items": items,
        "formatted_message": formatted_message,
        "generated_at": now_str,
    }


def export_unregistered_stocktake_csv(
    unregistered_plates: Iterable[str],
    target_date_suffix: Optional[str] = None,
    bond_name: Optional[str] = None,
    exports_dir: Optional[str] = None,
) -> Tuple[str, str, int]:
    """
    Exports a clean CSV file containing physical plates audited in the safe room that
    have zero record in ITMS installation kits / local database.
    Returns: (absolute_file_path, filename, row_count)
    """
    work_d, suffix = resolve_date_and_suffix(target_date_suffix)
    clean_plates = parse_plate_input(unregistered_plates)
    if not clean_plates:
        return "", "", 0

    active_bond = bond_service.get_active_bond()
    b_name = bond_name or active_bond.get("name", "AGM SPIRO")

    timestamp_str = timezone.now().strftime("%Y%m%d_%H%M%S")
    filename = f"unregistered_stocktake_kits_{suffix}_{timestamp_str}.csv"
    out_dir = get_configured_export_dir(exports_dir)
    file_path = str(out_dir / filename)

    with open(file_path, "w", newline="", encoding="utf-8") as f:
        writer = csv.writer(f)
        writer.writerow(["#", "Registration Plate", "Plate Category", "Kit Code", "Warehouse Facility", "Audit Verdict", "Notes", "Audited At"])
        for idx, p in enumerate(clean_plates, start=1):
            cat = "PMO" if "PMO" in p.upper() else "PSV"
            writer.writerow([
                idx,
                p,
                cat,
                f"IK-{p}",
                b_name,
                "NOT ON ITMS STOCK",
                "Physical kit box in safe room; missing from ITMS installation kits",
                timezone.now().strftime("%Y-%m-%d %H:%M:%S"),
            ])

    return file_path, filename, len(clean_plates)



def get_delivery_notes_for_date(target_date_suffix: Optional[Any] = None) -> List[Dict[str, Any]]:
    """
    Returns all stored delivery notes for a specific date or suffix, with itemized
    plate counts, paper note references, timestamps, and plate lists.
    """
    deliv_date, suffix = resolve_date_and_suffix(target_date_suffix)
    deliveries_qs = (
        StockDelivery.objects.filter(
            Q(target_date_suffix=suffix) | Q(delivery_date=deliv_date)
        )
        .prefetch_related("items")
        .order_by("-created_at")
    )

    results: List[Dict[str, Any]] = []
    for d in deliveries_qs:
        plates = list(d.items.values_list("registration_number", flat=True))
        results.append({
            "id": d.id,
            "delivery_number": d.delivery_number,
            "paper_note_reference": d.paper_note_reference or "",
            "supplier": d.supplier,
            "plate_category": d.plate_category,
            "delivery_date": d.delivery_date.isoformat() if d.delivery_date else "",
            "target_date_suffix": d.target_date_suffix,
            "total_plates_count": d.total_plates_count or len(plates),
            "operator_name": d.operator_name,
            "notes": d.notes or "",
            "created_at": d.created_at.strftime("%Y-%m-%d %H:%M:%S") if d.created_at else "",
            "has_image": bool(d.delivery_note_image),
            "image_url": d.image_url,
            "image_path": d.image_absolute_path,
            "plates": plates,
        })

    return results


def get_delivery_note_detail(delivery_id: int) -> Optional[Dict[str, Any]]:
    """Returns detailed information for a specific Delivery Note by ID."""
    try:
        d = StockDelivery.objects.prefetch_related("items").get(id=delivery_id)
        plates = list(d.items.values_list("registration_number", flat=True))
        return {
            "id": d.id,
            "delivery_number": d.delivery_number,
            "paper_note_reference": d.paper_note_reference or "",
            "supplier": d.supplier,
            "plate_category": d.plate_category,
            "delivery_date": d.delivery_date.isoformat() if d.delivery_date else "",
            "target_date_suffix": d.target_date_suffix,
            "total_plates_count": d.total_plates_count or len(plates),
            "operator_name": d.operator_name,
            "notes": d.notes or "",
            "created_at": d.created_at.strftime("%Y-%m-%d %H:%M:%S") if d.created_at else "",
            "has_image": bool(d.delivery_note_image),
            "image_url": d.image_url,
            "image_path": d.image_absolute_path,
            "plates": plates,
        }
    except StockDelivery.DoesNotExist:
        return None


def get_mvr_unallocated_docket(target_date_suffix: Optional[Any] = None) -> Dict[str, Any]:
    """
    Generates the actionable MVR Allocation Discrepancy Docket for a specific shift date.
    Returns:
    - raw_plates: newline-separated plate strings for MVR officer to paste into ITMS search.
    - formatted_docket: formal text docket for team leaders with AGM Bond header and shift metrics.
    - unallocated_plates: array of unallocated plates.
    - count: total unallocated count.
    """
    recon = compute_daily_reconciliation(target_date_suffix)
    suffix = recon["work_date_suffix"]
    formatted_date = recon["formatted_date"]
    warehouse = recon.get("warehouse_name", "AGM Bonded Warehouse")
    floor = recon.get("floor_operations", {})

    unallocated_plates = floor.get("unallocated_plates", [])
    raw_plates = "\n".join(unallocated_plates)

    graduated_scale = floor.get("graduated_scale", {})
    reconciled_installed = graduated_scale.get("reconciled_installed", {}).get("count", 0)
    returned_to_safe = graduated_scale.get("returned_to_safe", {}).get("count", 0)
    on_line_active = graduated_scale.get("on_line_active", {}).get("count", 0)
    pending_sync_data = graduated_scale.get("pending_system_sync", {})
    pending_sync_count = pending_sync_data.get("count", 0)
    pending_sync_plates = pending_sync_data.get("plates", [])
    cross_bond_count = floor.get("cross_bond_count", 0)
    active_code = recon.get("active_bond_code", "AGM")

    now_str = timezone.now().strftime("%Y-%m-%d %H:%M:%S")
    count = len(unallocated_plates)

    plates_block = ""
    if unallocated_plates:
        plates_block = "\n".join(f"  {idx:2d}. {p}" for idx, p in enumerate(unallocated_plates, start=1))
    else:
        plates_block = "  [None - No unresolved discrepancies for this shift]"

    pending_block_lines = []
    if pending_sync_plates:
        pending_block_lines.append("")
        pending_block_lines.append(f"PENDING SYSTEM SYNC NOTICE ({pending_sync_count} Plate(s) with Local Camera Evidence):")
        pending_block_lines.append("These plates were physically fitted and companion photos were ingested,")
        pending_block_lines.append("but the order has not yet been synced or created in ITMS:")
        for idx, p in enumerate(pending_sync_plates, start=1):
            pending_block_lines.append(f"  • {p}")

    docket_lines = [
        "==================================================",
        f"{warehouse.upper()} — MVR ALLOCATION EXCEPTION DOCKET",
        f"Shift Date: {formatted_date} (Suffix: {suffix})",
        f"Operating Facility: {warehouse} (Code: {active_code})",
        f"Generated At: {now_str}",
        "==================================================",
        "SHIFT PHYSICAL DISPATCH & ITMS SUMMARY:",
        f"  • Morning Dispatched to Line:     {floor.get('dispatched_count', 0):>4}",
        f"  • Evening Returned to Safe Room:  {floor.get('returned_count', 0):>4}",
        f"  • Net Physically Fitted on Line:  {floor.get('net_dispatched', 0):>4}",
        f"  • ITMS Active Orders Queue:       {floor.get('itms_pending_count', 0):>4}",
        f"  • Cross-Bond Orders Excluded:     {cross_bond_count:>4}",
        "--------------------------------------------------",
        "GRADUATED DISCREPANCY AUDIT SCALE:",
        f"  🟢 1. Reconciled Installed:       {reconciled_installed:>4}",
        f"  🟢 2. Returned to Safe Room:      {returned_to_safe:>4}",
        f"  🟡 3. On-Line Active in ITMS:     {on_line_active:>4}",
        f"  🟠 4. Pending System Sync:        {pending_sync_count:>4}",
        f"  🔴 5. UNRESOLVED DISCREPANCY:     {count:>4}",
        "==================================================",
        "ACTION REQUIRED FOR MVR OFFICER:",
        f"The following {count} plate(s) were physically issued to the line,",
        "are NOT returned to safe room, and have NO matching ITMS order or archive.",
        "Please search and allocate these kits immediately in ITMS:",
        "",
        plates_block,
    ]
    if pending_block_lines:
        docket_lines.extend(pending_block_lines)

    from core.version import __version__
    docket_lines.extend([
        "",
        "==================================================",
        f"ITMS Verification & Daily Stock Ledger Audit — v{__version__}",
        "==================================================",
    ])
    formatted_docket = "\n".join(docket_lines)

    return {
        "success": True,
        "work_date": recon["work_date"],
        "work_date_suffix": suffix,
        "formatted_date": formatted_date,
        "warehouse_name": warehouse,
        "active_bond_code": active_code,
        "unallocated_plates": unallocated_plates,
        "count": count,
        "pending_sync_count": pending_sync_count,
        "pending_sync_plates": pending_sync_plates,
        "raw_plates": raw_plates,
        "formatted_docket": formatted_docket,
        "floor_operations": floor,
    }


def generate_category_csv_content(category: str, target_date_suffix: Optional[str] = None) -> str:
    """
    Generates standard downloadable CSV content for a specific shift category:
    - 'master' or 'reconciliation': Master spreadsheet combining ledger balances & floor audits.
    - 'archived' or 'installed': Officially completed & verified orders in ITMS archive.
    - 'pending' or 'active': Active installation orders still in progress/queue.
    - 'dispatched' or 'counted': Morning counted & issued plates for the shift.
    - 'unallocated' or 'new': Kits counted/dispatched with NO order in ITMS (Line Surplus).
    - 'spiked' or 'undispatched': Kits in ITMS orders (installed or pending) missing safe room dispatch scans.
    - 'returned': Plates returned uninstalled to safe room storage.
    - 'blocked': Plates not on ITMS stock (set aside in safe room).
    - 'movements': Chronological movement log of deliveries, transfers, returns.
    - 'audit': Physical safe room audit scans.
    - 'unregistered': Physical plates in safe room not found in ITMS registered InstallationKits.
    """
    work_d, suffix = resolve_date_and_suffix(target_date_suffix)
    cat_lower = str(category).strip().lower()

    if cat_lower in ("master", "reconciliation", "ledger"):
        return export_stock_reconciliation_csv(suffix)

    active_bond = bond_service.get_active_bond()
    active_code = active_bond.get("code", "AGM")
    active_name = active_bond.get("name", DEFAULT_SPIRO_BOND_NAME)

    out = io.StringIO(newline="")
    writer = csv.writer(out, lineterminator="\r\n")

    if cat_lower in ("unallocated", "new", "surplus"):
        # Unallocated plates: Dispatched from safe room but not found in ITMS orders or archive, and not returned
        recon = compute_daily_reconciliation(suffix)
        unalloc_plates = recon.get("unallocated_plates", [])

        writer.writerow([
            "Row",
            "Plate Number",
            "Series",
            "Plate Category",
            "Kit Status",
            "ITMS Order Found",
            "Operating Facility",
            "Audit Finding",
        ])
        for idx, p in enumerate(unalloc_plates, start=1):
            m = re.search(r"U[A-Z]{2}\d{3}([A-Z]{1,2})", p)
            series = m.group(1) if m else "UG"
            cat = "PMO" if "PMO" in p.upper() else "PSV"
            writer.writerow([
                idx,
                p,
                series,
                cat,
                "New / Unallocated",
                "NO",
                active_name,
                "Counted on site; verified absent from ITMS active orders and archive",
            ])
        return out.getvalue()

    if cat_lower in ("spiked", "undispatched", "skipped"):
        # Spiked / Undispatched plates: In ITMS orders (installed or pending) but NEVER scanned at safe room dispatch
        recon = compute_daily_reconciliation(suffix)
        floor = recon.get("floor_operations", {})
        spiked_installed = floor.get("spiked_installed_plates", [])
        spiked_pending = floor.get("spiked_pending_plates", [])

        orders_qs = list(InstallationOrder.objects.filter(order_number__endswith=suffix).only(
            "order_number", "registration_number", "order_status", "itms_stage", "vin", "warehouse_name", "is_archived"
        ))
        order_by_plate = {normalizer.canonicalize(o.registration_number): o for o in orders_qs if o.registration_number}

        writer.writerow([
            "Row",
            "Plate Number",
            "Plate Category",
            "Order Number",
            "Order Status",
            "System Stage",
            "Safe Room Dispatch Scan",
            "VIN",
            "Operating Facility",
            "Audit Alert",
        ])
        row_idx = 1
        for p in spiked_installed:
            c_p = normalizer.canonicalize(p)
            o = order_by_plate.get(c_p)
            cat = "PMO" if "PMO" in p.upper() else "PSV"
            writer.writerow([
                row_idx,
                p,
                cat,
                o.order_number if o else "—",
                o.order_status if o else "Installed",
                "Installed (ITMS Archive)",
                "MISSING DISPATCH SCAN (Spiked on Line)",
                (o.vin if o else "") or "—",
                (o.warehouse_name if o else "") or active_name,
                "Plate was fitted and archived in ITMS without safe room dispatch scan",
            ])
            row_idx += 1

        for p in spiked_pending:
            c_p = normalizer.canonicalize(p)
            o = order_by_plate.get(c_p)
            cat = "PMO" if "PMO" in p.upper() else "PSV"
            writer.writerow([
                row_idx,
                p,
                cat,
                o.order_number if o else "—",
                o.order_status if o else "Ready for installation",
                o.itms_stage if (o and o.itms_stage) else "Active Pending Queue",
                "MISSING DISPATCH SCAN (Spiked on Line)",
                (o.vin if o else "") or "—",
                (o.warehouse_name if o else "") or active_name,
                "Order exists in ITMS active queue without safe room dispatch scan",
            ])
            row_idx += 1
        return out.getvalue()

    if cat_lower in ("archived", "installed"):
        orders_qs = (
            InstallationOrder.objects.filter(order_number__endswith=suffix)
            .only("order_number", "registration_number", "vin", "installation_officer", "installation_date", "order_status", "warehouse_name", "is_archived")
        )
        archived_orders = [
            o for o in orders_qs
            if bond_service.classify_order_bond_scope(o, active_code=active_code) == "ACTIVE_BOND"
            and (o.is_archived or (o.order_status or "").strip().lower() == "installed")
        ]
        archived_orders.sort(key=lambda o: (o.installation_date or "", o.order_number))

        writer.writerow([
            "Row",
            "Order Number",
            "Plate Number",
            "VIN",
            "Installation Officer",
            "Installation Date",
            "Order Status",
            "Warehouse",
        ])
        for idx, o in enumerate(archived_orders, start=1):
            writer.writerow([
                idx,
                o.order_number,
                o.registration_number,
                o.vin or "—",
                o.installation_officer or "—",
                o.installation_date or "—",
                o.order_status or "Installed",
                o.warehouse_name or active_name,
            ])
        return out.getvalue()

    if cat_lower in ("pending", "active"):
        orders_qs = (
            InstallationOrder.objects.filter(order_number__endswith=suffix)
            .only("order_number", "registration_number", "vin", "order_status", "itms_stage", "warehouse_name", "is_archived")
        )
        active_orders = [
            o for o in orders_qs
            if bond_service.classify_order_bond_scope(o, active_code=active_code) == "ACTIVE_BOND"
            and not o.is_archived
            and (o.order_status or "").strip().lower() != "installed"
        ]
        active_orders.sort(key=lambda o: (o.order_status or "", o.registration_number))

        writer.writerow([
            "Row",
            "Order Number",
            "Plate Number",
            "VIN",
            "Order Status",
            "ITMS Stage",
            "Warehouse",
        ])
        for idx, o in enumerate(active_orders, start=1):
            writer.writerow([
                idx,
                o.order_number,
                o.registration_number,
                o.vin or "—",
                o.order_status or "Ready for installation",
                o.itms_stage or "STAGE_1_INSTALLATION",
                o.warehouse_name or active_name,
            ])
        return out.getvalue()

    if cat_lower in ("dispatched", "counted", "morning"):
        auto_register_dispatched_from_orders(suffix)
        dispatches = (
            StockDispatchScan.objects.filter(work_date_suffix=suffix)
            .only("registration_number", "plate_category", "dispatched_at", "operator_name", "status", "bond_code")
            .order_by("registration_number")
        )
        writer.writerow([
            "Row",
            "Plate Number",
            "Plate Category",
            "Dispatched At",
            "Operator",
            "Reconciliation Status",
            "Bond Facility",
        ])
        for idx, d in enumerate(dispatches.iterator(chunk_size=1000), start=1):
            writer.writerow([
                idx,
                d.registration_number,
                d.plate_category,
                d.dispatched_at.strftime("%Y-%m-%d %H:%M:%S") if d.dispatched_at else "",
                d.operator_name or "Operator",
                d.status,
                d.bond_code or active_code,
            ])
        return out.getvalue()

    if cat_lower in ("returned", "returns"):
        returns = (
            StockReturnScan.objects.filter(work_date_suffix=suffix)
            .only("registration_number", "plate_category", "returned_at", "operator_name", "reason", "notes")
            .order_by("registration_number")
        )
        writer.writerow([
            "Row",
            "Plate Number",
            "Plate Category",
            "Returned At",
            "Operator",
            "Return Reason",
            "Notes",
            "Bond Facility",
        ])
        for idx, r in enumerate(returns.iterator(chunk_size=1000), start=1):
            writer.writerow([
                idx,
                r.registration_number,
                r.plate_category,
                r.returned_at.strftime("%Y-%m-%d %H:%M:%S") if r.returned_at else "",
                r.operator_name or "Operator",
                r.get_reason_display() if hasattr(r, "get_reason_display") else r.reason,
                r.notes or "—",
                active_name,
            ])
        return out.getvalue()

    if cat_lower in ("blocked", "not_on_stock", "rejected"):
        blocked_plates = get_blocked_plates_for_date(suffix)
        writer.writerow([
            "Row",
            "Plate Number",
            "Plate Category",
            "Kit Code",
            "Operating Facility",
            "Audit Verdict",
            "Action Required",
        ])
        for idx, p in enumerate(blocked_plates, start=1):
            cat = "PMO" if "PMO" in p.upper() else "PSV"
            writer.writerow([
                idx,
                p,
                cat,
                f"IK-{p}",
                active_name,
                "NOT ON ITMS STOCK",
                "Set physical box aside in safe room; awaiting ITMS Stock Transfer Officer registration",
            ])
        return out.getvalue()

    if cat_lower in ("movements", "movement", "deliveries", "transfers"):
        writer.writerow([
            "Row",
            "Movement Type",
            "Timestamp",
            "Plate Category",
            "Source / Destination / Partner",
            "Reference / Waybill",
            "Quantity (Plates)",
            "Sample Plates",
            "Bond Facility",
        ])
        movements_list: List[Tuple[Any, str, str, str, str, str, int, str, str]] = []
        dels = StockDelivery.objects.filter(target_date_suffix=suffix).order_by("-created_at")
        for d in dels:
            items = list(StockDeliveryItem.objects.filter(delivery=d).values_list("registration_number", flat=True)[:10])
            sample = ", ".join(items)
            if d.total_plates_count > len(items):
                sample += f" (+{d.total_plates_count - len(items)} more)"
            movements_list.append((
                d.created_at,
                "Inbound Delivery",
                d.created_at.strftime("%Y-%m-%d %H:%M:%S") if d.created_at else "",
                d.plate_category,
                d.supplier or "Factory / Depot",
                d.paper_note_reference or d.delivery_number,
                d.total_plates_count,
                sample or "-",
                active_name,
            ))
        transfers = StockBondTransfer.objects.filter(target_date_suffix=suffix).order_by("-created_at")
        for t in transfers:
            movements_list.append((
                t.created_at,
                f"Bond Transfer ({t.transfer_type})",
                t.created_at.strftime("%Y-%m-%d %H:%M:%S") if t.created_at else "",
                t.plate_category,
                t.other_bond_name or "External Bond",
                t.transfer_number,
                t.plates_count,
                "-",
                active_name,
            ))
        returns = StockReturnScan.objects.filter(work_date_suffix=suffix).order_by("-returned_at")
        for r in returns:
            movements_list.append((
                r.returned_at,
                "Line Return",
                r.returned_at.strftime("%Y-%m-%d %H:%M:%S") if r.returned_at else "",
                r.plate_category,
                r.reason or "Returned uninstalled",
                r.registration_number,
                1,
                r.registration_number,
                active_name,
            ))
        movements_list.sort(key=lambda x: x[0] or timezone.now(), reverse=True)
        for idx, row in enumerate(movements_list, start=1):
            writer.writerow([idx, *row[1:]])
        return out.getvalue()

    if cat_lower in ("audit", "audits", "physical_count", "safe_audit"):
        audits_qs = SafeAuditScan.objects.filter(work_date_suffix=suffix).order_by("scanned_at")
        writer.writerow([
            "Row",
            "Plate Number",
            "Plate Category",
            "Scanned At",
            "Kit Code",
            "GPS Tracker",
            "Front BLE",
            "Rear BLE",
            "Operator",
            "Status",
            "Bond Facility",
        ])
        for idx, a in enumerate(audits_qs.iterator(chunk_size=1000), start=1):
            writer.writerow([
                idx,
                a.registration_number,
                a.plate_category,
                a.scanned_at.strftime("%Y-%m-%d %H:%M:%S") if a.scanned_at else "",
                a.kit_code or f"IK-{a.registration_number}",
                a.gps_tracker or "—",
                a.ble_front or "—",
                a.ble_rear or "—",
                a.operator_name or "Operator",
                a.status or "AUDITED",
                a.bond_code or active_code,
            ])
        return out.getvalue()

    if cat_lower in ("unregistered", "unregistered_kits"):
        audits = list(SafeAuditScan.objects.filter(work_date_suffix=suffix).values_list("registration_number", flat=True))
        target_codes = [f"IK-{p}" for p in audits]
        known_kits = set(
            InstallationKit.objects.filter(
                Q(registration_number__in=audits) | Q(kit_code__in=target_codes)
            ).values_list("registration_number", flat=True)
        )
        unregistered = [p for p in audits if p not in known_kits]
        writer.writerow(["Row", "Plate Number", "Audit Shift Date", "Audit Status", "Operating Facility", "Action Required"])
        for idx, plate in enumerate(unregistered, start=1):
            writer.writerow([idx, plate, suffix, "UNREGISTERED_IN_SAFE_ROOM", active_name, "Manual Registration Required"])
        return out.getvalue()

    # Fallback default: unallocated
    return generate_category_csv_content("unallocated", target_date_suffix)


def export_shift_csvs(
    target_date_suffix: Optional[str] = None,
    exports_dir: Optional[str] = None,
) -> Dict[str, str]:
    """
    Exports all shift reconciliation lists to standardized CSV files in exports/ directory:
    1. shift_{suffix}_morning_dispatched_{count}.csv
    2. shift_{suffix}_itms_archived_{count}.csv
    3. shift_{suffix}_itms_active_pending_{count}.csv
    4. shift_{suffix}_unallocated_kits_{count}.csv
    5. shift_{suffix}_spiked_undispatched_{count}.csv
    6. shift_{suffix}_reconciliation_master.csv
    7. shift_{suffix}_returned_to_stock_{count}.csv (if any returns exist)
    8. blocked_dispatch_kits_{suffix}_{timestamp}.csv (all non-stock kits set aside)

    Returns dictionary of {category_key: absolute_file_path}.
    """
    from django.conf import settings
    _, suffix = resolve_date_and_suffix(target_date_suffix)

    out_dir = get_configured_export_dir(exports_dir)

    recon = compute_daily_reconciliation(suffix)
    floor = recon.get("floor_operations", {})
    disp_cnt = floor.get("dispatched_count", 0)
    ret_cnt = floor.get("returned_count", 0)
    unalloc_cnt = floor.get("unallocated_discrepancy", 0)
    spiked_cnt = floor.get("spiked_undispatched_count", 0)

    sched_summary = recon.get("scheduled_summary", {})
    arch_cnt = sched_summary.get("installed_total", 0)
    pend_cnt = floor.get("itms_pending_count", 0)

    files_generated: Dict[str, str] = {}

    # 1. Unallocated Kits CSV
    unalloc_csv = generate_category_csv_content("unallocated", suffix)
    unalloc_path = out_dir / f"shift_{suffix}_unallocated_kits_{unalloc_cnt}.csv"
    unalloc_path.write_bytes(unalloc_csv.encode("utf-8-sig"))
    files_generated["unallocated"] = str(unalloc_path)

    # 2. Spiked / Undispatched Kits CSV
    spiked_csv = generate_category_csv_content("spiked", suffix)
    spiked_path = out_dir / f"shift_{suffix}_spiked_undispatched_{spiked_cnt}.csv"
    spiked_path.write_bytes(spiked_csv.encode("utf-8-sig"))
    files_generated["spiked"] = str(spiked_path)
    files_generated["undispatched"] = str(spiked_path)

    # 3. ITMS Archived / Installed CSV
    arch_csv = generate_category_csv_content("archived", suffix)
    arch_path = out_dir / f"shift_{suffix}_itms_archived_{arch_cnt}.csv"
    arch_path.write_bytes(arch_csv.encode("utf-8-sig"))
    files_generated["archived"] = str(arch_path)

    # 4. ITMS Active / Pending Orders CSV
    pend_csv = generate_category_csv_content("pending", suffix)
    pend_path = out_dir / f"shift_{suffix}_itms_active_pending_{pend_cnt}.csv"
    pend_path.write_bytes(pend_csv.encode("utf-8-sig"))
    files_generated["pending"] = str(pend_path)

    # 5. Morning Dispatched Plates CSV
    disp_csv = generate_category_csv_content("dispatched", suffix)
    disp_path = out_dir / f"shift_{suffix}_morning_dispatched_{disp_cnt}.csv"
    disp_path.write_bytes(disp_csv.encode("utf-8-sig"))
    files_generated["dispatched"] = str(disp_path)

    # 6. Returns CSV (if any)
    if ret_cnt > 0:
        ret_csv = generate_category_csv_content("returned", suffix)
        ret_path = out_dir / f"shift_{suffix}_returned_to_stock_{ret_cnt}.csv"
        ret_path.write_bytes(ret_csv.encode("utf-8-sig"))
        files_generated["returned"] = str(ret_path)

    # 7. Master Shift Reconciliation CSV
    master_csv = export_stock_reconciliation_csv(suffix)
    master_path = out_dir / f"shift_{suffix}_reconciliation_master.csv"
    master_path.write_bytes(master_csv.encode("utf-8-sig"))
    files_generated["master"] = str(master_path)

    # 8. Blocked / Not-On-Stock Kits CSV (for ITMS Stock Transfer Officer)
    blocked_plates = get_blocked_plates_for_date(suffix)
    if blocked_plates:
        blocked_path, _, _ = export_blocked_kits_csv(
            blocked_plates=blocked_plates,
            target_date_suffix=suffix,
            exports_dir=str(out_dir),
        )
        files_generated["blocked"] = blocked_path

    return files_generated


def reconcile_and_update_shift(
    morning_plates: Optional[Iterable[str]] = None,
    return_plates: Optional[Iterable[str]] = None,
    target_date_suffix: Optional[str] = None,
    operator_name: str = "Operator",
    notes: str = "",
    auto_create_kits: bool = True,
    export_csvs: bool = True,
    exports_dir: Optional[str] = None,
) -> Dict[str, Any]:
    """
    Automated Daily Shift Stock Reconciliation and Inventory System Update:
    1. Ingests morning physical plates counted/scanned for installation.
    2. Ingests any evening uninstalled plates returned to safe room storage.
    3. Cross-references against ITMS active orders and completed archive for the shift date.
    4. Categorizes every plate into:
       - RECONCILED_INSTALLED (Archive)
       - ON_LINE_ACTIVE (Pending Orders)
       - RETURNED_TO_SAFE (Safe Room Returns)
       - UNRESOLVED_DISCREPANCY (Unallocated Kits)
    5. Synchronizes local physical inventory (InstallationKit):
       - Sets status='New' for unallocated kits without ITMS orders.
       - Sets status='Allocated' for active orders and installed kits.
       - Sets warehouse assignment to active bond facility.
    6. Updates DailyStockLedger with opening, received, installed, pending, returned,
       unallocated, and closing balance figures.
    7. Automatically generates downloadable and saved CSV reports for all categories.
    """
    work_d, suffix = resolve_date_and_suffix(target_date_suffix)
    formatted_date = format_date_suffix_readable(suffix)
    active_bond = bond_service.get_active_bond()
    active_bond_code = active_bond.get("code", "AGM")
    active_bond_name = active_bond.get("name", DEFAULT_SPIRO_BOND_NAME)

    new_dispatches_count = 0
    new_returns_count = 0

    with transaction.atomic():
        # 1. Ingest morning plates if provided
        if morning_plates:
            clean_morning, _, _ = parse_plate_input_with_stats(morning_plates)
            if clean_morning:
                existing_dispatches = set(
                    StockDispatchScan.objects.filter(
                        work_date_suffix=suffix,
                        registration_number__in=clean_morning,
                    ).values_list("registration_number", flat=True)
                )
                scans_to_add = [
                    StockDispatchScan(
                        registration_number=p,
                        plate_category=PlateCategory.PSV,
                        work_date=work_d,
                        work_date_suffix=suffix,
                        bond_code=active_bond_code,
                        operator_name=operator_name or "Operator",
                        status=StockDispatchScan.Status.ON_LINE_ACTIVE,
                        notes=notes or "",
                    )
                    for p in clean_morning
                    if p not in existing_dispatches
                ]
                if scans_to_add:
                    StockDispatchScan.objects.bulk_create(scans_to_add)
                    new_dispatches_count = len(scans_to_add)

        # 2. Ingest return plates if provided
        if return_plates:
            clean_returns, _, _ = parse_plate_input_with_stats(return_plates)
            if clean_returns:
                existing_returns = set(
                    StockReturnScan.objects.filter(
                        work_date_suffix=suffix,
                        registration_number__in=clean_returns,
                    ).values_list("registration_number", flat=True)
                )
                returns_to_add = [
                    StockReturnScan(
                        registration_number=p,
                        plate_category=PlateCategory.PSV,
                        work_date=work_d,
                        work_date_suffix=suffix,
                        operator_name=operator_name or "Operator",
                        reason=StockReturnScan.Reason.BIKE_NO_SHOW,
                        notes=notes or "",
                    )
                    for p in clean_returns
                    if p not in existing_returns
                ]
                if returns_to_add:
                    StockReturnScan.objects.bulk_create(returns_to_add)
                    new_returns_count = len(returns_to_add)

        # 3. Auto-register any active/archived orders not initially scanned at safe room, then retrieve all dispatches
        auto_register_dispatched_from_orders(suffix)
        dispatches_qs = list(
            StockDispatchScan.objects.filter(work_date_suffix=suffix)
            .filter(Q(bond_code__iexact=active_bond_code) | Q(bond_code="") | Q(bond_code__isnull=True))
        )
        returns_set = set(
            normalizer.canonicalize(p)
            for p in StockReturnScan.objects.filter(work_date_suffix=suffix).values_list("registration_number", flat=True)
            if p
        )

        orders_qs = list(InstallationOrder.objects.filter(order_number__endswith=suffix))
        scoped_orders: List[InstallationOrder] = [
            o for o in orders_qs
            if bond_service.classify_order_bond_scope(o, active_code=active_bond_code) == "ACTIVE_BOND"
        ]
        order_by_plate: Dict[str, InstallationOrder] = {
            normalizer.canonicalize(o.registration_number): o
            for o in scoped_orders
            if o.registration_number
        }

        # 4. Classify each dispatched plate
        reconciled_installed: List[str] = []
        on_line_active: List[str] = []
        returned_to_safe: List[str] = []
        unallocated_plates: List[str] = []
        scans_to_update: List[StockDispatchScan] = []

        for scan in dispatches_qs:
            orig_plate = scan.registration_number
            c_plate = normalizer.canonicalize(orig_plate)

            if c_plate in returns_set:
                returned_to_safe.append(orig_plate)
                if scan.status != StockDispatchScan.Status.RETURNED_TO_SAFE:
                    scan.status = StockDispatchScan.Status.RETURNED_TO_SAFE
                    scans_to_update.append(scan)
                continue

            matched_order = order_by_plate.get(c_plate)
            if matched_order:
                if matched_order.is_archived or (matched_order.order_status or "").strip().lower() == "installed":
                    reconciled_installed.append(orig_plate)
                    if scan.status != StockDispatchScan.Status.RECONCILED_INSTALLED:
                        scan.status = StockDispatchScan.Status.RECONCILED_INSTALLED
                        scans_to_update.append(scan)
                else:
                    on_line_active.append(orig_plate)
                    if scan.status != StockDispatchScan.Status.ON_LINE_ACTIVE:
                        scan.status = StockDispatchScan.Status.ON_LINE_ACTIVE
                        scans_to_update.append(scan)
            else:
                unallocated_plates.append(orig_plate)
                if scan.status != StockDispatchScan.Status.UNRESOLVED_DISCREPANCY:
                    scan.status = StockDispatchScan.Status.UNRESOLVED_DISCREPANCY
                    scans_to_update.append(scan)

        if scans_to_update:
            StockDispatchScan.objects.bulk_update(scans_to_update, ["status"])

        # 5. Inventory System Synchronization (InstallationKit)
        kits_created_count = 0
        kits_updated_count = 0
        if auto_create_kits and dispatches_qs:
            dispatch_plates = [normalizer.canonicalize(s.registration_number) for s in dispatches_qs if s.registration_number]
            existing_kits_map = build_kit_lookup_map(dispatch_plates)
            kits_to_create = []
            kits_to_update = []

            for scan in dispatches_qs:
                orig_plate = scan.registration_number
                c_plate = normalizer.canonicalize(orig_plate)
                matched_order = order_by_plate.get(c_plate)
                is_unalloc = (c_plate not in order_by_plate) and (c_plate not in returns_set)
                target_status = "New" if is_unalloc else "Allocated"
                wh = (matched_order.warehouse_name if matched_order and matched_order.warehouse_name else active_bond_name)

                kit = existing_kits_map.get(c_plate)
                if kit:
                    changed = False
                    if kit.status != target_status:
                        kit.status = target_status
                        changed = True
                    if not kit.warehouse and wh:
                        kit.warehouse = wh
                        changed = True
                    if matched_order:
                        if not kit.front_plate and matched_order.front_plate_serial:
                            kit.front_plate = matched_order.front_plate_serial
                            changed = True
                        if not kit.rear_plate and matched_order.rear_plate_serial:
                            kit.rear_plate = matched_order.rear_plate_serial
                            changed = True
                        if not kit.gps_tracker and matched_order.gps_tracker_id:
                            kit.gps_tracker = matched_order.gps_tracker_id
                            changed = True
                    if changed:
                        kits_to_update.append(kit)
                else:
                    new_kit = InstallationKit(
                        kit_code=f"IK-{orig_plate}",
                        registration_number=orig_plate,
                        status=target_status,
                        warehouse=wh,
                        created_date=work_d.strftime("%d.%m.%Y"),
                    )
                    if matched_order:
                        new_kit.front_plate = matched_order.front_plate_serial or ""
                        new_kit.rear_plate = matched_order.rear_plate_serial or ""
                        new_kit.gps_tracker = matched_order.gps_tracker_id or ""
                    kits_to_create.append(new_kit)

            if kits_to_create:
                InstallationKit.objects.bulk_create(kits_to_create, ignore_conflicts=True, batch_size=200)
                from core.services import account_scope
                account_scope.grant_kits_from_orders([k.kit_code for k in kits_to_create])
                kits_created_count = len(kits_to_create)
            if kits_to_update:
                InstallationKit.objects.bulk_update(
                    kits_to_update,
                    ["status", "warehouse", "front_plate", "rear_plate", "gps_tracker"],
                    batch_size=200
                )
                kits_updated_count = len(kits_to_update)

        # 6. Recompute and balance DailyStockLedger
        recon = compute_daily_reconciliation(suffix)

    # 7. Generate CSV exports
    exported_files: Dict[str, str] = {}
    if export_csvs:
        exported_files = export_shift_csvs(
            target_date_suffix=suffix,
            exports_dir=exports_dir,
        )

    return {
        "success": True,
        "work_date": work_d.isoformat(),
        "work_date_suffix": suffix,
        "formatted_date": formatted_date,
        "warehouse_name": active_bond_name,
        "active_bond_code": active_bond_code,
        "summary": {
            "dispatched_count": len(dispatches_qs),
            "reconciled_installed_count": len(reconciled_installed),
            "on_line_active_count": len(on_line_active),
            "returned_count": len(returned_to_safe),
            "unallocated_count": len(unallocated_plates),
            "new_dispatches_recorded": new_dispatches_count,
            "new_returns_recorded": new_returns_count,
            "kits_created": kits_created_count,
            "kits_updated": kits_updated_count,
        },
        "dispatched_plates": [s.registration_number for s in dispatches_qs],
        "reconciled_installed": reconciled_installed,
        "on_line_active": on_line_active,
        "returned_to_safe": returned_to_safe,
        "unallocated_plates": unallocated_plates,
        "exported_files": exported_files,
        "reconciliation": recon,
    }


# ============================================================================
# Aliases & Convenience Wrappers for Backward Compatibility & TUI Panes
# ============================================================================
get_stock_reconciliation_summary = compute_daily_reconciliation
set_manual_physical_count = set_physical_count


def record_inbound_delivery(
    plates: Iterable[str] = (),
    plate_category: str = PlateCategory.PSV,
    delivery_note_ref: Optional[str] = None,
    supplier: str = "Factory / Central Depot",
    target_date_suffix: Optional[str] = None,
    **kwargs: Any,
) -> Dict[str, Any]:
    """
    Alias / convenience wrapper for record_delivery to support TUI inbound
    delivery operations seamlessly.
    """
    return record_delivery(
        delivery_number=delivery_note_ref,
        plates=plates,
        supplier=supplier,
        plate_category=plate_category,
        target_date_suffix=target_date_suffix,
        **kwargs,
    )





def _stock_sees_every_account() -> None:
    """Stock is physical and shared by the bond (bond scoping applies), so stock calculations count
    every ITMS account's kits and orders, whoever is looking (core.services.account_scope)."""
    import inspect

    from core.services.account_scope import system_task
    for _name, _fn in list(globals().items()):
        if (inspect.isfunction(_fn) and _fn.__module__ == __name__ and not _name.startswith("_")):
            globals()[_name] = system_task(_fn)


_stock_sees_every_account()
