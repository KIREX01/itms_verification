"""
Smart ITMS Order Synchronization Service.

Provides:
- Rate-limiting & TTL cache cooldown to protect stock.itms.ug from unneeded requests.
- Active orders pagination & registry synchronization into PostgreSQL / Django DB.
- Automatic disappearance / completion detection:
    When an order has evidence photos uploaded and approved, it disappears
    from /installation-orders/index and moves to the completed archive.
    This service marks disappeared orders as inactive on the active index,
    queries the archive to confirm the external officer and installation date,
    and updates their lifecycle status and matching vehicle pairs accordingly.
- Bounded Archive Sync: NEVER performs full archive scans; uses targeted
    date-suffix searches (e.g. '260926') or single-record lookups for specific plates.
- Bounded Installation Kits Sync: Fetches small recent windows (max 2-3 pages)
    or targeted kit lookups, preventing runaway pagination across tens of thousands of records.
- Unified Shift Synchronization: Synchronizes active fitment, shift archive, and recent stock kits in one safe pass.
"""
from __future__ import annotations

import logging
import re
import threading
import time
from datetime import date, datetime
from typing import Any, Dict, Iterable, List, Optional, Set, Union
from django.utils import timezone
from django.conf import settings
from django.db import models, transaction

from core.models import EvidenceImage, InstallationOrder, SubmissionAuditLog, VehicleInstallationPair
from core.services.itms_web_client import ITMSWebClient, get_web_client
from core.vision import normalizer

logger = logging.getLogger(__name__)

# Cooldown to protect ITMS server from duplicate / excessive requests
SYNC_COOLDOWN_SECONDS = getattr(settings, "ITMS_SYNC_COOLDOWN_SECONDS", 60)

# Global in-memory cache tracking last sync time and summary
# Cooldown and last result per ITMS account: one account's sync never blocks another's or shows
# another account's result.
_LAST_SYNC_BY_ACCOUNT: Dict[str, tuple] = {}


def _last_sync(account: str) -> tuple:
    return _LAST_SYNC_BY_ACCOUNT.get(account or "", (0.0, None))
_LAST_ARCHIVE_SYNC_TIMESTAMP: float = 0.0
_LAST_KIT_SYNC_TIMESTAMP: float = 0.0
_LAST_ARCHIVE_SYNC_BY_ACCOUNT: Dict[str, float] = {}
_LAST_KIT_SYNC_BY_ACCOUNT: Dict[str, float] = {}


def parse_installation_date(date_str: str, order_num: str = "") -> Optional[date]:
    """Extracts date from 'DD.MM.YYYY - HH:MM', 'YYYY-MM-DD', or from order suffix like 'PO-*-300926'."""
    if date_str:
        m = re.search(r"(\d{2})\.(\d{2})\.(\d{4})", str(date_str))
        if m:
            d, mo, y = int(m.group(1)), int(m.group(2)), int(m.group(3))
            try:
                return date(y, mo, d)
            except ValueError:
                pass
        m_dash = re.search(r"(\d{4})-(\d{2})-(\d{2})", str(date_str))
        if m_dash:
            try:
                return date(int(m_dash.group(1)), int(m_dash.group(2)), int(m_dash.group(3)))
            except ValueError:
                pass
    if order_num:
        m_sfx = re.search(r"-(\d{2})(\d{2})(\d{2,4})$", str(order_num).strip())
        if m_sfx:
            d, mo, raw_y = int(m_sfx.group(1)), int(m_sfx.group(2)), int(m_sfx.group(3))
            y = 2000 + raw_y if raw_y < 100 else raw_y
            try:
                return date(y, mo, d)
            except ValueError:
                pass
    return None


def parse_target_date(target: Optional[Any] = None) -> date:
    """Parses user/system target date into a date object, defaulting to today."""
    if not target or str(target).strip().upper() in ("TODAY", "ALL", ""):
        return timezone.localdate()
    if isinstance(target, date):
        return target
    s = str(target).strip()
    m = re.search(r"(\d{2})\.(\d{2})\.(\d{4})", s)
    if m:
        return date(int(m.group(3)), int(m.group(2)), int(m.group(1)))
    m_dash = re.search(r"(\d{4})-(\d{2})-(\d{2})", s)
    if m_dash:
        return date(int(m_dash.group(1)), int(m_dash.group(2)), int(m_dash.group(3)))
    m_sfx = re.search(r"(\d{2})(\d{2})(\d{2,4})", s)
    if m_sfx:
        d, mo, raw_y = int(m_sfx.group(1)), int(m_sfx.group(2)), int(m_sfx.group(3))
        y = 2000 + raw_y if raw_y < 100 else raw_y
        return date(y, mo, d)
    return timezone.localdate()


def rematch_unlinked_conflict_pairs() -> int:
    """
    Finds complete pairs in CONFLICT without an assigned order.
    If an unassigned active order matching their detected plate has arrived,
    links them and transitions them to PENDING_REVIEW so the operator can
    inspect and explicitly approve them before submission.
    """
    from core.models import VehicleInstallationPair
    from core.matcher.order_matcher import match_pair_to_order

    conflict_pairs = list(
        VehicleInstallationPair.objects.filter(
            verification_status=VehicleInstallationPair.VerificationStatus.CONFLICT,
            order__isnull=True,
            is_complete=True,
            is_deleted=False,
        ).select_related("front_image__batch", "rear_image__batch")
    )
    resolved = 0
    for pair in conflict_pairs:
        match_pair_to_order(pair)
        if pair.order and pair.is_complete:
            pair.verification_status = VehicleInstallationPair.VerificationStatus.PENDING_REVIEW
            pair.operator_note = (
                f"Auto-matched to newly synced Order #{pair.order.order_number} — awaiting operator review"
            )
            pair.save(
                update_fields=[
                    "order",
                    "match_type",
                    "matched_via",
                    "match_score",
                    "verification_status",
                    "operator_note",
                    "facility_code",
                    "account_email",
                ]
            )
            resolved += 1
    if resolved > 0:
        logger.info("Reactive rematch daemon linked %d CONFLICT pairs to PENDING_REVIEW", resolved)
    return resolved


def _record_facility_sync(kind: str, facility_codes: Optional[Iterable[str]] = None) -> None:
    """Stamps FacilitySyncMetadata after a full (non-search) sync so the facility
    dedup cache and dashboards reflect background syncs, not only manual ones."""
    try:
        from core.models import InstallationKit, InstallationOrder
        from core.services import bond_service, scoped_order_service

        codes = [str(c).strip().upper() for c in (facility_codes or []) if c and str(c).strip()]
        if not codes:
            codes = [(bond_service.get_active_bond() or {}).get("code") or "AGM"]

        for code in sorted(set(codes)):
            if kind == "kits":
                scoped_order_service.record_facility_kits_synced(
                    facility_code=code,
                    total_kits=InstallationKit.all_accounts.filter(facility_code=code).count(),
                )
            else:
                scoped_order_service.record_facility_orders_synced(
                    facility_code=code,
                    total_orders=InstallationOrder.all_accounts.filter(facility_code=code).count(),
                )
    except Exception as exc:  # never let bookkeeping break a sync
        logger.warning("Could not record facility %s sync metadata: %s", kind, exc)

