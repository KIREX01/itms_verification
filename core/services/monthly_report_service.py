"""
Monthly Operational & Stock Aggregation Service for CLOSE Copilot.

Aggregates all monthly system activity (ITMS Orders, Installed vs Pending,
Verification Pairs & Submissions, Photo Batches, Stock Deliveries/Received,
Bond Transfers, Line Dispatches, Returns, Safe Room Audits, and Daily Ledgers)
and exports comprehensive CSV datasets scoped to the operator's bond (or any
selected bond for Platform Admins / multi-bond Team Leaders).
"""
from __future__ import annotations

import calendar
import csv
import io
import re
from collections import defaultdict
from datetime import date
from typing import Any, Dict, List, Optional, Tuple

from django.db.models import Exists, OuterRef, Q, Sum
from django.utils import timezone

from core.models import (
    DailyStockLedger,
    EvidenceImage,
    IngestionBatch,
    InstallationOrder,
    OrderAccess,
    PlateCategory,
    SafeAuditScan,
    StockBlockedScan,
    StockBondTransfer,
    StockDelivery,
    StockDispatchScan,
    StockReturnScan,
    VehicleInstallationPair,
)
from core.services import bond_service, date_service


def _safe_csv_cell(val: Any) -> Any:
    """Prevent CSV formula injection in spreadsheet software while keeping numbers numeric."""
    if val is None:
        return ""
    if isinstance(val, (int, float)):
        return val
    text = str(val)
    if text and text[0] in ("=", "+", "-", "@", "\t", "\r"):
        return f"'{text}"
    return text


def parse_month_param(
    month_str: Optional[str] = None,
    year_param: Optional[str] = None,
    month_param: Optional[str] = None,
) -> Tuple[int, int, date, date]:
    """
    Parse YYYY-MM (or year + month) into (year, month, start_date, end_date).
    Defaults to current local month if omitted.
    Raises ValueError on malformed input.
    """
    today = timezone.localdate()
    raw = (month_str or "").strip()
    if raw:
        m = re.match(r"^(\d{4})[-/](\d{1,2})$", raw)
        if m:
            yr, mo = int(m.group(1)), int(m.group(2))
        else:
            m2 = re.match(r"^(\d{1,2})[-/](\d{4})$", raw)
            if not m2:
                raise ValueError(f"Invalid month format '{raw}'. Expected YYYY-MM.")
            mo, yr = int(m2.group(1)), int(m2.group(2))
    elif year_param or month_param:
        try:
            yr = int(year_param) if year_param else today.year
            mo = int(month_param) if month_param else today.month
        except (TypeError, ValueError) as exc:
            raise ValueError("Year and month must be integers.") from exc
    else:
        yr, mo = today.year, today.month

    if not (2000 <= yr <= 2100) or not (1 <= mo <= 12):
        raise ValueError(f"Month out of range: {yr:04d}-{mo:02d}.")

    last_day = calendar.monthrange(yr, mo)[1]
    return yr, mo, date(yr, mo, 1), date(yr, mo, last_day)


def resolve_effective_bond(user: Any, requested_bond: Optional[str] = None) -> str:
    """
    Determine which bond code to query:
    - Multi-bond or single-bond user: may pick from their allowed bonds, else defaults to active bond.
    - Platform Admin / unrestricted user: may pass bond='ALL' (returns '') or a specific bond code.
    """
    req = (requested_bond or "").strip().upper()
    allowed = bond_service.get_user_allowed_bond_codes(user)
    if allowed is not None:
        if not allowed:
            return "__NONE__"
        if req and req in allowed:
            return req
        scoped = bond_service.get_user_scoped_bond_code(user)
        return scoped or sorted(allowed)[0]

    # Unrestricted user / Platform Admin
    if req in ("", "ALL", "*"):
        return ""
    return req


def _resolve_order_date(order: InstallationOrder) -> date:
    """Resolve an order's operational work date from its DDMMYY suffix, installation_date, or created_at."""
    sfx = date_service.extract_order_date_suffix(order.order_number or "")
    if sfx and len(sfx) == 6 and sfx.isdigit():
        dd, mm, yy = int(sfx[:2]), int(sfx[2:4]), 2000 + int(sfx[4:6])
        try:
            return date(yy, mm, dd)
        except ValueError:
            pass
    if order.installation_date:
        parsed = date_service.parse_date_input(order.installation_date)
        if parsed:
            return parsed
    if order.created_at:
        return timezone.localtime(order.created_at).date()
    return timezone.localdate()


def _is_order_installed(order: InstallationOrder) -> bool:
    return bool(
        order.is_archived
        or (order.order_status or "").strip().lower() == "installed"
        or order.status == InstallationOrder.Status.INSTALLED
    )


def _bond_match_q(field: str, bond_code: str) -> Q:
    """Exact case-insensitive bond filter without substring cross-contamination (e.g. EAGLE vs EAGLES)."""
    return Q(**{f"{field}__iexact": bond_code})


