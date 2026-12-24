"""
Centralized ITMS, Kit, Order, Stock, Photo, and History Search Service.

Consolidates previously fragmented search queries across orders, kits, order-linking,
explorer, stock inspection, plate lifecycle, server photos, and history views into a
single authoritative layer that enforces:
1. Uniform query parsing (spaced vs compact Ugandan plates, PO-*, IK-*, UUID, short numeric).
2. Strict bond/facility and ITMS account scoping on every local and live result.
3. Day-scoped, open-only order linking by default when requested (ignoring installed/archived
   and past-day orders unless explicitly opted in), with zero unrelated fallback dumps.
4. Rate-limited, circuit-breaker-safe live ITMS lookups with short-TTL query caching.
"""
from __future__ import annotations

import logging
import math
import re
from dataclasses import dataclass, field
from datetime import date
from typing import Any, Dict, Iterable, List, Optional, Sequence, Set, Tuple

from django.core.cache import cache
from django.db.models import Q, QuerySet
from django.http import HttpRequest
from django.utils import timezone

from core.models import (
    EvidenceImage,
    InstallationKit,
    InstallationOrder,
    SubmissionAuditLog,
    VehicleInstallationPair,
)
from core.services import (
    account_scope,
    bond_scope,
    bond_service,
    config_service,
    date_service,
)
from core.vision import normalizer

logger = logging.getLogger(__name__)

_UUID_RE = re.compile(
    r"([0-9a-fA-F]{8}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{12})"
)
_PO_PLATE_RE = re.compile(r"PO-([A-Za-z0-9]+)-", re.IGNORECASE)
_SFX_RE = re.compile(r"-(\d{6})$")
_FULL_PLATE_RE = re.compile(r"^([A-Za-z]{3})\s*(\d{3}[A-Za-z]{1,2})$")

CLOSED_ORDER_STATUSES = ("Installed", "Closed", "Archived", "Cancelled")
LIVE_SEARCH_CACHE_SECONDS = 20


@dataclass(frozen=True)
class SearchQuery:
    """Normalized representation of any user or barcode search input."""

    raw: str
    compact: str
    plate_canonical: str
    spaced_plate: str
    kind: str  # EMPTY | UUID | ORDER_NUMBER | KIT_CODE | SHORT_NUMERIC | PLATE | VIN_OR_TEXT
    is_short_numeric: bool = False
    allow_vin_serial: bool = False


def format_spaced_plate(plate: str) -> str:
    """Formats 'UMA598RU' -> 'UMA 598RU' for ITMS Yii2 search fields."""
    compact = re.sub(r"[^A-Z0-9]", "", (plate or "").upper())
    m = _FULL_PLATE_RE.match(compact)
    if m:
        return f"{m.group(1)} {m.group(2)}"
    return (plate or "").strip().upper()


def parse_search_query(raw: Optional[str]) -> SearchQuery:
    """Parses raw search input once into canonical forms without arbitrary substring noise."""
    text = (raw or "").strip()
    if not text:
        return SearchQuery(
            raw="",
            compact="",
            plate_canonical="",
            spaced_plate="",
            kind="EMPTY",
        )

    compact = re.sub(r"[^A-Z0-9]", "", text.upper())
    uuid_m = _UUID_RE.search(text)
    if uuid_m:
        return SearchQuery(
            raw=text,
            compact=compact,
            plate_canonical="",
            spaced_plate="",
            kind="UUID",
            allow_vin_serial=True,
        )

    is_short_num = text.isdigit() and len(text) < 6
    allow_vin_serial = (not is_short_num) and (
        len(compact) >= 6 or (any(c.isalpha() for c in text) and any(c.isdigit() for c in text) and len(compact) >= 6)
    )

    upper = text.upper()
    if upper.startswith("PO-"):
        po_m = _PO_PLATE_RE.search(text)
        plate_part = normalizer.canonicalize(po_m.group(1)) if po_m else ""
        return SearchQuery(
            raw=text,
            compact=compact,
            plate_canonical=plate_part,
            spaced_plate=format_spaced_plate(plate_part) if plate_part else "",
            kind="ORDER_NUMBER",
            allow_vin_serial=True,
        )

    if upper.startswith("IK-"):
        plate_part = text[3:].strip()
        canon = normalizer.canonicalize(plate_part) or re.sub(r"[^A-Z0-9]", "", plate_part.upper())
        return SearchQuery(
            raw=text,
            compact=compact,
            plate_canonical=canon,
            spaced_plate=format_spaced_plate(canon),
            kind="KIT_CODE",
            allow_vin_serial=True,
        )

    canon = normalizer.canonicalize(text) or compact
    if is_short_num:
        kind = "SHORT_NUMERIC"
    elif normalizer.is_valid_plate(canon):
        kind = "PLATE"
    else:
        kind = "VIN_OR_TEXT" if allow_vin_serial else "PLATE"

    return SearchQuery(
        raw=text,
        compact=compact,
        plate_canonical=canon,
        spaced_plate=format_spaced_plate(canon),
        kind=kind,
        is_short_numeric=is_short_num,
        allow_vin_serial=allow_vin_serial,
    )


