"""
Tier 1 Backoffice Support & Triage Operations.

Provides zero-login diagnostics for an operator or bond (ITMS session validity,
stuck/failed pairs, batch OCR status, and sync freshness) and step-up-audited
one-click remote repair actions (force sync orders/kits, retry failed/outbox
submissions, and re-run batch pairing/matching).
"""
from __future__ import annotations

import logging
from typing import Any, Dict, List, Optional

from django.contrib.auth.models import User
from django.db.models import Q

from core.models import (
    EvidenceImage,
    FacilitySyncMetadata,
    IngestionBatch,
    InstallationOrder,
    OperatorITMSSession,
    SubmissionAuditLog,
    VehicleInstallationPair,
)
from core.services import bond_service
from core.services.itms_web_client import get_web_client

logger = logging.getLogger(__name__)


def _resolve_support_bonds(person: User, requested_bond: str = "") -> List[str]:
    allowed = bond_service.get_user_allowed_bond_codes(person)
    req = (requested_bond or "").strip().upper()
    if allowed:
        if req and req in allowed:
            return [req]
        return sorted(allowed)
    scoped = bond_service.get_user_scoped_bond_code(person)
    if scoped:
        return [scoped]
    if req:
        return [req]
    return []


def _find_working_itms_user(person: User, bond_code: str = "") -> Optional[User]:
    """
    Prefer `person`'s own ITMS session if its cookie is valid; otherwise fall back
    to another authenticated session bound to the same `bond_code` so support can
    still sync orders/kits when a Team Leader's browser cookie expired.
    """
    sess = OperatorITMSSession.objects.filter(user=person).first()
    if sess and sess.is_cookie_valid():
        return person
    if bond_code:
        alt = (
            OperatorITMSSession.objects.select_related("user")
            .filter(is_authenticated=True, active_bond_code__iexact=bond_code)
            .order_by("-saved_at")
        )
        for cand in alt:
            if cand.is_cookie_valid() and cand.user and cand.user.is_active:
                return cand.user
    return None