def _resolve_bonds_for_account(account_email: str) -> List[str]:
    """Resolve distinct bond codes associated with an ITMS account email."""
    acct = (account_email or "").strip().lower()
    if not acct:
        return []
    from core.models import OperatorITMSSession
    from governance.models import ItmsWarehouseAccess

    bonds = set()
    for b in ItmsWarehouseAccess.objects.filter(company_email__iexact=acct, active=True).values_list("bond_code", flat=True):
        if b:
            bonds.add(b.strip().upper())
    for b in OperatorITMSSession.objects.filter(itms_email__iexact=acct).exclude(active_bond_code="").values_list("active_bond_code", flat=True):
        if b:
            bonds.add(b.strip().upper())
    for b in InstallationOrder.objects.filter(account_email__iexact=acct).exclude(facility_code="").values_list("facility_code", flat=True).distinct():
        if b:
            bonds.add(b.strip().upper())
    for b in IngestionBatch.objects.filter(account_email__iexact=acct).exclude(facility_code="").values_list("facility_code", flat=True).distinct():
        if b:
            bonds.add(b.strip().upper())
    for b in VehicleInstallationPair.objects.filter(is_deleted=False, account_email__iexact=acct).exclude(facility_code="").values_list("facility_code", flat=True).distinct():
        if b:
            bonds.add(b.strip().upper())
    return sorted(bonds)


def _collect_monthly_orders(
    start_date: date,
    end_date: date,
    bond_code: str,
    account_email: str = "",
) -> List[Tuple[date, InstallationOrder]]:
    """Fetch InstallationOrders belonging to [start_date, end_date], optional bond_code, and optional account_email."""
    qs = InstallationOrder.objects.all()
    if bond_code == "__NONE__":
        return []
    if bond_code:
        qs = qs.filter(Q(facility_code__iexact=bond_code) | Q(facility_code="", warehouse_name__iexact=bond_code))
    clean_acct = (account_email or "").strip().lower()
    if clean_acct:
        qs = qs.filter(
            Q(account_email__iexact=clean_acct)
            | Q(Exists(OrderAccess.objects.filter(order_id=OuterRef("pk"), account_email=clean_acct)))
        )

    # Pre-filter candidates in SQL using MMYY suffix or created_at window (+/- 45 days) or non-empty installation_date
    mmyy = f"{start_date.month:02d}{start_date.year % 100:02d}"
    qs = qs.filter(
        Q(order_number__endswith=mmyy)
        | Q(created_at__date__gte=start_date, created_at__date__lte=end_date)
        | ~Q(installation_date="")
    ).order_by("created_at", "id")

    matched: List[Tuple[date, InstallationOrder]] = []
    for o in qs:
        d = _resolve_order_date(o)
        if start_date <= d <= end_date:
            matched.append((d, o))
    return matched


def get_available_months(bond_code: str = "", account_email: str = "") -> List[str]:
    """Return sorted list (newest first) of YYYY-MM strings with recorded system data."""
    months = {timezone.localdate().strftime("%Y-%m")}
    if bond_code == "__NONE__":
        return sorted(months, reverse=True)

    clean_acct = (account_email or "").strip().lower()

    ledger_qs = DailyStockLedger.objects.all()
    if bond_code:
        ledger_qs = ledger_qs.filter(facility_code__iexact=bond_code)
    for d in ledger_qs.values_list("work_date", flat=True)[:365]:
        if d:
            months.add(d.strftime("%Y-%m"))

    pair_qs = VehicleInstallationPair.objects.filter(is_deleted=False)
    if bond_code:
        pair_qs = pair_qs.filter(Q(facility_code__iexact=bond_code) | Q(facility_code="", order__facility_code__iexact=bond_code))
    if clean_acct:
        pair_qs = pair_qs.filter(Q(account_email__iexact=clean_acct) | Q(account_email="", front_image__batch__account_email__iexact=clean_acct))
    for dt in pair_qs.values_list("created_at", flat=True)[:1000]:
        if dt:
            months.add(timezone.localtime(dt).strftime("%Y-%m"))

    order_qs = InstallationOrder.objects.all()
    if bond_code:
        order_qs = order_qs.filter(Q(facility_code__iexact=bond_code) | Q(facility_code="", warehouse_name__iexact=bond_code))
    if clean_acct:
        order_qs = order_qs.filter(
            Q(account_email__iexact=clean_acct)
            | Q(Exists(OrderAccess.objects.filter(order_id=OuterRef("pk"), account_email=clean_acct)))
        )
    for onum, c_at in order_qs.values_list("order_number", "created_at")[:1500]:
        sfx = date_service.extract_order_date_suffix(onum or "")
        if sfx and len(sfx) == 6 and sfx.isdigit():
            mm, yy = int(sfx[2:4]), 2000 + int(sfx[4:6])
            if 1 <= mm <= 12:
                months.add(f"{yy:04d}-{mm:02d}")
                continue
        if c_at:
            months.add(timezone.localtime(c_at).strftime("%Y-%m"))

    return sorted(months, reverse=True)