@dataclass
class SearchScope:
    """Authoritative bond, ITMS account, and active shift date boundary for a search."""

    user: Optional[Any] = None
    facility_code: str = ""
    allowed_bonds: Optional[Set[str]] = None
    account_emails: Set[str] = field(default_factory=set)
    is_platform_admin: bool = False
    active_shift_date: date = field(default_factory=date_service.today_kampala)
    active_shift_suffix: str = ""

    def __post_init__(self) -> None:
        self.facility_code = (self.facility_code or "").strip().upper()
        if self.allowed_bonds is not None:
            self.allowed_bonds = {str(b).strip().upper() for b in self.allowed_bonds if str(b).strip()}
        self.account_emails = {str(e).strip().lower() for e in self.account_emails if str(e).strip()}
        if not self.active_shift_suffix:
            self.active_shift_suffix = date_service.format_date_suffix(self.active_shift_date)

    @classmethod
    def for_request(cls, request: Optional[HttpRequest] = None, user: Optional[Any] = None) -> "SearchScope":
        usr = user or (getattr(request, "user", None) if request is not None else None)
        envelope = getattr(request, "envelope", None) if request is not None else None

        is_admin = False
        if usr is not None and getattr(usr, "is_authenticated", False):
            try:
                from governance.services import authz
                is_admin = authz.is_platform_admin(usr)
            except Exception:
                is_admin = bool(getattr(usr, "is_superuser", False))

        allowed = None
        if usr is not None and getattr(usr, "is_authenticated", False):
            raw_allowed = bond_service.get_user_allowed_bond_codes(usr)
            if raw_allowed is not None:
                allowed = {str(b).strip().upper() for b in raw_allowed if str(b).strip()}

        fac = ""
        if envelope is not None and getattr(envelope, "is_valid", False):
            fac = (getattr(envelope, "facility_code", "") or "").strip().upper()
        if not fac and request is not None:
            try:
                fac = (bond_scope.bond_for_request(request) or "").strip().upper()
            except Exception:
                fac = ""
        if not fac and usr is not None and getattr(usr, "is_authenticated", False):
            fac = (bond_service.get_user_scoped_bond_code(usr) or "").strip().upper()
        if allowed is not None and fac and fac not in allowed:
            # Never honor an out-of-scope facility override
            fac = next(iter(sorted(allowed)), "")

        emails: Set[str] = set()
        curr_acc = account_scope.current()
        if curr_acc is not None:
            emails = set(curr_acc[0] or ())
        elif usr is not None and getattr(usr, "is_authenticated", False):
            cap = account_scope.capture_account_for(usr, fac or None)
            if cap:
                emails.add(cap)

        active_d = date_service.get_active_shift_date()
        return cls(
            user=usr,
            facility_code=fac,
            allowed_bonds=allowed,
            account_emails=emails,
            is_platform_admin=is_admin,
            active_shift_date=active_d,
            active_shift_suffix=date_service.format_date_suffix(active_d),
        )

    def bond_filter_q(self, field_name: str = "facility_code", *, allow_blank: bool = True) -> Optional[Q]:
        if self.is_platform_admin and self.allowed_bonds is None and not self.facility_code:
            return None
        targets: Optional[Set[str]] = None
        if self.allowed_bonds is not None:
            targets = {self.facility_code} if (self.facility_code and self.facility_code in self.allowed_bonds) else set(self.allowed_bonds)
        elif self.facility_code:
            targets = {self.facility_code}
        if targets is None:
            return None
        if not targets:
            return Q(pk__in=[])
        q = Q(**{f"{field_name}__in": list(targets)})
        if allow_blank:
            q |= Q(**{field_name: ""})
        return q

    def scope_orders_qs(self, qs: QuerySet, *, allow_blank: bool = True) -> QuerySet:
        q = self.bond_filter_q("facility_code", allow_blank=allow_blank)
        return qs.filter(q) if q is not None else qs

    def scope_kits_qs(self, qs: QuerySet, *, allow_blank: bool = False) -> QuerySet:
        q = self.bond_filter_q("facility_code", allow_blank=allow_blank)
        return qs.filter(q) if q is not None else qs

    def scope_pairs_qs(self, qs: QuerySet, *, allow_blank: bool = True) -> QuerySet:
        q = self.bond_filter_q("facility_code", allow_blank=allow_blank)
        return qs.filter(q) if q is not None else qs

    def order_in_scope(self, order: InstallationOrder) -> bool:
        if self.is_platform_admin and self.allowed_bonds is None and not self.facility_code:
            return True
        fac = (getattr(order, "facility_code", "") or "").strip().upper()
        if not fac:
            return True
        if self.allowed_bonds is not None:
            return fac in self.allowed_bonds
        if self.facility_code:
            return fac == self.facility_code
        return True


def build_order_text_q(sq: SearchQuery) -> Optional[Q]:
    """Builds strict query filter for InstallationOrder using normalized SearchQuery."""
    if sq.kind == "EMPTY":
        return None
    if sq.is_short_numeric:
        return Q(registration_number__icontains=sq.raw) | Q(order_number__icontains=sq.raw)

    cond = (
        Q(registration_number__icontains=sq.raw)
        | Q(registration_number__icontains=sq.compact)
        | Q(order_number__icontains=sq.raw)
        | Q(order_number__icontains=sq.compact)
    )
    if sq.spaced_plate and sq.spaced_plate != sq.raw.upper():
        cond |= Q(registration_number__icontains=sq.spaced_plate)
    if sq.plate_canonical and sq.plate_canonical != sq.compact:
        cond |= Q(registration_number__icontains=sq.plate_canonical)
    if sq.kind == "UUID":
        cond |= Q(itms_order_uuid__iexact=sq.raw)
    if sq.allow_vin_serial:
        cond |= Q(vin__icontains=sq.raw) | Q(plate_serial__icontains=sq.raw)
    return cond