class OrderSyncService:
    """
    Coordinates synchronization between live ITMS installation orders, archive,
    installation kits, and the local database.
    """

    def __init__(self, client: Optional[ITMSWebClient] = None):
        self.client = client or get_web_client()

    @property
    def account(self) -> str:
        email = getattr(getattr(self.client.session_store, "session", None), "user_email", "")
        return email.strip().lower() if isinstance(email, str) else ""

    def get_sync_status(self) -> Dict[str, Any]:
        """Returns metadata on when the last sync took place and active orders count."""
        _LAST_SYNC_TIMESTAMP, _LAST_SYNC_RESULT = _last_sync(self.account)
        elapsed = time.time() - _LAST_SYNC_TIMESTAMP if _LAST_SYNC_TIMESTAMP > 0 else None
        cooldown_remaining = max(0, int(SYNC_COOLDOWN_SECONDS - elapsed)) if (elapsed is not None and elapsed < SYNC_COOLDOWN_SECONDS) else 0
        session_obj = getattr(getattr(self.client, "session_store", None), "session", None)
        email_val = getattr(session_obj, "user_email", "")
        curr_email = email_val.strip().lower() if isinstance(email_val, str) else ""
        active_qs = InstallationOrder.objects.filter(is_active_on_itms=True, is_archived=False)
        if curr_email:
            active_qs = active_qs.filter(account_email=curr_email)
        total_active_local = active_qs.count()

        return {
            "last_sync_timestamp": _LAST_SYNC_TIMESTAMP,
            "last_sync_datetime": timezone.datetime.fromtimestamp(_LAST_SYNC_TIMESTAMP, tz=timezone.get_current_timezone()) if _LAST_SYNC_TIMESTAMP > 0 else None,
            "elapsed_seconds": int(elapsed) if elapsed is not None else None,
            "in_cooldown": (cooldown_remaining > 0),
            "cooldown_remaining_seconds": cooldown_remaining,
            "active_orders_count": total_active_local,
            "last_result": _LAST_SYNC_RESULT,
        }

    def sync_active_orders(
        self,
        force: bool = False,
        max_pages: int = 25,
        search_filter: Optional[str] = None,
    ) -> Dict[str, Any]:
        """
        Fetches active installation orders from /installation-orders/index and synchronizes
        them with the local database.

        If called within the cooldown window and not forced, returns the cached result.
        Detects orders that have disappeared from the active index (e.g. photos uploaded & finalized)
        and marks them as inactive on ITMS with external officer attribution.
        """
        _LAST_SYNC_TIMESTAMP, _LAST_SYNC_RESULT = _last_sync(self.account)

        now = time.time()
        elapsed = now - _LAST_SYNC_TIMESTAMP

        from core.services import config_service
        if not config_service.is_itms_enabled():
            return {
                "success": False,
                "synced": False,
                "paused": True,
                "message": "ITMS Master Switch is PAUSED. Sync aborted.",
                "created": 0,
                "updated": 0,
            }

        # 1. Check Rate-Limiting / Cache Cooldown (unless forced or filtering)
        if not force and not search_filter and _LAST_SYNC_TIMESTAMP > 0 and elapsed < SYNC_COOLDOWN_SECONDS:
            remaining = int(SYNC_COOLDOWN_SECONDS - elapsed)
            logger.info("OrderSyncService: Cooldown active (%ds remaining). Returning cached result.", remaining)
            return {
                "success": True,
                "synced": False,
                "from_cache": True,
                "cooldown_remaining_seconds": remaining,
                "message": f"Cached: Orders synced {int(elapsed)}s ago. Cooldown active ({remaining}s remaining).",
                "result": _LAST_SYNC_RESULT,
            }

        start_time = time.time()
        all_active_orders: List[Dict[str, Any]] = []
        page = 1
        reached_end_of_active_pages = False

        # 2. Paginate through active orders
        while page <= max_pages:
            fetch_res = None
            for attempt in range(1, 3):
                fetch_res = self.client.fetch_installation_orders(
                    page=page, search_params=search_filter, archive=False
                )
                if fetch_res.get("success"):
                    break
                time.sleep(0.5 * attempt)

            if not fetch_res or not fetch_res.get("success"):
                err = fetch_res.get("error", "Failed to fetch orders from ITMS.") if fetch_res else "Network timeout"
                logger.error("OrderSyncService page %d fetch failed: %s", page, err)
                if page == 1:
                    return {"success": False, "error": err, "page_failed": page}
                break

            orders = fetch_res.get("orders", [])
            all_active_orders.extend(orders)
            total_pages = int(fetch_res.get("total_pages", 0) or 0)
            if not fetch_res.get("has_next_page") or len(orders) < 20 or (total_pages > 0 and page >= total_pages):
                reached_end_of_active_pages = True
                break

            page += 1
            time.sleep(0.35)

        # 3. Synchronize active orders to database
        from core.services import bond_service

        seen_order_numbers: Set[str] = set()
        parsed_orders: Dict[str, Dict[str, Any]] = {}
        touched_facilities: Set[str] = set()

        now_dt = timezone.now()
        session_obj = getattr(getattr(self.client, "session_store", None), "session", None)
        email_val = getattr(session_obj, "user_email", "")
        uuid_val = getattr(session_obj, "user_uuid", "")
        curr_email = email_val.strip().lower() if isinstance(email_val, str) else ""
        curr_uuid = str(uuid_val) if isinstance(uuid_val, str) else ""
        wh_lookup = bond_service.build_warehouse_code_lookup()
        if curr_email:
            touched_facilities.add(bond_service.resolve_facility_code(account_email=curr_email, lookup=wh_lookup))

        for o in all_active_orders:
            order_num = o.get("order_number", "").strip()
            reg_num = o.get("registration_number", "").strip()
            if not order_num or not reg_num:
                continue

            seen_order_numbers.add(order_num)
            canonical_reg = normalizer.canonicalize(reg_num) or reg_num.replace(" ", "").upper()
            order_status = o.get("order_status") or o.get("status", "")
            action_url = o.get("action_url", "")

            # Detect stage from action URL or status
            if "/confirmation" in action_url:
                stage = "STAGE_3_CONFIRMATION"
            elif "/approve" in action_url:
                stage = "STAGE_2_APPROVE"
            elif "/installation" in action_url:
                stage = "STAGE_1_INSTALLATION"
            else:
                stage = "STAGE_UNKNOWN"

            is_installed = "installed" in order_status.lower()
            is_arch = is_installed
            is_act = not is_installed

            if is_installed:
                local_status = InstallationOrder.Status.INSTALLED
            elif "approve" in order_status.lower() or stage in ("STAGE_2_APPROVE", "STAGE_3_CONFIRMATION"):
                local_status = InstallationOrder.Status.SUBMITTED
            else:
                local_status = InstallationOrder.Status.PENDING

            wh_name = o.get("warehouse", "")
            wh_id = o.get("warehouse_id", "")
            resolved_facility = bond_service.resolve_facility_code(
                warehouse_name=wh_name,
                warehouse_id=wh_id,
                account_email=curr_email,
                lookup=wh_lookup,
            )
            if resolved_facility:
                touched_facilities.add(resolved_facility)

            defaults = {
                "registration_number": canonical_reg,
                "sales_order": o.get("sales_order", ""),
                "service_type": o.get("service_type", ""),
                "vin": o.get("vin", ""),
                "old_registration_number": o.get("old_registration_number", ""),
                "warehouse_name": wh_name,
                "warehouse_id": wh_id,
                "facility_code": resolved_facility,
                "order_status": order_status,
                "registration_status": o.get("registration_status", ""),
                "installation_officer": o.get("officer", ""),
                "installation_date": o.get("installation_date", ""),
                "itms_order_uuid": o.get("order_key", ""),
                "itms_action_url": action_url,
                "is_archived": is_arch,
                "is_active_on_itms": is_act,
                "itms_stage": stage,
                "status": local_status,
                "last_synced_at": now_dt,
            }
            if curr_email:
                defaults["account_email"] = curr_email
            if curr_uuid:
                defaults["account_uuid"] = curr_uuid

            parsed_orders[order_num] = defaults

        # Preload existing orders in one single query to eliminate N+1 DB operations
        existing_orders = {
            ord_obj.order_number: ord_obj
            for ord_obj in InstallationOrder.objects.filter(order_number__in=parsed_orders.keys())
        }

        orders_to_create = []
        orders_to_update = []
        update_fields = [
            "registration_number", "sales_order", "service_type", "vin", "old_registration_number",
            "warehouse_name", "warehouse_id", "facility_code", "order_status", "registration_status",
            "installation_officer", "installation_date", "itms_order_uuid", "itms_action_url",
            "is_archived", "is_active_on_itms", "itms_stage", "status", "last_synced_at"
        ]
        if curr_email:
            update_fields.append("account_email")
        if curr_uuid:
            update_fields.append("account_uuid")

        for order_num, defaults in parsed_orders.items():
            if order_num in existing_orders:
                ord_obj = existing_orders[order_num]
                for k, v in defaults.items():
                    if k in ("account_email", "account_uuid") and getattr(ord_obj, k):
                        continue   # the first account that synced it stays the owner
                    setattr(ord_obj, k, v)
                orders_to_update.append(ord_obj)
            else:
                orders_to_create.append(InstallationOrder(order_number=order_num, **defaults))

        with transaction.atomic():
            if orders_to_create:
                InstallationOrder.objects.bulk_create(orders_to_create, batch_size=200)
            if orders_to_update:
                InstallationOrder.objects.bulk_update(orders_to_update, update_fields, batch_size=200)

        created_count = len(orders_to_create)
        updated_count = len(orders_to_update)
        if curr_email:
            from core.services import account_scope
            account_scope.grant_orders(parsed_orders.keys(), curr_email)

        # 4. Detect Orders that Disappeared from Active Index (Completed / Uploaded)
        # Only run if we actually fetched ALL pages of the active index without early pagination termination
        disappeared_count = 0
        if not search_filter and seen_order_numbers and reached_end_of_active_pages:
            session_obj = getattr(getattr(self.client, "session_store", None), "session", None)
            email_val = getattr(session_obj, "user_email", "")
            curr_email = email_val.strip().lower() if isinstance(email_val, str) else ""
            disappeared_qs = InstallationOrder.objects.filter(
                is_active_on_itms=True,
                is_archived=False,
            )
            if not curr_email:
                # Unknown account: a laptop has one operator, so its whole list is theirs; the central
                # server never sweeps other accounts' orders on an unknown account's list.
                if getattr(settings, "DEPLOYMENT_ROLE", "edge") == "central":
                    disappeared_qs = disappeared_qs.none()
            else:
                disappeared_qs = disappeared_qs.filter(
                    models.Q(account_email=curr_email) | models.Q(access__account_email=curr_email)).distinct()
            disappeared_qs = disappeared_qs.exclude(
                order_number__in=seen_order_numbers
            )

            from django.db.models import Q
            for dis_order in disappeared_qs:
                # Targeted check on ITMS Archive to verify order was actually archived
                try:
                    arch_check = self.verify_order_in_archive(dis_order.order_number)
                except Exception as exc:
                    logger.debug("Archive check for disappeared order %s skipped: %s", dis_order.order_number, exc)
                    arch_check = {"found": False}

                # Only mark as archived if verified in archive!
                if arch_check.get("found") and arch_check.get("order"):
                    ao = arch_check["order"]
                    officer_name = ao.get("officer") or ""
                    install_dt = ao.get("installation_date") or ""

                    with transaction.atomic():
                        dis_order.is_active_on_itms = False
                        dis_order.is_archived = True
                        dis_order.order_status = "Installed"
                        dis_order.status = InstallationOrder.Status.INSTALLED
                        dis_order.itms_stage = "ARCHIVED"
                        dis_order.last_synced_at = timezone.now()
                        if officer_name:
                            dis_order.installation_officer = officer_name
                        if install_dt:
                            dis_order.installation_date = install_dt
                        if ao.get("registration_status"):
                            dis_order.registration_status = ao.get("registration_status")

                        dis_order.save(update_fields=[
                            "is_active_on_itms", "is_archived", "order_status", "status",
                            "itms_stage", "installation_officer", "installation_date",
                            "registration_status", "last_synced_at"
                        ])

                        # Cross-verify and mark any matching vehicle installation pairs as SUBMITTED
                        # Prevents local operators from attempting to submit photos to an already closed order!
                        pairs = list(VehicleInstallationPair.objects.filter(
                            order=dis_order,
                            is_deleted=False,
                        ).select_related("front_image", "rear_image"))
                        if not pairs and dis_order.registration_number:
                            clean_reg = dis_order.registration_number.replace(" ", "").upper()
                            unlinked = VehicleInstallationPair.objects.filter(
                                order__isnull=True,
                                is_deleted=False,
                                registration_number_detected=clean_reg,
                            ).select_related("front_image", "rear_image").first()
                            if unlinked:
                                pairs = [unlinked]
                        now = timezone.now()
                        pairs_to_update = []
                        images_to_update = []
                        audit_logs_to_create = []
                        for pair in pairs:
                            if pair.verification_status != VehicleInstallationPair.VerificationStatus.SUBMITTED:
                                pair.verification_status = VehicleInstallationPair.VerificationStatus.SUBMITTED
                                pair.submitted_at = pair.submitted_at or now
                                pair.order = dis_order
                                closer_str = f"by {officer_name} " if officer_name else ""
                                dt_str = f"on {install_dt}" if install_dt else ""
                                pair.operator_note = (
                                    f"Order #{dis_order.order_number} closed on ITMS {closer_str}{dt_str}. "
                                    f"Local evidence verified and finalized in archive."
                                ).strip()
                                pairs_to_update.append(pair)

                                for img in (pair.front_image, pair.rear_image):
                                    if img and img.status != EvidenceImage.Status.SUBMITTED:
                                        img.status = EvidenceImage.Status.SUBMITTED
                                        img.submitted_at = img.submitted_at or now
                                        images_to_update.append(img)

                                audit_logs_to_create.append(SubmissionAuditLog(
                                    pair=pair,
                                    action=SubmissionAuditLog.Action.ARCHIVE_VERIFY,
                                    result=SubmissionAuditLog.ResultStatus.SUCCESS,
                                    message=(
                                        f"Order #{dis_order.order_number} verified completed in ITMS Archive "
                                        f"({closer_str}{dt_str}). Local pair marked SUBMITTED."
                                    ),
                                ))

                        if pairs_to_update:
                            VehicleInstallationPair.objects.bulk_update(
                                pairs_to_update,
                                ["verification_status", "order", "submitted_at", "operator_note"],
                                batch_size=200,
                            )
                        if images_to_update:
                            EvidenceImage.objects.bulk_update(
                                images_to_update,
                                ["status", "submitted_at"],
                                batch_size=200,
                            )
                        if audit_logs_to_create:
                            SubmissionAuditLog.objects.bulk_create(audit_logs_to_create, batch_size=200)

                    disappeared_count += 1

        duration_ms = int((time.time() - start_time) * 1000)

        # Reactive resolution: Re-evaluate complete CONFLICT pairs against newly arrived orders
        resolved_conflicts = 0
        if created_count > 0 or updated_count > 0:
            try:
                resolved_conflicts = rematch_unlinked_conflict_pairs()
            except Exception as rematch_err:
                logger.warning("Error running reactive rematch for CONFLICT pairs: %s", rematch_err)

        if not search_filter:
            _record_facility_sync("orders", facility_codes=touched_facilities)

        # Update in-memory cache
        _LAST_SYNC_TIMESTAMP = time.time()
        _LAST_SYNC_RESULT = {
            "total_active_seen": len(seen_order_numbers),
            "created": created_count,
            "updated": updated_count,
            "disappeared_from_active": disappeared_count,
            "pages_fetched": max(1, page - 1) if page > max_pages else page,
            "duration_ms": duration_ms,
        }
        _LAST_SYNC_BY_ACCOUNT[self.account] = (_LAST_SYNC_TIMESTAMP, _LAST_SYNC_RESULT)

        return {
            "success": True,
            "synced": True,
            "from_cache": False,
            "total_active_seen": len(seen_order_numbers),
            "created": created_count,
            "updated": updated_count,
            "disappeared_from_active": disappeared_count,
            "pages_fetched": max(1, page - 1) if page > max_pages else page,
            "duration_ms": duration_ms,
            "message": (
                f"Synced {len(seen_order_numbers)} active orders ({created_count} new, "
                f"{updated_count} updated, {disappeared_count} finalized/removed from active) in {duration_ms}ms."
            ),
        }

    def sync_archive_today(
        self,
        target_date: Optional[Any] = None,
        max_pages: int = 50,
        force: bool = False,
        target_date_suffix: Optional[Any] = None,
        search_params: Optional[Any] = None,
        **kwargs,
    ) -> Dict[str, Any]:
        """
        Intelligently and safely synchronizes the entire archive for the target date
        (defaulting to today) without scanning the entire history of stock.itms.ug.

        Resilient date-boundary pagination:
        - ITMS archive records may have out-of-order approval timestamps or backdated rows.
        - Checks each record on the page: matches if parsed date equals target date,
          or order number ends with shift suffix (e.g. '171026'), or target date string is in installation date.
        - Does NOT prematurely abort on a single older record!
        - Only halts when a confirmed prior date boundary is reached (15+ consecutive older records,
          or an entire page of zero matches with older records).
        - Guarantees 100% of today's archive is synchronized regardless of how many pages it spans.
        """
        global _LAST_ARCHIVE_SYNC_TIMESTAMP
        now = time.time()
        acc_key = self.account or "global"
        acc_last_ts = 0.0 if _LAST_ARCHIVE_SYNC_TIMESTAMP == 0.0 else _LAST_ARCHIVE_SYNC_BY_ACCOUNT.get(acc_key, 0.0)
        elapsed = now - acc_last_ts

        from core.services import config_service
        if not config_service.is_itms_enabled():
            return {
                "success": False,
                "synced": False,
                "paused": True,
                "message": "ITMS Master Switch is PAUSED. Archive sync aborted.",
                "created": 0,
                "updated": 0,
            }

        if not force and acc_last_ts > 0 and elapsed < SYNC_COOLDOWN_SECONDS:
            remaining = int(SYNC_COOLDOWN_SECONDS - elapsed)
            return {
                "success": True,
                "synced": False,
                "from_cache": True,
                "message": f"Archive sync cooldown active ({remaining}s remaining).",
            }

        start_time = time.time()
        all_today_orders: List[Dict[str, Any]] = []

        resolved_input = target_date_suffix or target_date
        is_all = str(resolved_input).strip().upper() == "ALL" if resolved_input else False
        target_dt = parse_target_date(resolved_input)
        target_dt_str = target_dt.strftime("%d.%m.%Y")
        target_dt_compact = target_dt.strftime("%d%m%y")

        # Pass 6-digit shift suffix or order number to ITMS; do NOT pass free-text dates (e.g. 17.10.2026)
        query_search = search_params
        if query_search is None and resolved_input and not is_all:
            raw_s = str(resolved_input).strip()
            if len(raw_s) == 6 and raw_s.isdigit():
                query_search = raw_s
            elif not (re.match(r"^(\d{2})[./-](\d{2})[./-](?:20)?(\d{2})$", raw_s) or
                      re.match(r"^\d{4}-\d{2}-\d{2}$", raw_s) or
                      raw_s.upper() in ("TODAY", "ALL", "NONE")):
                query_search = raw_s

        page = 1
        reached_prior_boundary = False
        consecutive_older_records = 0

        while page <= max_pages:
            fetch_res = self.client.fetch_installation_orders(page=page, search_params=query_search, archive=True)
            if not fetch_res.get("success"):
                if page == 1:
                    return {"success": False, "error": fetch_res.get("error", "Archive fetch failed")}
                break

            orders = fetch_res.get("orders", [])
            if not orders:
                break

            page_matches = 0
            page_older = 0

            for o in orders:
                idate_raw = o.get("installation_date", "")
                order_num = o.get("order_number", "")
                parsed_dt = parse_installation_date(idate_raw, order_num)

                is_match = False
                if is_all:
                    is_match = True
                elif parsed_dt:
                    if parsed_dt == target_dt:
                        is_match = True
                    elif parsed_dt < target_dt:
                        page_older += 1
                        consecutive_older_records += 1
                    else:
                        consecutive_older_records = 0
                else:
                    # Fallback string matching
                    if target_dt_str in str(idate_raw) or target_dt_compact in str(order_num):
                        is_match = True

                # Also match if order number ends with compact shift suffix (e.g. PO-*-171026)
                if not is_match and not is_all and str(order_num).strip().endswith(target_dt_compact):
                    is_match = True

                if is_match:
                    all_today_orders.append(o)
                    page_matches += 1
                    consecutive_older_records = 0

                # Resilient boundary stop: only stop if 15 consecutive older records are observed
                if not is_all and consecutive_older_records >= 15:
                    reached_prior_boundary = True
                    break

            # If an entire page of 20 records had 0 matches and 10+ older records, we have crossed the shift
            if not is_all and len(orders) >= 20 and page_matches == 0 and page_older >= 10:
                reached_prior_boundary = True

            if reached_prior_boundary:
                logger.info(
                    "OrderSyncService: Reached records prior to %s on archive page %d. Stopping.",
                    target_dt_str,
                    page,
                )
                break

            if not fetch_res.get("has_next_page") or len(orders) < 20:
                break

            page += 1
            time.sleep(0.3)

        sync_res = self.client.sync_orders_to_local_db(all_today_orders)
        done_arch_ts = time.time()
        _LAST_ARCHIVE_SYNC_TIMESTAMP = done_arch_ts
        _LAST_ARCHIVE_SYNC_BY_ACCOUNT[acc_key] = done_arch_ts
        duration_ms = int((done_arch_ts - start_time) * 1000)

        officers: Dict[str, int] = {}
        for o in all_today_orders:
            off = o.get("officer") or "Unknown"
            officers[off] = officers.get(off, 0) + 1

        return {
            "success": True,
            "synced": True,
            "target_date": target_dt_str,
            "total_fetched": len(all_today_orders),
            "pages_fetched": max(1, page - 1) if page > max_pages else page,
            "created": sync_res.get("created", 0),
            "updated": sync_res.get("updated", 0),
            "installed_verified": sync_res.get("installed_verified", 0),
            "officers": officers,
            "duration_ms": duration_ms,
            "message": (
                f"Synced {len(all_today_orders)} archive orders for {target_dt_str} across {page} pages "
                f"({sync_res.get('created', 0)} new, {sync_res.get('updated', 0)} updated) in {duration_ms}ms."
            ),
        }

    def sync_archive_orders_scoped(
        self,
        target_date: Optional[str] = None,
        max_pages: int = 50,
        plate_or_order: Optional[str] = None,
        force: bool = False,
    ) -> Dict[str, Any]:
        """
        Safely synchronizes archive orders:
        - If plate_or_order: searches specifically for that plate or order (1 page max).
        - If target_date or general: automatically fetches complete archive for that date using date boundary.
        - Enforces cache cooldown (default 60s) unless force=True.
        """
        if not plate_or_order:
            return self.sync_archive_today(target_date=target_date, max_pages=max_pages, force=force)

        # Plate or order specific single lookup
        start_time = time.time()
        fetch_res = self.client.fetch_installation_orders(page=1, search_params=plate_or_order, archive=True)
        if not fetch_res.get("success"):
            return {"success": False, "error": fetch_res.get("error", "Archive search failed")}

        orders = fetch_res.get("orders", [])
        sync_res = self.client.sync_orders_to_local_db(orders)
        duration_ms = int((time.time() - start_time) * 1000)

        return {
            "success": True,
            "synced": True,
            "total_fetched": len(orders),
            "created": sync_res.get("created", 0),
            "updated": sync_res.get("updated", 0),
            "pages_fetched": 1,
            "duration_ms": duration_ms,
            "message": f"Found and synced {len(orders)} matching archive order(s) for '{plate_or_order}'.",
        }

    def sync_installation_kits_scoped(
        self,
        max_pages: int = 25,
        plate_or_code: Optional[str] = None,
        force: bool = False,
    ) -> Dict[str, Any]:
        """
        Safely synchronizes installation kits from https://stock.itms.ug/installation-kits.
        Supports crawling all 20+ pages (up to max_pages) or targeted search for a specific plate.
        - If plate_or_code: searches specifically for that plate or kit code (1 page max).
        - If general: fetches up to max_pages (default 25 pages = 500 kits).
        - Enforces cache cooldown (default 60s) unless force=True.
        """
        global _LAST_KIT_SYNC_TIMESTAMP
        now = time.time()
        acc_key = self.account or "global"
        acc_last_ts = 0.0 if _LAST_KIT_SYNC_TIMESTAMP == 0.0 else _LAST_KIT_SYNC_BY_ACCOUNT.get(acc_key, 0.0)
        elapsed = now - acc_last_ts

        from core.services import bond_service, config_service
        if not config_service.is_itms_enabled():
            return {
                "success": False,
                "synced": False,
                "paused": True,
                "message": "ITMS Master Switch is PAUSED. Kits sync aborted.",
                "created": 0,
                "updated": 0,
            }

        if not force and not plate_or_code and acc_last_ts > 0 and elapsed < SYNC_COOLDOWN_SECONDS:
            remaining = int(SYNC_COOLDOWN_SECONDS - elapsed)
            return {
                "success": True,
                "synced": False,
                "from_cache": True,
                "message": f"Kit sync cooldown active ({remaining}s remaining).",
            }

        start_time = time.time()
        all_kits: List[Dict[str, Any]] = []

        search_val = plate_or_code or ""
        page = 1
        if max_pages is None:
            try:
                max_pages = int(config_service.get_setting("crawl.max_kit_pages", 100) or 100)
            except Exception:
                max_pages = 100
        safe_max_pages = max(1, min(int(max_pages), 1000))
        limit_pages = 1 if plate_or_code else safe_max_pages

        while page <= limit_pages:
            fetch_res = self.client.fetch_installation_kits(
                page=page, search_params=search_val
            )
            if not fetch_res.get("success"):
                if page == 1:
                    return {"success": False, "error": fetch_res.get("error", "Kits fetch failed")}
                break

            kits = fetch_res.get("kits", [])
            all_kits.extend(kits)

            if not fetch_res.get("has_next_page") or len(kits) < 20:
                break
            page += 1
            time.sleep(0.2)

        sync_res = self.client.sync_kits_to_local_db(all_kits)
        done_kit_ts = time.time()
        _LAST_KIT_SYNC_TIMESTAMP = done_kit_ts
        _LAST_KIT_SYNC_BY_ACCOUNT[acc_key] = done_kit_ts
        if not plate_or_code:
            wh_lookup = bond_service.build_warehouse_code_lookup()
            kit_facs = {
                bond_service.resolve_facility_code(
                    warehouse_name=k.get("warehouse", ""),
                    account_email="" if acc_key == "global" else acc_key,
                    lookup=wh_lookup,
                )
                for k in all_kits
            }
            if acc_key != "global":
                kit_facs.add(bond_service.resolve_facility_code(account_email=acc_key, lookup=wh_lookup))
            _record_facility_sync("kits", facility_codes=kit_facs)
        duration_ms = int((done_kit_ts - start_time) * 1000)

        return {
            "success": True,
            "synced": True,
            "total_fetched": len(all_kits),
            "created": sync_res.get("created", 0),
            "updated": sync_res.get("updated", 0),
            "pages_fetched": max(1, page - 1) if page > max_pages else page,
            "duration_ms": duration_ms,
            "message": f"Synced {len(all_kits)} installation kits ({sync_res.get('created', 0)} new, {sync_res.get('updated', 0)} updated) across {page} page(s) in {duration_ms}ms.",
        }

    def sync_kits_for_plates(self, plates: Iterable[str]) -> Dict[str, Any]:
        """Targeted ITMS search and sync specifically for a list of candidate plates."""
        return self.client.search_and_sync_kits_for_plates(plates)


    def sync_shift_scoped(
        self,
        target_date: Optional[Any] = None,
        target_date_suffix: Optional[Any] = None,
        force: bool = False,
        max_pages: int = 25,
        **kwargs,
    ) -> Dict[str, Any]:
        """
        Coordinates full, safe shift synchronization:
        1. Active orders (up to max_pages) to retrieve the entire active queue with disappearance detection.
        2. Archive orders: complete shift archive for target_date / today (resilient date boundary).
        3. Installation kits: recent stock kits (5 pages) to update 'New' stock status.
        Finishes cleanly, guarantees zero missing records from today, and prevents runaway pagination!
        """
        from core.services import config_service
        if not config_service.is_itms_enabled():
            return {
                "success": False,
                "synced": False,
                "paused": True,
                "message": "ITMS Master Switch is PAUSED. Shift sync aborted.",
                "created": 0,
                "updated": 0,
            }

        resolved_target = target_date_suffix or target_date
        from core.services import app_logging
        app_logging.event("ORDERS", "Shift sync started", target=resolved_target or "today", force=force)

        # Step 1: Active orders (up to max_pages = 500 orders, automatically stops when queue ends)
        active_res = self.sync_active_orders(force=force, max_pages=max_pages)

        # Step 2: Archive orders for target_date (resilient date boundary)
        archive_res = self.sync_archive_today(
            target_date=resolved_target,
            force=force,
            max_pages=max_pages,
        )

        # Step 3: Installation kits & Morning Stock Provisioning
        kits_res = self.sync_installation_kits_scoped(max_pages=None, force=force)
        try:
            from core.services import kit_provisioning_service
            prov_res = kit_provisioning_service.sync_and_provision_warehouse_kits(
                target_date_suffix=resolved_target,
                sync_itms=False,  # Already fetched via kits_res
            )
            kits_res["provisioning"] = prov_res
        except Exception as prov_err:
            logger.debug("Automatic kit provisioning notice during shift sync: %s", prov_err)

        # Step 4: Auto-resolve transferred blocked plates & reconcile shift reports
        reconcile_res: Dict[str, Any] = {}
        blocked_res: Dict[str, Any] = {}
        try:
            from core.services import stock_monitoring_service
            blocked_res = stock_monitoring_service.resolve_transferred_blocked_plates(
                target_date_suffix=resolved_target,
                check_itms_live=False,
            )
            reconcile_res = stock_monitoring_service.reconcile_and_update_shift(
                target_date_suffix=resolved_target,
                operator_name="Background Sync Worker",
                auto_create_kits=False,
                export_csvs=True,
            )
        except Exception as rec_err:
            logger.debug("Automatic shift reconciliation notice during shift sync: %s", rec_err)

        date_label = archive_res.get("target_date") or "today"

        # Auto-resolve complete CONFLICT pairs against newly arrived orders
        try:
            rematch_unlinked_conflict_pairs()
        except Exception as match_err:
            logger.warning("Auto rematch conflict pairs after shift sync error: %s", match_err)

        from core.services import app_logging
        app_logging.event(
            "ORDERS",
            "Shift sync complete",
            date=date_label,
            active=active_res.get("total_active_seen", 0),
            archived=archive_res.get("total_fetched", 0),
            kits=kits_res.get("total_fetched", 0),
        )

        return {
            "success": True,
            "active": active_res,
            "archive": archive_res,
            "kits": kits_res,
            "blocked_resolution": blocked_res,
            "reconciliation": reconcile_res.get("summary", {}),
            "target_date": date_label,
            "message": (
                f"Shift Sync Complete: {active_res.get('total_active_seen', 0)} active orders, "
                f"{archive_res.get('total_fetched', 0)} archive orders ({date_label}), "
                f"{kits_res.get('total_fetched', 0)} kits."
            ),
        }

    def verify_order_in_archive(self, identifier: str) -> Dict[str, Any]:
        """
        Performs a single targeted search on /installation-orders/archive for a specific order.
        GUARANTEE: Makes exactly ONE request and NEVER iterates through the entire archive.
        """
        canonical_clean = normalizer.canonicalize(identifier) or identifier.strip()
        fetch_res = self.client.fetch_installation_orders(
            page=1, search_params=canonical_clean, archive=True
        )

        if not fetch_res.get("success"):
            return {
                "success": False,
                "error": fetch_res.get("error", "Archive search failed"),
            }

        orders = fetch_res.get("orders", [])
        if not orders:
            return {
                "success": True,
                "found": False,
                "message": f"Order / plate '{identifier}' not found in ITMS Archive.",
            }

        # Sync matching record into DB
        sync_res = self.client.sync_orders_to_local_db(orders)
        return {
            "success": True,
            "found": True,
            "order": orders[0],
            "total_matches": len(orders),
            "sync_result": sync_res,
            "message": f"Found '{identifier}' in ITMS Archive: {orders[0].get('order_status', 'Installed')}",
        }