def get_monthly_summary(
    year: int,
    month: int,
    bond_code: str = "",
    include_records: bool = False,
    account_email: str = "",
) -> Dict[str, Any]:
    """
    Build complete monthly operational & inventory summary for (year, month),
    accurately scoped by optional bond_code and/or account_email (ITMS account).
    """
    last_day = calendar.monthrange(year, month)[1]
    start_date = date(year, month, 1)
    end_date = date(year, month, last_day)
    month_key = f"{year:04d}-{month:02d}"
    month_label = start_date.strftime("%B %Y")

    clean_bond = (bond_code or "").strip().upper()
    if clean_bond in ("ALL", "*"):
        clean_bond = ""
    clean_acct = (account_email or "").strip().lower()
    if clean_acct in ("all", "*"):
        clean_acct = ""
    no_access = (clean_bond == "__NONE__")

    # 1. Orders
    dated_orders = _collect_monthly_orders(start_date, end_date, clean_bond, account_email=clean_acct)
    total_orders = len(dated_orders)
    installed_orders = 0
    by_service: Dict[str, int] = defaultdict(int)
    by_officer: Dict[str, int] = defaultdict(int)
    daily_orders_total: Dict[date, int] = defaultdict(int)
    daily_orders_inst: Dict[date, int] = defaultdict(int)
    acct_stats: Dict[Tuple[str, str], Dict[str, int]] = defaultdict(lambda: {
        "orders_total": 0, "orders_installed": 0,
        "pairs_total": 0, "pairs_submitted": 0, "pairs_issues": 0,
        "batches": 0, "photos": 0,
    })

    for d, o in dated_orders:
        daily_orders_total[d] += 1
        st = (o.service_type or "First Time Registration").strip()
        by_service[st] += 1
        o_fac = (o.facility_code or "").strip().upper() or "-"
        o_acc = (o.account_email or "").strip().lower() or "(unassigned)"
        acct_stats[(o_fac, o_acc)]["orders_total"] += 1
        if _is_order_installed(o):
            installed_orders += 1
            daily_orders_inst[d] += 1
            acct_stats[(o_fac, o_acc)]["orders_installed"] += 1
            off = (o.installation_officer or "Unspecified").strip()
            by_officer[off] += 1

    pending_orders = total_orders - installed_orders
    install_rate_pct = round((installed_orders / total_orders) * 100.0, 1) if total_orders else 0.0

    # 2. Verification Pairs
    pairs_qs = VehicleInstallationPair.objects.none() if no_access else VehicleInstallationPair.objects.filter(
        is_deleted=False,
    ).select_related("order", "operator", "front_image__batch", "rear_image__batch").filter(
        Q(submitted_at__date__gte=start_date, submitted_at__date__lte=end_date)
        | Q(submitted_at__isnull=True, created_at__date__gte=start_date, created_at__date__lte=end_date)
    )
    if clean_bond and not no_access:
        pairs_qs = pairs_qs.filter(Q(facility_code__iexact=clean_bond) | Q(facility_code="", order__facility_code__iexact=clean_bond))
    if clean_acct and not no_access:
        from core.models import OperatorITMSSession
        acct_user_ids = OperatorITMSSession.objects.filter(itms_email__iexact=clean_acct).values("user_id")
        pairs_qs = pairs_qs.filter(
            Q(account_email__iexact=clean_acct)
            | Q(account_email="", front_image__batch__account_email__iexact=clean_acct)
            | Q(account_email="", rear_image__batch__account_email__iexact=clean_acct)
            | Q(account_email="", order__account_email__iexact=clean_acct)
            | Q(account_email="", operator_id__in=acct_user_ids)
        ).distinct()

    pairs_list = list(pairs_qs.order_by("created_at", "id"))
    pairs_total = len(pairs_list)
    pairs_submitted = 0
    pairs_approved = 0
    pairs_pending_review = 0
    pairs_issues = 0
    pairs_overrides = 0
    daily_pairs_total: Dict[date, int] = defaultdict(int)
    daily_pairs_sub: Dict[date, int] = defaultdict(int)
    daily_pairs_app: Dict[date, int] = defaultdict(int)
    daily_pairs_iss: Dict[date, int] = defaultdict(int)

    issue_statuses = {
        VehicleInstallationPair.VerificationStatus.INCOMPLETE,
        VehicleInstallationPair.VerificationStatus.CONFLICT,
        VehicleInstallationPair.VerificationStatus.UNREGISTERED,
        VehicleInstallationPair.VerificationStatus.FAILED,
        VehicleInstallationPair.VerificationStatus.OFFLINE_OUTBOX,
    }
    for p in pairs_list:
        p_dt = timezone.localtime(p.submitted_at or p.created_at).date()
        daily_pairs_total[p_dt] += 1
        batch_obj = (p.front_image.batch if p.front_image and p.front_image.batch else None) or (
            p.rear_image.batch if p.rear_image and p.rear_image.batch else None
        )
        p_fac = ((p.facility_code or (batch_obj.facility_code if batch_obj else "") or (p.order.facility_code if p.order else "")) or "").strip().upper() or "-"
        p_acc = ((p.account_email or (batch_obj.account_email if batch_obj else "") or (p.order.account_email if p.order else "")) or "").strip().lower() or "(unassigned)"
        acct_stats[(p_fac, p_acc)]["pairs_total"] += 1
        if p.is_manual_override:
            pairs_overrides += 1
        if p.verification_status == VehicleInstallationPair.VerificationStatus.SUBMITTED:
            pairs_submitted += 1
            daily_pairs_sub[p_dt] += 1
            acct_stats[(p_fac, p_acc)]["pairs_submitted"] += 1
        elif p.verification_status == VehicleInstallationPair.VerificationStatus.APPROVED:
            pairs_approved += 1
            daily_pairs_app[p_dt] += 1
        elif p.verification_status == VehicleInstallationPair.VerificationStatus.PENDING_REVIEW:
            pairs_pending_review += 1
        elif p.verification_status in issue_statuses:
            pairs_issues += 1
            daily_pairs_iss[p_dt] += 1
            acct_stats[(p_fac, p_acc)]["pairs_issues"] += 1

    # 3. Batches & Photos
    batches_qs = IngestionBatch.objects.none() if no_access else IngestionBatch.objects.filter(
        created_at__date__gte=start_date, created_at__date__lte=end_date
    )
    images_qs = EvidenceImage.objects.none() if no_access else EvidenceImage.objects.select_related("batch").filter(
        ingested_at__date__gte=start_date, ingested_at__date__lte=end_date
    )
    if clean_bond and not no_access:
        batches_qs = batches_qs.filter(facility_code__iexact=clean_bond)
        images_qs = images_qs.filter(batch__facility_code__iexact=clean_bond)
    if clean_acct and not no_access:
        batches_qs = batches_qs.filter(account_email__iexact=clean_acct)
        images_qs = images_qs.filter(batch__account_email__iexact=clean_acct)

    for bf, ba in batches_qs.values_list("facility_code", "account_email"):
        acct_stats[((bf or "").strip().upper() or "-", (ba or "").strip().lower() or "(unassigned)")]["batches"] += 1
    total_batches = batches_qs.count()
    images_rows = list(images_qs.values_list("ingested_at", "orientation", "batch__facility_code", "batch__account_email"))
    total_photos = len(images_rows)
    front_photos = sum(1 for _, ori, _, _ in images_rows if ori == EvidenceImage.Orientation.FRONT)
    rear_photos = sum(1 for _, ori, _, _ in images_rows if ori == EvidenceImage.Orientation.REAR)
    daily_photos: Dict[date, int] = defaultdict(int)
    for ing_at, _, imf, ima in images_rows:
        if ing_at:
            daily_photos[timezone.localtime(ing_at).date()] += 1
        acct_stats[((imf or "").strip().upper() or "-", (ima or "").strip().lower() or "(unassigned)")]["photos"] += 1

    # 4. Stock Movements & Daily Ledgers (Bond-scoped cleanly without substring/notes conflation)
    stock_bonds: Optional[List[str]] = None
    if no_access:
        stock_bonds = []
    elif clean_bond:
        stock_bonds = [clean_bond]
    elif clean_acct:
        stock_bonds = _resolve_bonds_for_account(clean_acct)

    if no_access or (stock_bonds is not None and len(stock_bonds) == 0):
        ledgers = []
        deliveries = []
        transfers = []
        dispatches = []
        returns = []
        audits = []
        blocked = []
    else:
        ledgers_qs = DailyStockLedger.objects.filter(
            work_date__gte=start_date, work_date__lte=end_date
        ).order_by("work_date", "facility_code", "id")
        deliveries_qs = StockDelivery.objects.filter(
            delivery_date__gte=start_date, delivery_date__lte=end_date
        ).order_by("delivery_date", "id")
        transfers_qs = StockBondTransfer.objects.filter(
            transfer_date__gte=start_date, transfer_date__lte=end_date
        ).order_by("transfer_date", "id")
        dispatches_qs = StockDispatchScan.objects.filter(
            work_date__gte=start_date, work_date__lte=end_date
        ).order_by("work_date", "id")
        returns_qs = StockReturnScan.objects.filter(
            work_date__gte=start_date, work_date__lte=end_date
        ).order_by("work_date", "id")
        audits_qs = SafeAuditScan.objects.filter(
            work_date__gte=start_date, work_date__lte=end_date
        ).order_by("work_date", "id")
        blocked_qs = StockBlockedScan.objects.filter(
            work_date__gte=start_date, work_date__lte=end_date
        ).order_by("work_date", "id")

        if stock_bonds is not None:
            fac_q = Q()
            bond_or_fac_q = Q()
            b_q = Q()
            for sb in stock_bonds:
                fac_q |= Q(facility_code__iexact=sb)
                bond_or_fac_q |= Q(facility_code__iexact=sb) | Q(bond_code__iexact=sb)
                b_q |= Q(bond_code__iexact=sb)
            ledgers_qs = ledgers_qs.filter(fac_q)
            deliveries_qs = deliveries_qs.filter(fac_q)
            transfers_qs = transfers_qs.filter(fac_q)
            returns_qs = returns_qs.filter(fac_q)
            dispatches_qs = dispatches_qs.filter(bond_or_fac_q)
            audits_qs = audits_qs.filter(bond_or_fac_q)
            blocked_qs = blocked_qs.filter(b_q)

        ledgers = list(ledgers_qs)
        deliveries = list(deliveries_qs)
        transfers = list(transfers_qs)
        dispatches = list(dispatches_qs)
        returns = list(returns_qs)
        audits = list(audits_qs)
        blocked = list(blocked_qs)

    # Aggregate ledgers accurately across multiple bonds without overwriting per-date rows
    ledger_day_agg: Dict[date, Dict[str, Any]] = {}
    ledgers_by_bond: Dict[str, List[DailyStockLedger]] = defaultdict(list)
    for lg in ledgers:
        bond_key = (lg.facility_code or "").strip().upper() or "DEFAULT"
        ledgers_by_bond[bond_key].append(lg)
        row = ledger_day_agg.setdefault(lg.work_date, {
            "opening": 0, "received": 0, "transfer_in": 0, "transfer_out": 0,
            "dispatched": 0, "returned": 0, "installed": 0, "closing": 0,
            "physical": None, "variance": 0,
        })
        row["opening"] += lg.opening_stock
        row["received"] += lg.delivered_count
        row["transfer_in"] += lg.bond_transfer_in_total
        row["transfer_out"] += lg.bond_transfer_out_total
        row["dispatched"] += lg.dispatched_count
        row["returned"] += lg.returned_count
        row["installed"] += lg.installed_count
        row["closing"] += lg.closing_stock
        if lg.physical_count is not None:
            row["physical"] = (row["physical"] or 0) + lg.physical_count
        row["variance"] += lg.variance

    deliv_psv = sum(d.total_plates_count for d in deliveries if d.plate_category == PlateCategory.PSV)
    deliv_pmo = sum(d.total_plates_count for d in deliveries if d.plate_category == PlateCategory.PMO)
    deliv_total = deliv_psv + deliv_pmo
    ledger_deliv_total = sum(lg.delivered_count for lg in ledgers)
    received_total = max(deliv_total, ledger_deliv_total)
    received_psv = max(deliv_psv, sum(lg.kits_received_psv for lg in ledgers))
    received_pmo = max(deliv_pmo, sum(lg.kits_received_pmo for lg in ledgers))

    trin_psv = sum(t.plates_count for t in transfers if t.transfer_type == StockBondTransfer.TransferType.TRANSFER_IN and t.plate_category == PlateCategory.PSV)
    trin_pmo = sum(t.plates_count for t in transfers if t.transfer_type == StockBondTransfer.TransferType.TRANSFER_IN and t.plate_category == PlateCategory.PMO)
    trout_psv = sum(t.plates_count for t in transfers if t.transfer_type == StockBondTransfer.TransferType.TRANSFER_OUT and t.plate_category == PlateCategory.PSV)
    trout_pmo = sum(t.plates_count for t in transfers if t.transfer_type == StockBondTransfer.TransferType.TRANSFER_OUT and t.plate_category == PlateCategory.PMO)

    transfer_in_total = max(trin_psv + trin_pmo, sum(lg.bond_transfer_in_total for lg in ledgers))
    transfer_out_total = max(trout_psv + trout_pmo, sum(lg.bond_transfer_out_total for lg in ledgers))

    disp_psv = sum(1 for s in dispatches if s.plate_category == PlateCategory.PSV)
    disp_pmo = sum(1 for s in dispatches if s.plate_category == PlateCategory.PMO)
    ret_psv = sum(1 for r in returns if r.plate_category == PlateCategory.PSV)
    ret_pmo = sum(1 for r in returns if r.plate_category == PlateCategory.PMO)

    # Opening sums each bond's earliest shift opening balance; Closing sums each bond's latest shift closing balance.
    opening_stock = sum(b_lgs[0].opening_stock for b_lgs in ledgers_by_bond.values())
    opening_psv = sum(b_lgs[0].opening_balance_psv for b_lgs in ledgers_by_bond.values())
    opening_pmo = sum(b_lgs[0].opening_balance_pmo for b_lgs in ledgers_by_bond.values())
    closing_stock = sum(b_lgs[-1].closing_stock for b_lgs in ledgers_by_bond.values())
    closing_psv = sum(b_lgs[-1].closing_balance_psv for b_lgs in ledgers_by_bond.values())
    closing_pmo = sum(b_lgs[-1].closing_balance_pmo for b_lgs in ledgers_by_bond.values())

    daily_deliv: Dict[date, int] = defaultdict(int)
    for d in deliveries:
        daily_deliv[d.delivery_date] += d.total_plates_count
    daily_trin: Dict[date, int] = defaultdict(int)
    daily_trout: Dict[date, int] = defaultdict(int)
    for t in transfers:
        if t.transfer_type == StockBondTransfer.TransferType.TRANSFER_IN:
            daily_trin[t.transfer_date] += t.plates_count
        else:
            daily_trout[t.transfer_date] += t.plates_count
    daily_disp: Dict[date, int] = defaultdict(int)
    for s in dispatches:
        daily_disp[s.work_date] += 1
    daily_ret: Dict[date, int] = defaultdict(int)
    for r in returns:
        daily_ret[r.work_date] += 1

    # 5. Daily Breakdown across all days in month with activity
    active_days = sorted(
        set(daily_orders_total)
        | set(daily_pairs_total)
        | set(daily_photos)
        | set(ledger_day_agg)
        | set(daily_deliv)
        | set(daily_trin)
        | set(daily_trout)
        | set(daily_disp)
        | set(daily_ret)
    )
    daily_rows: List[Dict[str, Any]] = []
    for day in active_days:
        lg = ledger_day_agg.get(day)
        o_tot = daily_orders_total.get(day, 0)
        o_inst = daily_orders_inst.get(day, 0)
        daily_rows.append({
            "date": day.isoformat(),
            "suffix": date_service.format_date_suffix(day),
            "orders_total": o_tot,
            "orders_installed": o_inst,
            "orders_pending": o_tot - o_inst,
            "pairs_total": daily_pairs_total.get(day, 0),
            "pairs_submitted": daily_pairs_sub.get(day, 0),
            "pairs_approved": daily_pairs_app.get(day, 0),
            "pairs_issues": daily_pairs_iss.get(day, 0),
            "photos_ingested": daily_photos.get(day, 0),
            "stock_opening": lg["opening"] if lg else 0,
            "stock_received": max(daily_deliv.get(day, 0), lg["received"] if lg else 0),
            "stock_transfer_in": max(daily_trin.get(day, 0), lg["transfer_in"] if lg else 0),
            "stock_transfer_out": max(daily_trout.get(day, 0), lg["transfer_out"] if lg else 0),
            "stock_dispatched": max(daily_disp.get(day, 0), lg["dispatched"] if lg else 0),
            "stock_returned": max(daily_ret.get(day, 0), lg["returned"] if lg else 0),
            "stock_installed": lg["installed"] if lg else o_inst,
            "stock_closing": lg["closing"] if lg else 0,
            "stock_physical": lg["physical"] if (lg and lg["physical"] is not None) else "",
            "stock_variance": lg["variance"] if lg else 0,
        })

    account_breakdown = [
        {
            "bond_code": bond_k,
            "account_email": acct_k,
            **vals,
        }
        for (bond_k, acct_k), vals in sorted(
            acct_stats.items(),
            key=lambda kv: (kv[0][0], "" if kv[0][1] != "(unassigned)" else "~", kv[0][1]),
        )
    ]

    result: Dict[str, Any] = {
        "month": month_key,
        "month_label": month_label,
        "year": year,
        "month_number": month,
        "start_date": start_date.isoformat(),
        "end_date": end_date.isoformat(),
        "bond_code": "" if no_access else (clean_bond or "ALL"),
        "account_email": "" if no_access else (clean_acct or "ALL"),
        "active_days_count": len(daily_rows),
        "orders": {
            "total": total_orders,
            "installed": installed_orders,
            "pending": pending_orders,
            "install_rate_pct": install_rate_pct,
            "by_service_type": dict(sorted(by_service.items(), key=lambda kv: (-kv[1], kv[0]))),
            "by_officer": dict(sorted(by_officer.items(), key=lambda kv: (-kv[1], kv[0]))),
        },
        "pairs": {
            "total": pairs_total,
            "submitted": pairs_submitted,
            "approved": pairs_approved,
            "pending_review": pairs_pending_review,
            "issues": pairs_issues,
            "manual_overrides": pairs_overrides,
        },
        "ingestion": {
            "batches": total_batches,
            "photos_total": total_photos,
            "front_photos": front_photos,
            "rear_photos": rear_photos,
        },
        "stock": {
            "opening": {"total": opening_stock, "psv": opening_psv, "pmo": opening_pmo},
            "received": {"total": received_total, "psv": received_psv, "pmo": received_pmo, "deliveries_count": len(deliveries)},
            "transfer_in": {"total": transfer_in_total, "psv": trin_psv, "pmo": trin_pmo},
            "transfer_out": {"total": transfer_out_total, "psv": trout_psv, "pmo": trout_pmo},
            "dispatched": {"total": len(dispatches), "psv": disp_psv, "pmo": disp_pmo},
            "returned": {"total": len(returns), "psv": ret_psv, "pmo": ret_pmo},
            "safe_audit_scans": len(audits),
            "blocked_scans": len(blocked),
            "closing": {"total": closing_stock, "psv": closing_psv, "pmo": closing_pmo},
            "ledger_days": len(ledgers),
        },
        "account_breakdown": account_breakdown,
        "daily_rows": daily_rows,
        "available_months": get_available_months("" if no_access else clean_bond, account_email="" if no_access else clean_acct),
    }

    if include_records:
        result["_records"] = {
            "dated_orders": dated_orders,
            "pairs": pairs_list,
            "deliveries": deliveries,
            "transfers": transfers,
            "dispatches": dispatches,
            "returns": returns,
            "audits": audits,
            "blocked": blocked,
        }
    return result