def build_kit_text_q(sq: SearchQuery) -> Optional[Q]:
    """Builds strict query filter for InstallationKit using normalized SearchQuery."""
    if sq.kind == "EMPTY":
        return None
    if sq.is_short_numeric:
        return (
            Q(kit_code__icontains=sq.raw)
            | Q(registration_number__icontains=sq.raw)
            | Q(front_plate__icontains=sq.raw)
            | Q(rear_plate__icontains=sq.raw)
        )
    cond = (
        Q(kit_code__icontains=sq.raw)
        | Q(kit_code__icontains=sq.compact)
        | Q(registration_number__icontains=sq.raw)
        | Q(registration_number__icontains=sq.compact)
        | Q(front_plate__icontains=sq.raw)
        | Q(rear_plate__icontains=sq.raw)
    )
    if sq.spaced_plate:
        cond |= Q(registration_number__icontains=sq.spaced_plate)
    if sq.plate_canonical:
        cond |= Q(registration_number__icontains=sq.plate_canonical) | Q(kit_code__icontains=sq.plate_canonical)
    if sq.allow_vin_serial:
        cond |= Q(gps_tracker__icontains=sq.raw)
    return cond


def order_day_q(target_date: date) -> Q:
    """
    Matches InstallationOrder rows belonging to `target_date` (Kampala shift):
      - PO order suffix equals -DDMMYY, OR
      - installation_date matches DD.MM.YYYY / YYYY-MM-DD, OR
      - Non-PO/unsuffixed order created or synced on `target_date`.
    """
    suffix = date_service.format_date_suffix(target_date)
    readable = date_service.format_readable_date(target_date)
    iso = date_service.format_iso_date(target_date)
    start_dt, end_dt = date_service.kampala_day_bounds(target_date)
    return (
        Q(order_number__iendswith=f"-{suffix}")
        | Q(installation_date=readable)
        | Q(installation_date=iso)
        | (
            ~Q(order_number__regex=r"-\d{6}$")
            & (Q(created_at__range=(start_dt, end_dt)) | Q(last_synced_at__range=(start_dt, end_dt)))
        )
    )


def _live_order_matches_query(order_dict: Dict[str, Any], sq: SearchQuery) -> bool:
    """Ensures a live ITMS order row genuinely matches the search term."""
    reg_compact = re.sub(r"[^A-Z0-9]", "", (order_dict.get("registration_number") or "").upper())
    ord_upper = (order_dict.get("order_number") or "").strip().upper()
    vin_upper = (order_dict.get("vin") or "").strip().upper()
    target = sq.plate_canonical or sq.compact
    if not target:
        return False
    if sq.kind == "UUID":
        return (order_dict.get("order_key") or "").strip().lower() == sq.raw.lower()
    if target in reg_compact or sq.compact in reg_compact:
        return True
    if sq.raw.upper() in ord_upper or sq.compact in re.sub(r"[^A-Z0-9]", "", ord_upper):
        return True
    if sq.allow_vin_serial and sq.compact in vin_upper:
        return True
    return False


def _order_matches_day(order: InstallationOrder, target_date: date) -> bool:
    suffix = date_service.format_date_suffix(target_date)
    num = (order.order_number or "").strip().upper()
    if num.endswith(f"-{suffix}"):
        return True
    inst_d = (order.installation_date or "").strip()
    if inst_d in (date_service.format_readable_date(target_date), date_service.format_iso_date(target_date)):
        return True
    if not _SFX_RE.search(num):
        ref = order.last_synced_at or order.created_at
        if ref:
            return timezone.localtime(ref, date_service.KAMPALA_TZ).date() == target_date
    return False


def _rank_order_dict(o: Dict[str, Any], sq: SearchQuery, shift_suffix: str) -> Tuple[int, int, int, int]:
    reg_clean = re.sub(r"[^A-Z0-9]", "", (o.get("registration_number") or "").upper())
    ord_upper = (o.get("order_number") or "").upper()
    target = sq.plate_canonical or sq.compact
    is_arch = 1 if o.get("is_archived") else 0
    is_today = 0 if (shift_suffix and ord_upper.endswith(f"-{shift_suffix}")) else 1

    if not target:
        return (is_arch, is_today, 0, -int(o.get("id") or 0))

    if reg_clean == target or ord_upper == sq.raw.upper():
        match_tier = 0
    elif reg_clean.endswith(target) or reg_clean.startswith(target) or ord_upper.startswith(sq.raw.upper()):
        match_tier = 1
    else:
        match_tier = 2
    return (is_arch, match_tier, is_today, -int(o.get("id") or 0))