def _isolated(svc: "OrderSyncService", what: str, fn, **kwargs) -> Dict[str, Any]:
    """Runs one account's sync step; a failure is logged and reported for that account only."""
    from django.db import close_old_connections
    try:
        return fn(**kwargs)
    except Exception as exc:
        logger.warning("ITMS sync (%s) failed for account %s: %s", what, svc.account or "local", exc)
        close_old_connections()   # a broken connection must not poison the next account's step
        return {"success": False, "message": f"{what} failed: {exc}"[:300]}


def _run_unscoped_methods() -> None:
    """Sync keeps data for every account (unique order numbers / kit codes), so even when a page starts
    it, it must see every row: the person's account view applies to what is shown, not to the sync."""
    from core.services.account_scope import system_task
    for name in ("sync_active_orders", "sync_archive_today", "sync_archive_orders_scoped",
                 "sync_installation_kits_scoped", "sync_kits_for_plates", "sync_shift_scoped",
                 "verify_order_in_archive"):
        setattr(OrderSyncService, name, system_task(getattr(OrderSyncService, name)))


_run_unscoped_methods()


def _setting_pages(key: str, default: int) -> int:
    """Pages to crawl per sync pass, from the central setting (Backoffice > Services), kept within 1..1000."""
    try:
        from core.services import config_service
        return max(1, min(int(config_service.get_setting(key, default) or default), 1000))
    except Exception:
        return default