def generate_monthly_csv(
    year: int,
    month: int,
    bond_code: str = "",
    section: str = "all",
    account_email: str = "",
) -> Tuple[str, str]:
    """
    Generate a CSV download (filename, csv_text) for all monthly data handled by the system.
    Supported sections: 'all' (default), 'daily', 'orders', 'pairs', 'stock'.
    """
    sec = (section or "all").strip().lower()
    if sec not in ("all", "daily", "orders", "pairs", "stock"):
        raise ValueError(f"Unsupported CSV section '{section}'. Use all, daily, orders, pairs, or stock.")

    summary = get_monthly_summary(
        year, month, bond_code=bond_code, include_records=True, account_email=account_email
    )
    recs = summary.pop("_records")
    bond_tag = summary["bond_code"] or "ALL"
    acct_tag = summary.get("account_email") or "ALL"
    month_key = summary["month"]
    suffix_tag = "" if sec == "all" else f"_{sec.upper()}"
    filename = f"CLOSE_Monthly_Report_{bond_tag}_{month_key}{suffix_tag}.csv"

    buf = io.StringIO()
    writer = csv.writer(buf)

    def write_row(cells: List[Any]) -> None:
        writer.writerow([_safe_csv_cell(c) for c in cells])

    if sec == "all":
        write_row(["CLOSE COPILOT - MONTHLY OPERATIONAL & INVENTORY REPORT"])
        write_row(["Month", summary["month_label"], "Period", f"{summary['start_date']} to {summary['end_date']}", "Bond", bond_tag, "ITMS Account", acct_tag])
        write_row([])
        write_row(["=== 1. EXECUTIVE MONTHLY TOTALS ==="])
        write_row(["Metric", "Total", "PSV (White)", "PMO (Yellow)", "Notes"])
        write_row(["Orders Handled", summary["orders"]["total"], "", "", f"Install rate: {summary['orders']['install_rate_pct']}%"])
        write_row(["Orders Installed", summary["orders"]["installed"], "", "", "Completed / Archived on ITMS"])
        write_row(["Orders Pending", summary["orders"]["pending"], "", "", "Active / Under installation"])
        write_row(["Verification Pairs", summary["pairs"]["total"], "", "", f"Overrides: {summary['pairs']['manual_overrides']}"])
        write_row(["Pairs Submitted to ITMS", summary["pairs"]["submitted"], "", "", ""])
        write_row(["Pairs Approved (Ready)", summary["pairs"]["approved"], "", "", ""])
        write_row(["Pairs With Issues / Conflicts", summary["pairs"]["issues"], "", "", ""])
        write_row(["Photo Batches Ingested", summary["ingestion"]["batches"], "", "", ""])
        write_row(["Evidence Photos Ingested", summary["ingestion"]["photos_total"], "", "", f"Front: {summary['ingestion']['front_photos']} | Rear: {summary['ingestion']['rear_photos']}"])
        st = summary["stock"]
        write_row(["Stock Opening Balance", st["opening"]["total"], st["opening"]["psv"], st["opening"]["pmo"], "First recorded shift of month"])
        write_row(["Plates / Kits Received", st["received"]["total"], st["received"]["psv"], st["received"]["pmo"], f"{st['received']['deliveries_count']} delivery manifest(s)"])
        write_row(["Bond Transfers In", st["transfer_in"]["total"], st["transfer_in"]["psv"], st["transfer_in"]["pmo"], ""])
        write_row(["Bond Transfers Out", st["transfer_out"]["total"], st["transfer_out"]["psv"], st["transfer_out"]["pmo"], ""])
        write_row(["Plates Dispatched to Line", st["dispatched"]["total"], st["dispatched"]["psv"], st["dispatched"]["pmo"], ""])
        write_row(["Plates Returned to Safe", st["returned"]["total"], st["returned"]["psv"], st["returned"]["pmo"], ""])
        write_row(["Safe Room Audit Scans", st["safe_audit_scans"], "", "", ""])
        write_row(["Blocked / Not-on-Stock Scans", st["blocked_scans"], "", "", ""])
        write_row(["Stock Closing Balance", st["closing"]["total"], st["closing"]["psv"], st["closing"]["pmo"], "Latest recorded shift of month"])
        write_row([])

    if sec in ("all", "daily"):
        if sec == "all":
            write_row(["=== 2. DAILY SHIFT BREAKDOWN ==="])
        write_row([
            "Date", "Shift Suffix", "Orders Total", "Orders Installed", "Orders Pending",
            "Pairs Total", "Pairs Submitted", "Pairs Approved", "Pairs Issues", "Photos Ingested",
            "Stock Opening", "Stock Received", "Transfer In", "Transfer Out",
            "Dispatched", "Returned", "Ledger Installed", "Stock Closing", "Physical Count", "Variance",
        ])
        for dr in summary["daily_rows"]:
            write_row([
                dr["date"], dr["suffix"], dr["orders_total"], dr["orders_installed"], dr["orders_pending"],
                dr["pairs_total"], dr["pairs_submitted"], dr["pairs_approved"], dr["pairs_issues"], dr["photos_ingested"],
                dr["stock_opening"], dr["stock_received"], dr["stock_transfer_in"], dr["stock_transfer_out"],
                dr["stock_dispatched"], dr["stock_returned"], dr["stock_installed"], dr["stock_closing"],
                dr["stock_physical"], dr["stock_variance"],
            ])
        if sec == "all":
            write_row([])

    if sec in ("all", "orders"):
        if sec == "all":
            write_row(["=== 3. INSTALLATION ORDERS ==="])
        write_row([
            "Work Date", "Order Number", "Registration Plate", "Installed", "Order Status",
            "ITMS Stage", "Service Type", "VIN", "Warehouse / Bond", "Facility Code", "ITMS Account",
            "Installation Officer", "Front Plate Serial", "Rear Plate Serial", "GPS Tracker ID",
        ])
        for d, o in recs["dated_orders"]:
            write_row([
                d.isoformat(), o.order_number, o.registration_number,
                "YES" if _is_order_installed(o) else "NO",
                o.order_status or o.status, o.itms_stage, o.service_type, o.vin,
                o.warehouse_name, o.facility_code, o.account_email, o.installation_officer,
                o.front_plate_serial or o.plate_serial, o.rear_plate_serial, o.gps_tracker_id or o.tracker_id,
            ])
        if sec == "all":
            write_row([])

    if sec in ("all", "pairs"):
        if sec == "all":
            write_row(["=== 4. VERIFICATION PAIRS & SUBMISSIONS ==="])
        write_row([
            "Pair ID", "Detected Plate", "Order Number", "Verification Status", "Complete",
            "Match Type", "Match Score", "Manual Override", "Facility Code", "ITMS Account", "Batch ID",
            "Operator", "Created At", "Submitted At", "Operator Note",
        ])
        for p in recs["pairs"]:
            batch_obj = (p.front_image.batch if p.front_image and p.front_image.batch else None) or (
                p.rear_image.batch if p.rear_image and p.rear_image.batch else None
            )
            op_name = (p.operator.get_full_name().strip() or p.operator.username) if p.operator else ""
            p_acct = p.account_email or (batch_obj.account_email if batch_obj else "") or (p.order.account_email if p.order else "")
            write_row([
                p.id, p.registration_number_detected, p.order.order_number if p.order else "",
                p.verification_status, "YES" if p.is_complete else "NO",
                p.match_type, p.match_score if p.match_score is not None else "",
                "YES" if p.is_manual_override else "NO", p.facility_code, p_acct,
                batch_obj.batch_id if batch_obj else "", op_name,
                timezone.localtime(p.created_at).strftime("%Y-%m-%d %H:%M:%S") if p.created_at else "",
                timezone.localtime(p.submitted_at).strftime("%Y-%m-%d %H:%M:%S") if p.submitted_at else "",
                p.operator_note,
            ])
        if sec == "all":
            write_row([])

    if sec in ("all", "stock"):
        if sec == "all":
            write_row(["=== 5. STOCK MOVEMENTS (RECEIVED, TRANSFERS, DISPATCHES, RETURNS, AUDITS, BLOCKED) ==="])
        write_row([
            "Date", "Movement Type", "Reference / Plate", "Category", "Quantity",
            "Bond / Partner", "Status / Reason", "Operator", "Notes",
        ])
        for d in recs["deliveries"]:
            ref = f"{d.delivery_number}" + (f" ({d.paper_note_reference})" if d.paper_note_reference else "")
            write_row([d.delivery_date.isoformat(), "DELIVERY_RECEIVED", ref, d.plate_category, d.total_plates_count, d.supplier, "RECEIVED", d.operator_name, d.notes])
        for t in recs["transfers"]:
            write_row([t.transfer_date.isoformat(), t.transfer_type, t.transfer_number, t.plate_category, t.plates_count, t.other_bond_name, t.transfer_type, t.operator_name, t.notes])
        for s in recs["dispatches"]:
            write_row([s.work_date.isoformat(), "DISPATCH_TO_LINE", s.registration_number, s.plate_category, 1, s.bond_code, s.status, s.operator_name, s.notes])
        for r in recs["returns"]:
            write_row([r.work_date.isoformat(), "RETURN_TO_SAFE", r.registration_number, r.plate_category, 1, "", r.reason, r.operator_name, r.notes])
        for a in recs["audits"]:
            write_row([a.work_date.isoformat(), "SAFE_AUDIT_SCAN", a.registration_number, a.plate_category, 1, a.bond_code, "COUNTED", a.operator_name, a.notes])
        for b in recs["blocked"]:
            write_row([b.work_date.isoformat(), "BLOCKED_NOT_ON_STOCK", b.registration_number, b.plate_category, 1, b.bond_code, b.reason, b.operator_name, ""])

    return filename, buf.getvalue()