def get_person_triage(person: User) -> Dict[str, Any]:
    """Collect a safe, secret-free diagnostic snapshot for `person` and their bond(s)."""
    sess = OperatorITMSSession.objects.filter(user=person).first()
    cookie_valid = bool(sess and sess.is_cookie_valid())
    if not sess:
        diagnosis = "No ITMS account connected yet. Operator must connect ITMS in Tab 2."
        tone = "muted"
    elif cookie_valid:
        diagnosis = f"ITMS session active ({sess.itms_email or 'connected'}) on {sess.active_bond_code}."
        tone = "ok"
    elif sess.is_authenticated:
        diagnosis = "ITMS cookie expired or missing. Operator needs to re-enter ITMS credentials in Tab 2."
        tone = "danger"
    else:
        diagnosis = f"ITMS disconnected ({sess.last_status_message or 'not signed in'})."
        tone = "danger"

    itms_health = {
        "has_session": sess is not None,
        "is_authenticated": bool(sess and sess.is_authenticated),
        "cookie_valid": cookie_valid,
        "itms_email": sess.itms_email if sess else "",
        "active_bond_code": sess.active_bond_code if sess else "",
        "active_bond_name": sess.active_bond_name if sess else "",
        "last_verified_at": sess.last_verified_at if sess else None,
        "last_status_message": sess.last_status_message if sess else "",
        "diagnosis": diagnosis,
        "tone": tone,
    }

    bonds = _resolve_support_bonds(person)
    pairs_qs = VehicleInstallationPair.objects.filter(is_deleted=False).select_related("order")
    if bonds:
        pairs_qs = pairs_qs.filter(Q(facility_code__in=bonds) | Q(order__facility_code__in=bonds))
    else:
        pairs_qs = pairs_qs.filter(operator=person)

    status_counts = {
        "failed": pairs_qs.filter(verification_status=VehicleInstallationPair.VerificationStatus.FAILED).count(),
        "outbox": pairs_qs.filter(verification_status=VehicleInstallationPair.VerificationStatus.OFFLINE_OUTBOX).count(),
        "conflict": pairs_qs.filter(verification_status=VehicleInstallationPair.VerificationStatus.CONFLICT).count(),
        "incomplete": pairs_qs.filter(verification_status=VehicleInstallationPair.VerificationStatus.INCOMPLETE).count(),
        "approved_ready": pairs_qs.filter(verification_status=VehicleInstallationPair.VerificationStatus.APPROVED).count(),
    }

    problem_qs = pairs_qs.filter(
        verification_status__in=[
            VehicleInstallationPair.VerificationStatus.FAILED,
            VehicleInstallationPair.VerificationStatus.OFFLINE_OUTBOX,
            VehicleInstallationPair.VerificationStatus.CONFLICT,
            VehicleInstallationPair.VerificationStatus.INCOMPLETE,
        ]
    ).order_by("-updated_at")[:20]

    problem_list = list(problem_qs)
    pair_ids = [p.id for p in problem_list]
    latest_errors: Dict[int, str] = {}
    if pair_ids:
        for log_row in (
            SubmissionAuditLog.objects.filter(pair_id__in=pair_ids, result="FAILURE")
            .order_by("-timestamp")[:60]
        ):
            if log_row.pair_id not in latest_errors:
                latest_errors[log_row.pair_id] = log_row.message

    problem_pairs = [
        {
            "id": p.id,
            "plate": p.registration_number_detected or "NO_PLATE",
            "status": p.verification_status,
            "facility_code": p.facility_code,
            "order_number": p.order.order_number if p.order else "",
            "is_complete": p.is_complete,
            "note": latest_errors.get(p.id) or p.operator_note or "",
            "updated_at": p.updated_at,
        }
        for p in problem_list
    ]

    batches_qs = IngestionBatch.objects.all()
    if bonds:
        batches_qs = batches_qs.filter(Q(facility_code__in=bonds) | Q(operator=person))
    else:
        batches_qs = batches_qs.filter(operator=person)

    recent_batches = []
    for b in batches_qs.order_by("-created_at")[:10]:
        unproc = EvidenceImage.objects.filter(
            batch=b,
            status__in=[EvidenceImage.Status.NEW, EvidenceImage.Status.PROCESSING, EvidenceImage.Status.FAILED],
        ).count()
        recent_batches.append({
            "batch_id": b.batch_id,
            "facility_code": b.facility_code,
            "ingested_count": b.ingested_count,
            "failed_count": b.failed_count,
            "unprocessed_count": unproc,
            "created_at": b.created_at,
        })

    sync_meta = []
    if bonds:
        for meta in FacilitySyncMetadata.objects.filter(facility_code__in=bonds):
            sync_meta.append({
                "facility_code": meta.facility_code,
                "warehouse_name": meta.warehouse_name,
                "last_orders_synced_at": meta.last_orders_synced_at,
                "last_kits_synced_at": meta.last_kits_synced_at,
                "total_orders": meta.total_orders,
                "total_kits": meta.total_kits,
                "orders_fresh": meta.is_orders_fresh(),
                "kits_fresh": meta.is_kits_fresh(),
            })

    return {
        "bonds": bonds,
        "itms": itms_health,
        "counts": status_counts,
        "problem_pairs": problem_pairs,
        "recent_batches": recent_batches,
        "sync_meta": sync_meta,
    }


def force_sync_orders(person: User, actor: User, reason: str, bond_code: str = "") -> Dict[str, Any]:
    """Force-sync active ITMS orders using `person`'s (or a bond peer's) valid ITMS session, then re-match pairs."""
    bonds = _resolve_support_bonds(person, bond_code)
    target_bond = bonds[0] if bonds else ""
    itms_user = _find_working_itms_user(person, target_bond)
    if not itms_user:
        return {
            "ok": False,
            "message": f"Cannot sync orders: no valid ITMS session cookie for {person.username}"
                       + (f" or bond {target_bond}." if target_bond else "."),
        }

    client = get_web_client(user=itms_user)
    res = client.fetch_installation_orders(page=1, archive=False)
    if not res.get("success"):
        return {"ok": False, "message": f"ITMS order fetch failed: {res.get('error') or res.get('message') or 'unknown error'}"}

    raw_orders = res.get("orders", [])
    client.sync_orders_to_local_db(raw_orders)

    from core.matcher import order_matcher
    unsubmitted = VehicleInstallationPair.objects.filter(is_deleted=False).exclude(
        verification_status=VehicleInstallationPair.VerificationStatus.SUBMITTED
    )
    if target_bond:
        unsubmitted = unsubmitted.filter(facility_code__iexact=target_bond)
    rematched = 0
    for pair in unsubmitted[:300]:
        order_matcher.match_pair_to_order(pair)
        rematched += 1

    return {
        "ok": True,
        "synced_orders": len(raw_orders),
        "rematched_pairs": rematched,
        "bond_code": target_bond,
        "via_user": itms_user.username,
        "message": f"Synced {len(raw_orders)} active orders (via {itms_user.username}) and re-matched {rematched} pending pair(s).",
    }