def search_orders_for_linking(
    scope: SearchScope,
    query: str = "",
    *,
    strict_day: bool = False,
    date_filter: Optional[str] = None,
    include_archived: bool = True,
    limit: int = 50,
    live_if_missing: bool = True,
) -> List[Dict[str, Any]]:
    """
    Authoritative order search for Link Order modals & mobile autocomplete.
    - When `strict_day=True` (and `date_filter != 'ALL'`), limits strictly to active shift day orders.
    - When `include_archived=False`, strictly excludes installed/archived/closed orders.
    - Excludes orders already claimed by a SUBMITTED pair (and active-claimed pairs in strict mode).
    - Never returns unrelated orders when `query` is provided and nothing matches.
    """
    sq = parse_search_query(query)
    safe_limit = max(1, min(500, int(limit or 50)))

    target_date = scope.active_shift_date
    use_day_filter = strict_day
    if date_filter:
        df_clean = str(date_filter).strip().upper()
        if df_clean == "ALL":
            use_day_filter = False
        else:
            parsed_d = date_service.parse_date_input(df_clean)
            if parsed_d:
                target_date = parsed_d
                use_day_filter = True

    submitted_claimed_ids = set(
        VehicleInstallationPair.all_accounts.filter(
            is_deleted=False,
            order__isnull=False,
            verification_status=VehicleInstallationPair.VerificationStatus.SUBMITTED,
        ).values_list("order_id", flat=True)
    )
    active_claimed_ids = set(
        VehicleInstallationPair.all_accounts.filter(
            is_deleted=False,
            order__isnull=False,
        ).values_list("order_id", flat=True)
    )

    qs = scope.scope_orders_qs(
        InstallationOrder.objects.filter(
            status=InstallationOrder.Status.PENDING,
            is_archived=False,
        ).exclude(
            order_status__in=list(CLOSED_ORDER_STATUSES)
        )
    )
    if strict_day:
        qs = qs.filter(is_active_on_itms=True).exclude(id__in=active_claimed_ids)
    else:
        qs = qs.exclude(id__in=submitted_claimed_ids)

    if use_day_filter:
        qs = qs.filter(order_day_q(target_date))

    text_q = build_order_text_q(sq)
    if text_q is not None:
        qs = qs.filter(text_q)

    orders: List[Dict[str, Any]] = [
        {
            "id": o.id,
            "order_number": o.order_number,
            "registration_number": o.registration_number,
            "vin": o.vin,
            "warehouse_name": o.warehouse_name,
            "status": o.status,
            "order_status": o.order_status,
            "is_archived": bool(o.is_archived),
            "facility_code": getattr(o, "facility_code", "") or "AGM",
        }
        for o in qs.only(
            "id", "order_number", "registration_number", "vin", "warehouse_name",
            "status", "order_status", "is_archived", "facility_code",
        ).order_by("-id")[:safe_limit]
    ]

    # Only include unpaired closed/archived orders if explicitly requested (`include_archived=True`)
    # and an active search term was supplied.
    if include_archived and sq.kind != "EMPTY" and len(orders) < safe_limit:
        seen_ids = {o["id"] for o in orders}
        arch_qs = scope.scope_orders_qs(
            InstallationOrder.objects.filter(is_archived=True).exclude(id__in=seen_ids)
        ).exclude(id__in=submitted_claimed_ids)
        if use_day_filter:
            arch_qs = arch_qs.filter(order_day_q(target_date))
        if text_q is not None:
            arch_qs = arch_qs.filter(text_q)
        for o in arch_qs.only(
            "id", "order_number", "registration_number", "vin", "warehouse_name",
            "status", "is_archived", "facility_code",
        ).order_by("-id")[: max(10, safe_limit - len(orders))]:
            orders.append({
                "id": o.id,
                "order_number": o.order_number,
                "registration_number": o.registration_number,
                "vin": o.vin,
                "warehouse_name": o.warehouse_name,
                "status": "INSTALLED (Archived)",
                "order_status": "Installed",
                "is_archived": True,
                "facility_code": getattr(o, "facility_code", "") or "AGM",
            })

    # Live active ITMS fallback only when nothing matched locally and query is meaningful (>= 3 chars)
    if (
        not orders
        and live_if_missing
        and sq.kind != "EMPTY"
        and len(sq.compact) >= 3
        and config_service.is_itms_enabled()
    ):
        orders.extend(
            _live_lookup_orders_for_linking(
                scope,
                sq,
                use_day_filter=use_day_filter,
                target_date=target_date,
                include_archived=include_archived,
                claimed_ids=(active_claimed_ids if strict_day else submitted_claimed_ids),
            )
        )

    shift_suffix = date_service.format_date_suffix(target_date)
    orders.sort(key=lambda row: _rank_order_dict(row, sq, shift_suffix))
    return orders[:safe_limit]