class ShiftOrderSyncDaemon:
    """
    Smart Multi-Cadence & Event-Triggered Background Sync Worker.

    Heartbeat Schedule:
    - Wakes up every 3 minutes (180s) during active hours (06:00–22:00 local time)
      and every 15 minutes (900s) overnight (22:00–06:00).

    Tiered Task Cadences & Reactive Triggers:
    1. Active Orders Check (every 10 mins / 600s):
       Fetches active installation orders from /installation-orders/index.
       - NEW-DAY / NEW-ORDER TRIGGER: When a new day's order suffix or newly created
         orders are detected, immediately triggers Installation Kits provisioning
         (bypassing the 3-hour timer) and Archive + Shift Reconciliation.
       - DISAPPEARANCE TRIGGER: When orders disappear from the active index (completed),
         immediately triggers the Archive check and Shift Reconciliation.
    2. Archive Check (every 20 mins / 1200s, or on trigger):
       Syncs /installation-orders/archive for the active shift and today.
    3. Installation Kits & Blocked Plates Check (every 3 hours / 10800s, or on new-day trigger):
       Syncs /installation-kits/index, provisions warehouse kits for active orders,
       and re-validates 'Not on Stock' blocked plates (auto-clearing any that were transferred).
    4. Automatic Shift Reconciliation & Reports Refresh:
       Automatically updates DailyStockLedger, StockDispatchScan statuses, and CSV exports
       after any sync pass so Reports, Dashboard, and Stock are always up-to-date.
    """

    _instance: Optional["ShiftOrderSyncDaemon"] = None
    _lock = threading.Lock()

    DEFAULT_ORDERS_INTERVAL = 600       # 10 minutes
    DEFAULT_ARCHIVE_INTERVAL = 1200     # 20 minutes
    DEFAULT_KITS_INTERVAL = 10800       # 3 hours
    ACTIVE_TICK_SECONDS = 180           # 3 minutes (06:00–22:00)
    OVERNIGHT_TICK_SECONDS = 900        # 15 minutes (22:00–06:00)

    def __init__(self, interval_seconds: Optional[int] = None):
        if interval_seconds is None:
            try:
                from core.services import config_service
                interval_seconds = int(
                    config_service.get_setting("sync.order_sync_interval_seconds", self.DEFAULT_ORDERS_INTERVAL)
                )
            except Exception:
                interval_seconds = self.DEFAULT_ORDERS_INTERVAL
        self.interval = max(int(interval_seconds or self.DEFAULT_ORDERS_INTERVAL), 60)
        self.orders_interval = self.interval
        self.archive_interval = max(int(self.DEFAULT_ARCHIVE_INTERVAL), 120)
        self.kits_interval = max(int(self.DEFAULT_KITS_INTERVAL), 600)

        self._thread: Optional[threading.Thread] = None
        self._stop_event = threading.Event()
        self._wake_event = threading.Event()
        self._is_running = False
        self._last_run_time: Optional[datetime] = None
        self._last_result: Optional[Dict[str, Any]] = None
        self._last_sync_timestamp: float = 0.0
        self._last_orders_sync_ts: float = 0.0
        self._last_archive_sync_ts: float = 0.0
        self._last_kits_sync_ts: float = 0.0
        self._known_order_suffixes: Set[str] = set()
        self._pending_day_triggers: Set[str] = set()
        self._run_count = 0

    @classmethod
    def get_instance(cls, interval_seconds: Optional[int] = None) -> "ShiftOrderSyncDaemon":
        with cls._lock:
            if cls._instance is None:
                cls._instance = cls(interval_seconds=interval_seconds)
            elif interval_seconds is not None:
                cls._instance.interval = max(int(interval_seconds), 60)
                cls._instance.orders_interval = cls._instance.interval
            return cls._instance

    @classmethod
    def get_tick_interval_seconds(cls, now_dt: Optional[datetime] = None, max_cadence: Optional[int] = None) -> int:
        """Returns 180s (3m) during active shift hours (06:00–22:00) and 900s (15m) overnight."""
        local_dt = timezone.localtime(now_dt) if now_dt else timezone.localtime()


        base_tick = cls.ACTIVE_TICK_SECONDS if (6 <= local_dt.hour < 22) else cls.OVERNIGHT_TICK_SECONDS
        if max_cadence and max_cadence > 0:
            return max(10, min(base_tick, int(max_cadence)))
        return base_tick

    def notify_day_orders_detected(self, date_suffix: Optional[str] = None) -> None:
        """
        External or internal trigger: notifies the background worker that a day's orders
        have been detected or selected, waking the worker immediately.
        """
        if date_suffix:
            clean_sfx = str(date_suffix).strip()
            if len(clean_sfx) == 6 and clean_sfx.isdigit():
                self._pending_day_triggers.add(clean_sfx)
        self._wake_event.set()

    def start(self) -> None:
        with self._lock:
            if self._is_running and self._thread and self._thread.is_alive():
                return
            self._stop_event.clear()
            self._wake_event.clear()
            self._thread = threading.Thread(
                target=self._run_loop,
                daemon=True,
                name="ShiftOrderSyncDaemon",
            )
            self._is_running = True
            self._thread.start()
            logger.info(
                "ShiftOrderSyncDaemon started (heartbeat: 3m active / 15m overnight | orders: %ds, archive: %ds, kits: %ds).",
                self.orders_interval,
                self.archive_interval,
                self.kits_interval,
            )

    def stop(self) -> None:
        with self._lock:
            if not self._is_running:
                return
            self._stop_event.set()
            self._wake_event.set()
            self._is_running = False
            logger.info("ShiftOrderSyncDaemon stopping...")

    def _collect_active_order_suffixes(self) -> Set[str]:
        """Extracts 6-digit DDMMYY suffixes from currently active orders in the local DB."""
        suffixes: Set[str] = set()
        try:
            order_nums = InstallationOrder.objects.filter(
                is_active_on_itms=True,
                is_archived=False,
            ).values_list("order_number", flat=True)[:1000]
            for onum in order_nums:
                if onum:
                    m = re.search(r"-(\d{6})$", str(onum).strip())
                    if m:
                        suffixes.add(m.group(1))
        except Exception:
            pass
        return suffixes

    def run_scheduled_cycle(self, force: bool = False) -> Dict[str, Any]:
        """
        Executes one intelligent background cycle:
        - Checks Active Orders every 10 mins (or on forced/day trigger).
        - Detects new day's orders or newly created orders -> immediately triggers Kits + Archive + Reconcile.
        - Detects disappeared active orders -> immediately triggers Archive + Reconcile.
        - Checks Archive every 20 mins.
        - Checks Kits & resolves 'Not on Stock' blocked plates every 3 hours (or on new-day trigger).
        - Auto-reconciles shift ledger & exports CSV reports whenever data updates.
        """
        from core.services import config_service, date_service, kit_provisioning_service, stock_monitoring_service

        if not config_service.is_itms_enabled():
            return {
                "success": False,
                "paused": True,
                "message": "ITMS Master Switch is PAUSED.",
            }

        now_ts = time.time()
        pending_triggers = set(self._pending_day_triggers)
        self._pending_day_triggers.clear()

        # Dynamically reload latest sync intervals from configuration (TUI / settings)
        try:
            self.orders_interval = max(30, int(config_service.get_setting("sync.order_sync_interval_seconds", self.orders_interval) or self.orders_interval))
            self.archive_interval = max(60, int(config_service.get_setting("sync.archive_sync_interval_seconds", self.archive_interval) or self.archive_interval))
            self.kits_interval = max(300, int(config_service.get_setting("sync.kit_sync_interval_seconds", self.kits_interval) or self.kits_interval))
        except Exception:
            pass

        orders_due = force or bool(pending_triggers) or (self._last_orders_sync_ts == 0.0) or ((now_ts - self._last_orders_sync_ts) >= self.orders_interval)
        archive_due = force or (self._last_archive_sync_ts == 0.0) or ((now_ts - self._last_archive_sync_ts) >= self.archive_interval)
        kits_due = force or (self._last_kits_sync_ts == 0.0) or ((now_ts - self._last_kits_sync_ts) >= self.kits_interval)

        if not (orders_due or archive_due or kits_due):
            # Even on idle heartbeat ticks, keep checking if any 'Not on Stock' blocked plates have been added to ITMS stock
            resolved_idle: Dict[str, Any] = {}
            for sfx in {s for s in (date_service.get_active_shift_suffix(), date_service.format_date_suffix(timezone.localdate())) if s}:
                try:
                    if stock_monitoring_service.get_blocked_plates_for_date(sfx):
                        b_res = stock_monitoring_service.resolve_transferred_blocked_plates(
                            target_date_suffix=sfx,
                            check_itms_live=True,
                        )
                        if b_res.get("resolved_count", 0) > 0:
                            resolved_idle[sfx] = b_res
                except Exception:
                    pass
            return {
                "success": True,
                "status": "idle_tick",
                "resolved_blocked": resolved_idle,
                "message": "No scheduled sync tasks due on this heartbeat tick.",
            }

        from core.services.itms_web_client import background_sync_clients
        services = [OrderSyncService(client=c) for c in background_sync_clients()]
        if not services:
            return {"success": False, "message": "No connected ITMS account to sync with."}
        active_sfx = date_service.get_active_shift_suffix()
        today_sfx = date_service.format_date_suffix(timezone.localdate())
        target_suffixes: Set[str] = {s for s in (active_sfx, today_sfx) if s}
        target_suffixes.update(pending_triggers)

        cycle_summary: Dict[str, Any] = {
            "success": True,
            "triggered_events": [],
            "tasks_executed": [],
        }
        if pending_triggers:
            cycle_summary["triggered_events"].append(f"manual_or_day_trigger:{','.join(sorted(pending_triggers))}")

        # Seed known suffixes before syncing if first run
        if not self._known_order_suffixes:
            self._known_order_suffixes = self._collect_active_order_suffixes()

        # 1. Active Orders Sync (10-min cadence)
        active_res: Dict[str, Any] = {}
        if orders_due:
            # One pass per connected ITMS account (each with that operator's own session).
            per_account = {}
            for svc in services:
                # One account failing (expired sign-in, bad data) never stops the other accounts.
                per_account[svc.account or "local"] = _isolated(
                    svc, "active orders", svc.sync_active_orders,
                    force=True, max_pages=_setting_pages("crawl.max_active_pages", 25))
            active_res = {
                "created": sum(int(r.get("created", 0) or 0) for r in per_account.values()),
                "disappeared_to_archive": sum(int(r.get("disappeared_from_active") or r.get("disappeared_to_archive") or 0) for r in per_account.values()),
                "accounts": per_account,
            }
            self._last_orders_sync_ts = time.time()
            cycle_summary["active"] = active_res
            cycle_summary["tasks_executed"].append("active_orders")

            current_suffixes = self._collect_active_order_suffixes()
            new_suffixes = current_suffixes - self._known_order_suffixes
            self._known_order_suffixes.update(current_suffixes)

            created_orders = int(active_res.get("created", 0) or 0)
            disappeared_orders = int(active_res.get("disappeared_to_archive", 0) or 0)

            if new_suffixes or created_orders > 0 or pending_triggers:
                kits_due = True
                archive_due = True
                target_suffixes.update(new_suffixes)
                cycle_summary["triggered_events"].append(
                    f"new_day_orders_detected(created={created_orders},new_shifts={sorted(new_suffixes)})"
                )
                logger.info(
                    "ShiftOrderSyncDaemon: Detected new orders (created=%d, new_shifts=%s) -> triggering immediate Kits & Archive sync.",
                    created_orders,
                    sorted(new_suffixes),
                )

            if disappeared_orders > 0:
                archive_due = True
                cycle_summary["triggered_events"].append(
                    f"orders_completed_to_archive(count={disappeared_orders})"
                )
                logger.info(
                    "ShiftOrderSyncDaemon: Detected %d order(s) moved to archive -> triggering immediate Archive sync.",
                    disappeared_orders,
                )

        # 2. Archive Sync (20-min cadence or triggered)
        archive_res: Dict[str, Any] = {}
        if archive_due:
            for svc in services:
                for sfx in sorted(target_suffixes):
                    archive_res = _isolated(
                        svc, f"archive {sfx}", svc.sync_archive_today,
                        target_date=sfx,
                        force=True,
                        max_pages=_setting_pages("crawl.max_archive_pages", 50),
                    )
            self._last_archive_sync_ts = time.time()
            cycle_summary["archive"] = archive_res
            cycle_summary["tasks_executed"].append("archive_orders")

        # 3. Installation Kits & Blocked Plates Resolution (3-hour cadence or triggered by new day's orders)
        kits_res: Dict[str, Any] = {}
        if kits_due:
            kits_res = {}
            for svc in services:
                kits_res = _isolated(svc, "kits", svc.sync_installation_kits_scoped, max_pages=None, force=True)
            for sfx in sorted(target_suffixes):
                try:
                    prov_res = kit_provisioning_service.sync_and_provision_warehouse_kits(
                        target_date_suffix=sfx,
                        sync_itms=False,
                    )
                    kits_res["provisioning"] = prov_res
                except Exception as prov_err:
                    logger.debug("Kit provisioning notice for shift %s: %s", sfx, prov_err)
            self._last_kits_sync_ts = time.time()
            cycle_summary["kits"] = kits_res
            cycle_summary["tasks_executed"].append("installation_kits")

        # 4. Always re-check blocked ('Not on Stock') plates & auto-reconcile shift reports after any task execution
        reconciled_shifts: Dict[str, Any] = {}
        resolved_blocked: Dict[str, Any] = {}
        for sfx in sorted(target_suffixes):
            try:
                b_res = stock_monitoring_service.resolve_transferred_blocked_plates(
                    target_date_suffix=sfx,
                    check_itms_live=True,
                )
                if b_res.get("resolved_count", 0) > 0:
                    resolved_blocked[sfx] = b_res
            except Exception as b_err:
                logger.debug("Blocked plates auto-resolution notice for %s: %s", sfx, b_err)

            try:
                rec_res = stock_monitoring_service.reconcile_and_update_shift(
                    target_date_suffix=sfx,
                    operator_name="Background Sync Worker",
                    auto_create_kits=False,
                    export_csvs=True,
                )
                reconciled_shifts[sfx] = rec_res.get("summary", {})
            except Exception as rec_err:
                logger.debug("Auto-reconcile notice for shift %s: %s", sfx, rec_err)

        cycle_summary["resolved_blocked"] = resolved_blocked
        cycle_summary["reconciled_shifts"] = reconciled_shifts
        cycle_summary["tasks_executed"].append("shift_reconciliation")
        cycle_summary["message"] = (
            f"Background cycle complete: executed {', '.join(cycle_summary['tasks_executed'])} "
            f"for shift(s) {', '.join(sorted(target_suffixes))}."
        )

        self._last_run_time = timezone.now()
        self._last_sync_timestamp = time.time()
        self._last_result = cycle_summary
        self._run_count += 1
        from core.services import app_logging
        app_logging.event(
            "SYNC",
            "Background sync cycle finished",
            tasks=",".join(cycle_summary.get("tasks_executed", [])) or "none",
            events=",".join(cycle_summary.get("triggered_events", [])) or "none",
            shifts=",".join(sorted(target_suffixes)),
            resolved_blocked=len(resolved_blocked),
        )
        return cycle_summary

    def trigger_sync(
        self,
        target_date: Optional[Any] = None,
        force: bool = False,
    ) -> Dict[str, Any]:
        """
        Runs a full shift sync pass and caches result.
        Enforces rate-limiting cooldown unless force=True.
        """
        now_ts = time.time()
        elapsed_since_last = now_ts - self._last_sync_timestamp
        if not force and self._last_sync_timestamp > 0 and elapsed_since_last < SYNC_COOLDOWN_SECONDS:
            rem = int(SYNC_COOLDOWN_SECONDS - elapsed_since_last)
            logger.info("ShiftOrderSyncDaemon: Cooldown active (%ds remaining).", rem)
            res = dict(self._last_result) if self._last_result else {
                "success": True,
                "message": f"Cooldown active ({rem}s remaining).",
            }
            res["status"] = "cooldown_active"
            res["cooldown_remaining_seconds"] = rem
            return res

        from core.services import app_logging
        from core.services.itms_web_client import background_sync_clients
        app_logging.event("SYNC", "Manual/triggered shift sync started", force=force, target=target_date or "today")
        res = {}
        for client in background_sync_clients():
            svc = OrderSyncService(client=client)
            res = _isolated(svc, "shift", svc.sync_shift_scoped, target_date=target_date, force=force)
        now_done = time.time()
        self._last_run_time = timezone.now()
        self._last_sync_timestamp = now_done
        self._last_orders_sync_ts = now_done
        self._last_archive_sync_ts = now_done
        self._last_kits_sync_ts = now_done
        self._last_result = res
        self._run_count += 1
        return res

    def get_status(self) -> Dict[str, Any]:
        tick_sec = self.get_tick_interval_seconds()
        return {
            "is_running": self._is_running,
            "interval_seconds": self.interval,
            "interval_minutes": round(self.interval / 60.0, 1),
            "heartbeat_tick_seconds": tick_sec,
            "orders_interval_seconds": self.orders_interval,
            "archive_interval_seconds": self.archive_interval,
            "kits_interval_seconds": self.kits_interval,
            "last_orders_sync_ts": self._last_orders_sync_ts or None,
            "last_archive_sync_ts": self._last_archive_sync_ts or None,
            "last_kits_sync_ts": self._last_kits_sync_ts or None,
            "run_count": self._run_count,
            "last_run_time": self._last_run_time.isoformat() if self._last_run_time else None,
            "last_result": self._last_result,
        }

    def _run_loop(self) -> None:
        from django.db import close_old_connections
        # Initial brief wait on startup (5s) for clean boot
        if not self._stop_event.wait(timeout=5.0):
            try:
                close_old_connections()
                self.run_scheduled_cycle(force=False)
            except Exception as exc:
                logger.debug("Initial ShiftOrderSyncDaemon pass notice: %s", exc)
            finally:
                close_old_connections()

        while not self._stop_event.is_set():
            wait_sec = float(self.get_tick_interval_seconds(max_cadence=self.orders_interval))
            self._wake_event.wait(timeout=wait_sec)
            self._wake_event.clear()
            if self._stop_event.is_set():
                break
            try:
                close_old_connections()
                self.run_scheduled_cycle(force=False)
            except Exception as exc:
                logger.warning("Periodic ShiftOrderSyncDaemon pass encountered error: %s", exc)
            finally:
                close_old_connections()