def force_sync_kits(person: User, actor: User, reason: str, bond_code: str = "") -> Dict[str, Any]:
    """Force-sync ITMS installation kits for `person`'s bond."""
    bonds = _resolve_support_bonds(person, bond_code)
    target_bond = bonds[0] if bonds else ""
    itms_user = _find_working_itms_user(person, target_bond)
    if not itms_user:
        return {
            "ok": False,
            "message": f"Cannot sync kits: no valid ITMS session cookie for {person.username}"
                       + (f" or bond {target_bond}." if target_bond else "."),
        }

    client = get_web_client(user=itms_user)
    res = client.fetch_installation_kits(page=1)
    if not res.get("success"):
        return {"ok": False, "message": f"ITMS kit fetch failed: {res.get('error') or res.get('message') or 'unknown error'}"}

    raw_kits = res.get("kits", [])
    client.sync_kits_to_local_db(raw_kits)
    return {
        "ok": True,
        "synced_kits": len(raw_kits),
        "bond_code": target_bond,
        "via_user": itms_user.username,
        "message": f"Synced {len(raw_kits)} kits (via {itms_user.username}).",
    }


def retry_failed_submissions(
    person: User,
    actor: User,
    reason: str,
    pair_id: Optional[int] = None,
    bond_code: str = "",
) -> Dict[str, Any]:
    """Retry FAILED / OFFLINE_OUTBOX (or a specific `pair_id`) submissions using the bond's ITMS session."""
    from core.services import submission_worker

    bonds = _resolve_support_bonds(person, bond_code)
    qs = VehicleInstallationPair.objects.filter(is_deleted=False, is_complete=True, order__isnull=False)
    if pair_id:
        qs = qs.filter(id=pair_id)
    else:
        qs = qs.filter(
            verification_status__in=[
                VehicleInstallationPair.VerificationStatus.FAILED,
                VehicleInstallationPair.VerificationStatus.OFFLINE_OUTBOX,
            ]
        )
    if bonds:
        qs = qs.filter(Q(facility_code__in=bonds) | Q(order__facility_code__in=bonds))
    elif not pair_id:
        qs = qs.filter(operator=person)

    targets = list(qs.order_by("id")[:25])
    if not targets:
        return {"ok": False, "retried": 0, "succeeded": 0, "failed": 0, "message": "No complete linked failed/outbox pairs found to retry."}

    # Attach support attribution on a proxy User reference for dual logging
    itms_user = _find_working_itms_user(person, bonds[0] if bonds else "") or person
    itms_user._support_actor = actor  # type: ignore[attr-defined]
    itms_user._support_reason = reason  # type: ignore[attr-defined]

    succeeded = 0
    failed = 0
    last_err = ""
    for pair in targets:
        if pair.verification_status in (
            VehicleInstallationPair.VerificationStatus.FAILED,
            VehicleInstallationPair.VerificationStatus.OFFLINE_OUTBOX,
        ):
            pair.verification_status = VehicleInstallationPair.VerificationStatus.APPROVED
            pair.save(update_fields=["verification_status"])
        outcome = submission_worker.submit_pair(pair, operator=itms_user)
        if outcome.success:
            succeeded += 1
        else:
            failed += 1
            last_err = outcome.error

    return {
        "ok": succeeded > 0 and failed == 0,
        "retried": len(targets),
        "succeeded": succeeded,
        "failed": failed,
        "last_error": last_err,
        "message": f"Retried {len(targets)} pair(s): {succeeded} succeeded, {failed} failed."
                   + (f" Last error: {last_err}" if last_err else ""),
    }


def rerun_batch_matching(person: User, actor: User, reason: str, batch_id: str = "") -> Dict[str, Any]:
    """Re-run photo pairing association and order matching for a batch or the operator's bond."""
    from core.matcher import association, order_matcher

    clean_batch = (batch_id or "").strip()
    summary = association.run_association(batch_id=clean_batch or None)
    bonds = _resolve_support_bonds(person)
    qs = VehicleInstallationPair.objects.filter(is_deleted=False).exclude(
        verification_status=VehicleInstallationPair.VerificationStatus.SUBMITTED
    )
    if clean_batch:
        qs = qs.filter(Q(front_image__batch__batch_id=clean_batch) | Q(rear_image__batch__batch_id=clean_batch))
    elif bonds:
        qs = qs.filter(facility_code__in=bonds)

    matched = 0
    for pair in qs[:300]:
        order_matcher.match_pair_to_order(pair)
        matched += 1

    return {
        "ok": True,
        "batch_id": clean_batch or "ALL",
        "complete_pairs": summary.complete_pairs,
        "incomplete_pairs": summary.incomplete,
        "rematched": matched,
        "message": f"Pairing finished ({summary.complete_pairs} complete, {summary.incomplete} incomplete); matched {matched} pair(s) against orders.",
    }