def _live_lookup_orders_for_linking(
    scope: SearchScope,
    sq: SearchQuery,
    *,
    use_day_filter: bool,
    target_date: date,
    include_archived: bool,
    claimed_ids: Set[int],
) -> List[Dict[str, Any]]:
    from core.services.itms_web_client import get_web_client

    results: List[Dict[str, Any]] = []
    client = get_web_client(user=scope.user)
    if not client.session_store.session.is_cookie_valid():
        return results

    acc_key = re.sub(r"[^a-z0-9@._-]", "", (client.session_store.session.user_email or "anon").lower())
    cache_key = f"close:search_live:{acc_key}:{sq.compact}:{int(include_archived)}"
    if cache.get(cache_key) == "empty":
        return results

    try:
        term = sq.spaced_plate or sq.raw
        live_res = client.fetch_installation_orders(page=1, search_params=term, archive=False)
        matched_rows = [r for r in (live_res.get("orders") or []) if _live_order_matches_query(r, sq)]
        if matched_rows:
            client.sync_orders_to_local_db(matched_rows)
            order_nums = [r.get("order_number") for r in matched_rows if r.get("order_number")]
            for o in InstallationOrder.objects.filter(order_number__in=order_nums):
                if o.id in claimed_ids:
                    continue
                if not scope.order_in_scope(o):
                    continue
                if use_day_filter and not _order_matches_day(o, target_date):
                    continue
                results.append({
                    "id": o.id,
                    "order_number": o.order_number,
                    "registration_number": o.registration_number,
                    "vin": o.vin,
                    "warehouse_name": o.warehouse_name,
                    "status": o.status,
                    "order_status": o.order_status,
                    "is_archived": bool(o.is_archived),
                    "facility_code": getattr(o, "facility_code", "") or "AGM",
                })
        elif include_archived:
            live_info = client.fetch_order_info(sq.raw, download_photos=False)
            if live_info.get("success") and _live_order_matches_query(live_info, sq):
                client.sync_order_info_to_local_db(live_info, order_uuid=live_info.get("order_uuid", ""))
                o = InstallationOrder.objects.filter(order_number=live_info.get("order_number")).first()
                if o and o.id not in claimed_ids and scope.order_in_scope(o):
                    if not use_day_filter or _order_matches_day(o, target_date):
                        results.append({
                            "id": o.id,
                            "order_number": o.order_number,
                            "registration_number": o.registration_number,
                            "vin": o.vin,
                            "warehouse_name": o.warehouse_name,
                            "status": "INSTALLED (Archived)" if o.is_archived else o.status,
                            "order_status": o.order_status,
                            "is_archived": bool(o.is_archived),
                            "facility_code": getattr(o, "facility_code", "") or "AGM",
                        })
        if not results:
            cache.set(cache_key, "empty", LIVE_SEARCH_CACHE_SECONDS)
    except Exception as exc:
        logger.debug("Live order search lookup note for '%s': %s", sq.raw, exc)
    return results


def search_explorer(
    scope: SearchScope,
    *,
    tab: str = "active",
    query: str = "",
    source: str = "auto",
    date_filter: Optional[str] = None,
    page: int = 1,
    limit: int = 20,
) -> Dict[str, Any]:
    """
    Unified backend for ITMS Explorer (/api/itms/orders/): Active Orders, Archive Orders, and Kits.
    Enforces bond scoping on local queries AND pair enrichment.
    """
    from core.services.itms_web_client import get_web_client

    tab_clean = (tab or "active").strip().lower()
    is_archive = tab_clean == "archive"
    source_clean = (source or "auto").strip().lower()
    sq = parse_search_query(query)
    safe_page = max(1, int(page or 1))
    safe_limit = min(100, max(5, int(limit or 20)))

    client = get_web_client(user=scope.user)
    session_valid = client.session_store.session.is_cookie_valid()
    should_try_live = (source_clean == "live") or (source_clean == "auto" and session_valid)

    if tab_clean == "kits":
        return _search_explorer_kits(
            scope, client, sq,
            should_try_live=should_try_live,
            session_valid=session_valid,
            source=source_clean,
            page=safe_page,
            limit=safe_limit,
        )

    if should_try_live:
        try:
            live_result = client.fetch_installation_orders(
                page=safe_page,
                search_params=(sq.spaced_plate or sq.raw) if sq.kind != "EMPTY" else None,
                archive=is_archive,
            )
            if live_result.get("success"):
                raw_orders = live_result.get("orders", [])
                try:
                    client.sync_orders_to_local_db(raw_orders)
                except Exception as exc:
                    logger.warning("Auto-sync error during orders explorer: %s", exc)

                enriched = _enrich_explorer_orders(scope, raw_orders)
                return {
                    "success": True,
                    "source": "live",
                    "tab": tab_clean,
                    "page": safe_page,
                    "count": len(enriched),
                    "has_next_page": live_result.get("has_next_page", False),
                    "summary": live_result.get("summary") or f"Live Page {safe_page} ({len(enriched)} items)",
                    "orders": enriched,
                    "itms_connected": True,
                }
            if source_clean == "live":
                return {
                    "success": False,
                    "error": live_result.get("error", "Failed to fetch orders from live ITMS."),
                    "source": "live",
                    "orders": [],
                    "itms_connected": session_valid,
                    "http_status": 502,
                }
        except Exception as exc:
            logger.exception("Error querying live ITMS orders")
            if source_clean == "live":
                return {
                    "success": False,
                    "error": f"Live ITMS connection error: {exc}",
                    "source": "live",
                    "orders": [],
                    "itms_connected": session_valid,
                    "http_status": 502,
                }

    qs = scope.scope_orders_qs(InstallationOrder.objects.filter(is_archived=is_archive))
    if date_filter and str(date_filter).strip().upper() != "ALL":
        parsed_d = date_service.parse_date_input(date_filter)
        if parsed_d:
            qs = qs.filter(order_day_q(parsed_d))
    text_q = build_order_text_q(sq)
    if text_q is not None:
        qs = qs.filter(text_q | Q(warehouse_name__icontains=sq.raw) | Q(installation_officer__icontains=sq.raw))

    total_count = qs.count()
    total_pages = max(1, math.ceil(total_count / safe_limit))
    offset = (safe_page - 1) * safe_limit
    paged = list(qs.order_by("-updated_at", "-created_at")[offset : offset + safe_limit])

    local_orders = _enrich_local_orders(scope, paged)
    return {
        "success": True,
        "source": "local",
        "tab": tab_clean,
        "page": safe_page,
        "total_count": total_count,
        "total_pages": total_pages,
        "has_next_page": safe_page < total_pages,
        "has_prev_page": safe_page > 1,
        "summary": (
            f"Showing {offset + 1} to {min(offset + len(local_orders), total_count)} of {total_count} local records"
            if total_count > 0
            else "0 records found"
        ),
        "orders": local_orders,
        "itms_connected": session_valid,
    }


def _search_explorer_kits(
    scope: SearchScope,
    client: Any,
    sq: SearchQuery,
    *,
    should_try_live: bool,
    session_valid: bool,
    source: str,
    page: int,
    limit: int,
) -> Dict[str, Any]:
    if should_try_live:
        try:
            live_result = client.fetch_installation_kits(
                page=page,
                search_params=sq.raw if sq.kind != "EMPTY" else None,
            )
            if live_result.get("success"):
                raw_kits = live_result.get("kits", [])
                try:
                    client.sync_kits_to_local_db(raw_kits)
                except Exception as exc:
                    logger.warning("Auto-sync error during kits explorer: %s", exc)
                enriched = _attach_pairs_to_kits(scope, raw_kits, is_model=False)
                return {
                    "success": True,
                    "source": "live",
                    "tab": "kits",
                    "page": page,
                    "count": len(enriched),
                    "has_next_page": live_result.get("has_next_page", False),
                    "summary": live_result.get("summary") or f"Live Page {page} ({len(enriched)} kits)",
                    "orders": enriched,
                    "kits": enriched,
                    "itms_connected": True,
                }
            if source == "live":
                return {
                    "success": False,
                    "error": live_result.get("error", "Failed to fetch installation kits from live ITMS."),
                    "source": "live",
                    "orders": [],
                    "kits": [],
                    "itms_connected": session_valid,
                    "http_status": 502,
                }
        except Exception as exc:
            logger.exception("Error querying live ITMS kits")
            if source == "live":
                return {
                    "success": False,
                    "error": f"Live ITMS kits connection error: {exc}",
                    "source": "live",
                    "orders": [],
                    "kits": [],
                    "itms_connected": session_valid,
                    "http_status": 502,
                }

    qs_kits = scope.scope_kits_qs(InstallationKit.objects.all(), allow_blank=True)
    text_q = build_kit_text_q(sq)
    if text_q is not None:
        qs_kits = qs_kits.filter(
            text_q | Q(warehouse__icontains=sq.raw) | Q(status__icontains=sq.raw)
        )

    total_count = qs_kits.count()
    total_pages = max(1, math.ceil(total_count / limit))
    offset = (page - 1) * limit
    paged = list(qs_kits.order_by("-id")[offset : offset + limit])
    local_kits = _attach_pairs_to_kits(scope, paged, is_model=True)
    summary = (
        f"Showing {offset + 1} to {min(offset + len(local_kits), total_count)} of {total_count} local kits"
        if total_count > 0
        else "0 kits found"
    )
    return {
        "success": True,
        "source": "local",
        "tab": "kits",
        "page": page,
        "total_count": total_count,
        "total_pages": total_pages,
        "has_next_page": page < total_pages,
        "has_prev_page": page > 1,
        "summary": summary,
        "orders": local_kits,
        "kits": local_kits,
        "itms_connected": session_valid,
    }


def _attach_pairs_to_kits(scope: SearchScope, kits: Sequence[Any], *, is_model: bool) -> List[Dict[str, Any]]:
    regs = []
    for k in kits:
        reg = k.registration_number if is_model else k.get("registration_number", "")
        canon = normalizer.canonicalize(reg) if reg else ""
        if canon:
            regs.append(canon)
    pairs_by_reg: Dict[str, VehicleInstallationPair] = {}
    if regs:
        pqs = scope.scope_pairs_qs(
            VehicleInstallationPair.objects.filter(
                is_deleted=False,
                registration_number_detected__in=regs,
            )
        ).only("id", "registration_number_detected", "verification_status")
        for p in pqs:
            if p.registration_number_detected and p.registration_number_detected not in pairs_by_reg:
                pairs_by_reg[p.registration_number_detected] = p

    out = []
    for k in kits:
        d = k.to_dict() if is_model else dict(k)
        canon = normalizer.canonicalize(d.get("registration_number", "")) if d.get("registration_number") else ""
        pair = pairs_by_reg.get(canon) if canon else None
        d["matched_pair_id"] = pair.id if pair else None
        d["verification_status"] = pair.verification_status if pair else None
        out.append(d)
    return out


def _enrich_explorer_orders(scope: SearchScope, raw_orders: Sequence[Dict[str, Any]]) -> List[Dict[str, Any]]:
    order_nums = [o.get("order_number") for o in raw_orders if o.get("order_number")]
    canon_regs = [
        normalizer.canonicalize(o.get("registration_number", ""))
        for o in raw_orders
        if o.get("registration_number")
    ]
    canon_regs = [r for r in canon_regs if r]

    pairs_by_num: Dict[str, VehicleInstallationPair] = {}
    pairs_by_reg: Dict[str, VehicleInstallationPair] = {}
    if order_nums or canon_regs:
        pf = Q()
        if order_nums:
            pf |= Q(order__order_number__in=order_nums)
        if canon_regs:
            pf |= Q(registration_number_detected__in=canon_regs)
        pqs = scope.scope_pairs_qs(
            VehicleInstallationPair.objects.filter(is_deleted=False).filter(pf)
        ).select_related("order").only("id", "order__order_number", "registration_number_detected", "verification_status")
        for p in pqs:
            if p.order and p.order.order_number and p.order.order_number not in pairs_by_num:
                pairs_by_num[p.order.order_number] = p
            if p.registration_number_detected and p.registration_number_detected not in pairs_by_reg:
                pairs_by_reg[p.registration_number_detected] = p

    cached_by_num = {
        loc.order_number: loc
        for loc in scope.scope_orders_qs(InstallationOrder.objects.filter(order_number__in=order_nums))
    }
    enriched = []
    for o in raw_orders:
        order_num = o.get("order_number", "")
        canon = normalizer.canonicalize(o.get("registration_number", "")) if o.get("registration_number") else ""
        pair = (pairs_by_num.get(order_num) if order_num else None) or (pairs_by_reg.get(canon) if canon else None)
        d = dict(o)
        d["matched_pair_id"] = pair.id if pair else None
        d["verification_status"] = pair.verification_status if pair else None
        cached = cached_by_num.get(order_num)
        if cached:
            has_ph = bool(cached.front_photo_url or cached.rear_photo_url or cached.photos_json)
            d["has_photos"] = has_ph
            if has_ph:
                d["photos"] = cached.photos_json or (
                    ([{"label": "Front Plate", "url": cached.front_photo_url, "orientation": "FRONT"}] if cached.front_photo_url else [])
                    + ([{"label": "Rear Plate", "url": cached.rear_photo_url, "orientation": "REAR"}] if cached.rear_photo_url else [])
                )
                d["hardware"] = {
                    "gps_tracker_id": cached.gps_tracker_id,
                    "front_beacon_id": cached.front_beacon_id,
                    "rear_beacon_id": cached.rear_beacon_id,
                    "front_plate_serial": cached.front_plate_serial,
                    "rear_plate_serial": cached.rear_plate_serial,
                }
        enriched.append(d)
    return enriched


def _enrich_local_orders(scope: SearchScope, orders: Sequence[InstallationOrder]) -> List[Dict[str, Any]]:
    order_ids = [o.id for o in orders]
    regs = [o.registration_number for o in orders if o.registration_number]
    pairs_by_oid: Dict[int, VehicleInstallationPair] = {}
    pairs_by_reg: Dict[str, VehicleInstallationPair] = {}
    if order_ids or regs:
        pf = Q()
        if order_ids:
            pf |= Q(order_id__in=order_ids)
        if regs:
            pf |= Q(registration_number_detected__in=regs)
        pqs = scope.scope_pairs_qs(
            VehicleInstallationPair.objects.filter(is_deleted=False).filter(pf)
        ).only("id", "order_id", "registration_number_detected", "verification_status")
        for p in pqs:
            if p.order_id and p.order_id not in pairs_by_oid:
                pairs_by_oid[p.order_id] = p
            if p.registration_number_detected and p.registration_number_detected not in pairs_by_reg:
                pairs_by_reg[p.registration_number_detected] = p

    out = []
    for o in orders:
        pair = pairs_by_oid.get(o.id) or (pairs_by_reg.get(o.registration_number) if o.registration_number else None)
        has_ph = bool(o.front_photo_url or o.rear_photo_url or o.photos_json)
        out.append({
            "id": o.id,
            "order_number": o.order_number,
            "registration_number": o.registration_number,
            "vin": o.vin,
            "old_registration_number": o.old_registration_number or "",
            "sales_order": o.sales_order,
            "service_type": o.service_type,
            "warehouse": o.warehouse_name,
            "officer": o.installation_officer,
            "installation_date": o.installation_date,
            "order_status": o.order_status or o.status,
            "status": o.order_status or o.status,
            "registration_status": o.registration_status,
            "is_archived": o.is_archived,
            "itms_stage": o.itms_stage,
            "order_key": o.itms_order_uuid,
            "detail_url": o.itms_action_url,
            "matched_pair_id": pair.id if pair else None,
            "verification_status": pair.verification_status if pair else None,
            "has_photos": has_ph,
            "has_tracker": bool(o.gps_tracker_id),
            "front_photo_url": o.front_photo_url,
            "rear_photo_url": o.rear_photo_url,
            "photos": o.photos_json or (
                ([{"label": "Front Plate", "url": o.front_photo_url, "orientation": "FRONT"}] if o.front_photo_url else [])
                + ([{"label": "Rear Plate", "url": o.rear_photo_url, "orientation": "REAR"}] if o.rear_photo_url else [])
            ),
            "hardware": {
                "gps_tracker_id": o.gps_tracker_id,
                "front_beacon_id": o.front_beacon_id,
                "rear_beacon_id": o.rear_beacon_id,
                "front_plate_serial": o.front_plate_serial,
                "front_plate_type": o.front_plate_type,
                "rear_plate_serial": o.rear_plate_serial,
                "rear_plate_type": o.rear_plate_type,
            },
        })
    return out


def search_kits(
    scope: SearchScope,
    *,
    query: str = "",
    status: str = "",
    warehouse: str = "",
    limit: int = 100,
) -> Tuple[int, List[Dict[str, Any]]]:
    """Bond-scoped InstallationKit search used by Stock Kits & /api/itms/kits/."""
    sq = parse_search_query(query)
    qs = scope.scope_kits_qs(InstallationKit.objects.all(), allow_blank=False)
    if status:
        qs = qs.filter(status=status)
    if warehouse:
        qs = qs.filter(warehouse__icontains=warehouse)
    text_q = build_kit_text_q(sq)
    if text_q is not None:
        qs = qs.filter(text_q)
    qs = qs.order_by("-created_date", "-id")
    return qs.count(), [k.to_dict() for k in qs[: max(1, min(500, int(limit or 100)))]]


def find_local_order_for_detail(scope: SearchScope, ident: str) -> Optional[InstallationOrder]:
    sq = parse_search_query(ident)
    if sq.kind == "EMPTY":
        return None
    qs = scope.scope_orders_qs(InstallationOrder.objects.all())
    cond = Q(order_number__iexact=sq.raw) | Q(itms_order_uuid__iexact=sq.raw)
    if sq.plate_canonical:
        cond |= Q(registration_number__iexact=sq.plate_canonical)
    if sq.spaced_plate:
        cond |= Q(registration_number__iexact=sq.spaced_plate)
    if sq.allow_vin_serial:
        cond |= Q(vin__iexact=sq.raw)
    return qs.filter(cond).first()


def find_local_kit_for_detail(scope: SearchScope, ident: str) -> Optional[InstallationKit]:
    sq = parse_search_query(ident)
    if sq.kind == "EMPTY":
        return None
    qs = scope.scope_kits_qs(InstallationKit.objects.all(), allow_blank=True)
    cond = Q(kit_code__iexact=sq.raw) | Q(kit_uuid__iexact=sq.raw)
    if sq.plate_canonical:
        cond |= Q(registration_number__iexact=sq.plate_canonical) | Q(kit_code__iexact=f"IK-{sq.plate_canonical}")
    if sq.spaced_plate:
        cond |= Q(registration_number__iexact=sq.spaced_plate)
    return qs.filter(cond).first()


def build_image_text_q(raw_query: str) -> Optional[Q]:
    """Canonical-plate aware EvidenceImage filter for Photos explorer."""
    sq = parse_search_query(raw_query)
    if sq.kind == "EMPTY":
        return None
    cond = (
        Q(detected_plate__icontains=sq.raw)
        | Q(order_guided_plate__icontains=sq.raw)
        | Q(original_source_path__icontains=sq.raw)
        | Q(batch__batch_id__icontains=sq.raw)
        | Q(batch__account_email__icontains=sq.raw)
        | Q(batch__source_label__icontains=sq.raw)
    )
    if sq.compact and sq.compact != sq.raw.upper():
        cond |= Q(detected_plate__icontains=sq.compact) | Q(order_guided_plate__icontains=sq.compact)
    if sq.plate_canonical and sq.plate_canonical not in (sq.raw.upper(), sq.compact):
        cond |= Q(detected_plate__icontains=sq.plate_canonical) | Q(order_guided_plate__icontains=sq.plate_canonical)
    return cond


def filter_history_logs_and_pairs(
    logs_qs: QuerySet,
    pairs_qs: QuerySet,
    raw_query: str,
) -> Tuple[QuerySet, QuerySet]:
    """Server-side query filter for /api/history/ so searches reach beyond the 150-row JS slice."""
    sq = parse_search_query(raw_query)
    if sq.kind == "EMPTY":
        return logs_qs, pairs_qs

    log_q = (
        Q(message__icontains=sq.raw)
        | Q(operator_username__icontains=sq.raw)
        | Q(operator_email__icontains=sq.raw)
        | Q(simulated_token__icontains=sq.raw)
        | Q(pair__registration_number_detected__icontains=sq.raw)
        | Q(pair__order__order_number__icontains=sq.raw)
        | Q(pair__order__registration_number__icontains=sq.raw)
    )
    pair_q = (
        Q(registration_number_detected__icontains=sq.raw)
        | Q(order__order_number__icontains=sq.raw)
        | Q(order__registration_number__icontains=sq.raw)
        | Q(operator__username__icontains=sq.raw)
        | Q(operator__first_name__icontains=sq.raw)
        | Q(operator__last_name__icontains=sq.raw)
        | Q(account_email__icontains=sq.raw)
    )
    if sq.compact and sq.compact != sq.raw.upper():
        log_q |= Q(pair__registration_number_detected__icontains=sq.compact) | Q(pair__order__registration_number__icontains=sq.compact)
        pair_q |= Q(registration_number_detected__icontains=sq.compact) | Q(order__registration_number__icontains=sq.compact)
    return logs_qs.filter(log_q), pairs_qs.filter(pair_q)
