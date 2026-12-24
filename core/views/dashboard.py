"""
Operator Web Dashboard, metrics, stats, totals, and audit history.
"""
import logging

from django.contrib.auth.decorators import login_required
from django.db.models import Count, Q
from django.http import HttpRequest, HttpResponse, JsonResponse
from django.shortcuts import redirect, render
from django.utils import timezone
from django.views.decorators.http import require_GET

from core.models import (
    EvidenceImage,
    IngestionBatch,
    InstallationOrder,
    SubmissionAuditLog,
    VehicleInstallationPair,
)
from core.services import auth_service, bond_service, config_service, date_service, device_service
from core.version import __version__

logger = logging.getLogger(__name__)


@login_required(login_url="/login/")
def dashboard_view(request: HttpRequest) -> HttpResponse:
    """
    Renders the primary Operator Console (Single-Page Web Application).
    Provides all tools needed to review evidence, match plates, and submit to ITMS.
    Loads desktop console by default; routes to mobile only if explicitly requested.
    """
    if request.GET.get("view", "").lower().strip() == "mobile":
        return redirect("core:mobile_companion")

    is_mobile = device_service.is_mobile_device(request)
    device_type = device_service.get_client_device_type(request)

    db_info = config_service.get_active_database_info()
    dry_run = config_service.is_dry_run_mode(True)
    dry_run_locked = config_service.is_dry_run_enforced_by_backoffice()
    itms_status = auth_service.get_itms_status(user=request.user)

    context = {
        "app_title": "CLOSE Copilot",
        "current_user": request.user,
        "database_display": db_info.get("display", "SQLite"),
        "database_badge": db_info.get("badge", "SQLite"),
        "dry_run": dry_run,
        "dry_run_locked": dry_run_locked,
        "itms_status": itms_status,
        "total_orders": InstallationOrder.objects.count(),
        "total_pairs": VehicleInstallationPair.objects.count(),
        "app_version": __version__,
        "user_settings": config_service.get_user_settings(),
        "developer_settings": config_service.get_developer_settings(),
        "developer_mode": config_service.is_developer_mode(),
        "active_bond": bond_service.get_user_active_bond(request.user),
        "available_bonds": bond_service.get_user_allowed_warehouses(request.user),
        "is_mobile_device": is_mobile,
        "device_type": device_type,
    }
    return render(request, "core/dashboard.html", context)


@require_GET
def api_stats(request: HttpRequest) -> JsonResponse:
    """Returns real-time operational summary metrics for the header ribbon and dashboard."""
    if not (request.user and getattr(request.user, "is_authenticated", False)):
        return JsonResponse({"success": False, "error": "Authentication required.", "code": "AUTHENTICATION_REQUIRED"}, status=401)

    today = date_service.get_active_shift_date()  # the person's working day

    from core.views.pairs import _request_facility, _scope_pairs_to_facility
    facility_code = _request_facility(request)

    orders_base = InstallationOrder.objects.all()
    batches_base = IngestionBatch.objects.all()
    if facility_code:
        orders_base = orders_base.filter(facility_code__iexact=facility_code)
        batches_base = batches_base.filter(facility_code__iexact=facility_code)
    # EvidenceImage has no AccountScopedManager, so scope through visible batches
    images_base = EvidenceImage.objects.filter(batch__in=batches_base)
    pairs_base = _scope_pairs_to_facility(
        VehicleInstallationPair.objects.filter(is_deleted=False), facility_code
    )
    if facility_code:
        pairs_base = VehicleInstallationPair.objects.filter(id__in=pairs_base.values("id"))

    total_orders = orders_base.count()
    pending_orders = orders_base.filter(status=InstallationOrder.Status.PENDING).count()
    issue_filter = Q(
        verification_status__in=[
            VehicleInstallationPair.VerificationStatus.INCOMPLETE,
            VehicleInstallationPair.VerificationStatus.CONFLICT,
            VehicleInstallationPair.VerificationStatus.UNREGISTERED,
            VehicleInstallationPair.VerificationStatus.FAILED,
            VehicleInstallationPair.VerificationStatus.OFFLINE_OUTBOX,
        ]
    )
    pair_counts = pairs_base.aggregate(
        total=Count("id"),
        pending_review=Count("id", filter=Q(verification_status=VehicleInstallationPair.VerificationStatus.PENDING_REVIEW)),
        approved=Count("id", filter=Q(verification_status=VehicleInstallationPair.VerificationStatus.APPROVED)),
        submitted=Count("id", filter=Q(verification_status=VehicleInstallationPair.VerificationStatus.SUBMITTED)),
        issues=Count("id", filter=issue_filter),
    )
    total_pairs = pair_counts["total"]
    pending_review = pair_counts["pending_review"]
    approved = pair_counts["approved"]
    submitted = pair_counts["submitted"]
    issues = pair_counts["issues"]
    total_photos = images_base.count()
    batches_count = batches_base.count()

    today_pairs_qs = pairs_base.filter(
        Q(created_at__date=today) |
        Q(front_image__batch__created_at__date=today) |
        Q(rear_image__batch__created_at__date=today)
    )
    today_counts = today_pairs_qs.aggregate(
        total=Count("id"),
        pending_review=Count("id", filter=Q(verification_status=VehicleInstallationPair.VerificationStatus.PENDING_REVIEW)),
        approved=Count("id", filter=Q(verification_status=VehicleInstallationPair.VerificationStatus.APPROVED)),
        submitted=Count("id", filter=Q(verification_status=VehicleInstallationPair.VerificationStatus.SUBMITTED)),
        issues=Count("id", filter=issue_filter),
    )
    shift_stats = {
        "date": today.strftime("%Y-%m-%d"),
        "total_pairs": today_counts["total"],
        "pending_review": today_counts["pending_review"],
        "approved": today_counts["approved"],
        "submitted": today_counts["submitted"],
        "issues": today_counts["issues"],
        "batches_count": batches_base.filter(created_at__date=today).count(),
        "total_photos": images_base.filter(
            Q(ingested_at__date=today) | Q(batch__created_at__date=today)
        ).count(),
    }

    dry_run = config_service.is_dry_run_mode(True)
    db_info = config_service.get_active_database_info()

    from core.services.submission_lock import is_submission_active
    is_locked, lock_info = is_submission_active()
    stats_payload = {
        "total_orders": total_orders,
        "pending_orders": pending_orders,
        "total_pairs": total_pairs,
        "pending_review": pending_review,
        "approved": approved,
        "submitted": submitted,
        "issues": issues,
        "total_photos": total_photos,
        "batches_count": batches_count,
        "shift": shift_stats,
        "submission_locked": is_locked,
        "submission_lock_info": lock_info,
    }

    return JsonResponse({
        "success": True,
        "stats": stats_payload,
        **stats_payload,
        "dry_run": dry_run,
        "dry_run_locked": config_service.is_dry_run_enforced_by_backoffice(),
        "database": db_info.get("name", "db.sqlite3"),
        "database_vendor": db_info.get("vendor", "sqlite"),
    })


@require_GET
def api_reports_totals(request: HttpRequest) -> JsonResponse:
    """
    Returns comprehensive system and shift totals across photos, batches,
    pairs, orders, kits, hardware components, and date-driven category totals.
    """
    if not (request.user and getattr(request.user, "is_authenticated", False)):
        return JsonResponse({"success": False, "error": "Authentication required.", "code": "AUTHENTICATION_REQUIRED"}, status=401)

    from core.services import report_service
    scope = request.GET.get("scope", "ALL").strip().upper()
    if scope not in ("ALL", "TODAY"):
        scope = "ALL"

    target_date = request.GET.get("date") or request.GET.get("date_suffix") or request.GET.get("suffix") or None

    # Only this person's ITMS account / bond, never every account on the server (MUST_FIX 5).
    account_email, facility_code = report_service.report_scope_for_user(request.user)

    try:
        totals = report_service.get_system_totals(
            scope=scope,
            target_date=target_date,
            account_email=account_email,
            facility_code=facility_code,
        )
        return JsonResponse({"success": True, "totals": totals})
    except Exception as exc:
        logger.error("api_reports_totals error: %s", exc)
        return JsonResponse({"success": False, "error": str(exc)}, status=500)


def _clean_media_url(file_path):
    """Safely normalizes file paths to clean /media/ URLs, preventing duplicate prefixes or backslashes."""
    if not file_path:
        return None
    p = str(file_path).replace("\\", "/").strip().lstrip("/")
    if p.startswith("media/"):
        return f"/{p}"
    return f"/media/{p}"


@require_GET
def api_history_list(request: HttpRequest) -> JsonResponse:
    """Returns historical verification events and audit logs for the History tab with date scoping."""
    if not (request.user and getattr(request.user, "is_authenticated", False)):
        return JsonResponse({"success": False, "error": "Authentication required.", "code": "AUTHENTICATION_REQUIRED"}, status=401)

    today = date_service.get_active_shift_date()  # the person's working day

    flt = request.GET.get("filter", "ALL").strip().upper()
    date_scope = request.GET.get("date_scope", "TODAY").strip().upper()
    search_q = (request.GET.get("search") or request.GET.get("q") or "").strip()

    from core.views.pairs import _pair_facility_q, _request_facility
    facility_code = _request_facility(request)

    history_items = []

    # 1. Direct SubmissionAuditLog entries (scoped to visible pairs for this account & bond)
    logs_qs = (
        SubmissionAuditLog.objects.select_related("pair", "pair__order", "pair__front_image", "pair__rear_image")
        .order_by("-timestamp")
    )
    visible_pairs = VehicleInstallationPair.objects.filter(is_deleted=False)
    if facility_code:
        visible_pairs = visible_pairs.filter(_pair_facility_q(facility_code))
    visible_pair_ids = visible_pairs.values("id")
    non_pair_q = Q(pair__isnull=True) & (
        Q(operator=request.user)
        | (Q(operator__isnull=True) & (Q(operator_email="") | Q(operator_email__iexact=(request.user.email or ""))))
    )
    logs_qs = logs_qs.filter(Q(pair_id__in=visible_pair_ids) | non_pair_q)
    if date_scope == "TODAY":
        logs_qs = logs_qs.filter(timestamp__date=today)

    if flt in ("SUBMITTED", "SUBMISSIONS"):
        logs_qs = logs_qs.filter(action=SubmissionAuditLog.Action.SUBMIT)
    elif flt in ("APPROVALS", "APPROVED"):
        logs_qs = logs_qs.filter(action__in=[
            SubmissionAuditLog.Action.OPERATOR_APPROVE,
            SubmissionAuditLog.Action.ARCHIVE_VERIFY,
        ])
    elif flt in ("OVERRIDES", "OVERRIDE"):
        logs_qs = logs_qs.filter(action__in=[
            SubmissionAuditLog.Action.OPERATOR_OVERRIDE,
            SubmissionAuditLog.Action.MANUAL_PLATE_ASSIGN,
            SubmissionAuditLog.Action.OPERATOR_SWAP,
            SubmissionAuditLog.Action.ORDER_PRIOR_CORRECT,
            SubmissionAuditLog.Action.IMAGE_REPLACED,
        ])
    elif flt in ("FAILED", "ISSUES"):
        logs_qs = logs_qs.filter(Q(result=SubmissionAuditLog.ResultStatus.FAILURE) | Q(result="FAILED"))
    elif flt in ("STOCK", "EMAIL", "EMAILS"):
        logs_qs = logs_qs.filter(action__in=[
            SubmissionAuditLog.Action.STOCK_LEDGER_UPDATED,
            SubmissionAuditLog.Action.STOCK_REPORT_EMAILED,
        ])

    if search_q:
        from core.services import search_service
        logs_qs, _ = search_service.filter_history_logs_and_pairs(
            logs_qs, VehicleInstallationPair.objects.none(), search_q
        )

    for l in logs_qs[:150]:
        pair = l.pair
        if l.action == SubmissionAuditLog.Action.STOCK_REPORT_EMAILED:
            plate = f"SHIFT_{l.simulated_token}" if l.simulated_token else "STOCK_REPORT"
            order_no = "EMAIL_DISPATCH"
            order_plate = ""
        elif l.action == SubmissionAuditLog.Action.STOCK_LEDGER_UPDATED:
            plate = f"SHIFT_{l.simulated_token}" if l.simulated_token else "STOCK_LEDGER"
            order_no = "LEDGER_OVERRIDE"
            order_plate = ""
        else:
            plate = pair.registration_number_detected if pair else "N/A"
            order_no = pair.order.order_number if (pair and pair.order) else "N/A"
            order_plate = pair.order.registration_number if (pair and pair.order) else ""

        f_img = pair.front_image if pair else None
        r_img = pair.rear_image if pair else None

        front_url = _clean_media_url(f_img.vault_file) if (f_img and f_img.vault_file) else None
        front_thumb_url = _clean_media_url(f_img.thumbnail_file or f_img.preview_file or f_img.vault_file) if (f_img and f_img.vault_file) else None
        rear_url = _clean_media_url(r_img.vault_file) if (r_img and r_img.vault_file) else None
        rear_thumb_url = _clean_media_url(r_img.thumbnail_file or r_img.preview_file or r_img.vault_file) if (r_img and r_img.vault_file) else None

        is_item_today = bool(l.timestamp and l.timestamp.date() == today)

        op_obj = l.operator or (pair.operator if pair else None)
        op_name = (op_obj.get_full_name().strip() or op_obj.username) if op_obj else (getattr(l, "operator_username", "Operator") or "Operator")
        op_email = (getattr(l, "operator_email", "") or (op_obj.email if op_obj else "") or (pair.account_email if pair else "")).strip()
        op_display = f"{op_name} ({op_email})" if (op_email and op_email not in op_name) else op_name

        res_status_log = l.result if l.result in ("SUCCESS", "FAILURE", "INFO") else ("SUCCESS" if "emailed" in (l.message or "").lower() else "INFO")
        history_items.append({
            "id": f"log_{l.id}",
            "timestamp": l.timestamp.strftime("%Y-%m-%d %H:%M:%S") if l.timestamp else "",
            "is_today": is_item_today,
            "plate": plate,
            "order_number": order_no,
            "order_plate": order_plate,
            "action": l.action,
            "result": res_status_log,
            "message": l.message,
            "operator": op_display,
            "operator_name": op_name,
            "operator_email": op_email,
            "pair_id": pair.id if pair else None,
            "pair_status": pair.verification_status if pair else "N/A",
            "front_url": front_url,
            "rear_url": rear_url,
            "front_thumb_url": front_thumb_url,
            "rear_thumb_url": rear_thumb_url,
            "simulated_token": l.simulated_token or "",
        })

    # 2. Historical actions from VehicleInstallationPair records (ensures history displays even before submissions)
    pairs_qs = (
        VehicleInstallationPair.objects.select_related("order", "front_image", "rear_image")
        .order_by("-updated_at")
    )
    if facility_code:
        pairs_qs = pairs_qs.filter(id__in=visible_pair_ids)
    if date_scope == "TODAY":
        pairs_qs = pairs_qs.filter(
            Q(submitted_at__date=today) |
            (Q(submitted_at__isnull=True) & Q(updated_at__date=today))
        )

    if flt in ("SUBMITTED", "SUBMISSIONS"):
        pairs_qs = pairs_qs.filter(verification_status=VehicleInstallationPair.VerificationStatus.SUBMITTED)
    elif flt in ("APPROVALS", "APPROVED"):
        pairs_qs = pairs_qs.filter(verification_status=VehicleInstallationPair.VerificationStatus.APPROVED)
    elif flt in ("OVERRIDES", "OVERRIDE"):
        pairs_qs = pairs_qs.filter(
            Q(is_manual_override=True) |
            Q(matched_via__in=[VehicleInstallationPair.MatchedVia.MANUAL, VehicleInstallationPair.MatchedVia.REPAIR])
        )
    elif flt in ("FAILED", "ISSUES"):
        pairs_qs = pairs_qs.filter(verification_status__in=[
            VehicleInstallationPair.VerificationStatus.INCOMPLETE,
            VehicleInstallationPair.VerificationStatus.CONFLICT,
            VehicleInstallationPair.VerificationStatus.UNREGISTERED,
            VehicleInstallationPair.VerificationStatus.FAILED,
        ])
    elif flt in ("STOCK", "EMAIL", "EMAILS"):
        pairs_qs = pairs_qs.none()

    if search_q:
        from core.services import search_service
        _, pairs_qs = search_service.filter_history_logs_and_pairs(
            SubmissionAuditLog.objects.none(), pairs_qs, search_q
        )

    for p in pairs_qs[:150]:
        sub_time = p.submitted_at or p.updated_at
        is_item_today = bool(sub_time and sub_time.date() == today)

        f_img = p.front_image
        r_img = p.rear_image

        front_url = _clean_media_url(f_img.vault_file) if (f_img and f_img.vault_file) else None
        front_thumb_url = _clean_media_url(f_img.thumbnail_file or f_img.preview_file or f_img.vault_file) if (f_img and f_img.vault_file) else None
        rear_url = _clean_media_url(r_img.vault_file) if (r_img and r_img.vault_file) else None
        rear_thumb_url = _clean_media_url(r_img.thumbnail_file or r_img.preview_file or r_img.vault_file) if (r_img and r_img.vault_file) else None

        action_name = "VERIFY_PAIR"
        if p.verification_status == VehicleInstallationPair.VerificationStatus.SUBMITTED:
            action_name = "ITMS_SUBMISSION"
        elif p.is_manual_override or p.matched_via in (VehicleInstallationPair.MatchedVia.MANUAL, VehicleInstallationPair.MatchedVia.REPAIR):
            action_name = "MANUAL_OVERRIDE"
        elif p.verification_status == VehicleInstallationPair.VerificationStatus.APPROVED:
            action_name = "PAIR_APPROVAL"

        res_status = "SUCCESS" if p.verification_status in (
            VehicleInstallationPair.VerificationStatus.APPROVED,
            VehicleInstallationPair.VerificationStatus.SUBMITTED
        ) else ("REVIEW" if p.verification_status == VehicleInstallationPair.VerificationStatus.PENDING_REVIEW else "FAILED")

        batch_obj = (p.front_image.batch if p.front_image and p.front_image.batch else None) or (
            p.rear_image.batch if p.rear_image and p.rear_image.batch else None
        )
        op_obj = p.operator or (batch_obj.operator if batch_obj else None)
        op_name = (op_obj.get_full_name().strip() or op_obj.username) if op_obj else "Operator"
        op_email = (p.account_email or (op_obj.email if op_obj else "") or (batch_obj.account_email if batch_obj else "")).strip()
        op_display = f"{op_name} ({op_email})" if (op_email and op_email not in op_name) else op_name

        history_items.append({
            "id": f"pair_{p.id}",
            "timestamp": sub_time.strftime("%Y-%m-%d %H:%M:%S") if sub_time else "",
            "is_today": is_item_today,
            "plate": p.registration_number_detected or "NO_PLATE",
            "order_number": p.order.order_number if p.order else "Unlinked",
            "order_plate": p.order.registration_number if p.order else "",
            "action": action_name,
            "result": res_status,
            "message": f"Status: {p.verification_status} | Match: {p.match_type or 'None'} ({p.match_score or 0}%) | Strategy: {p.matched_via or 'Vision'}",
            "operator": op_display,
            "operator_name": op_name,
            "operator_email": op_email,
            "pair_id": p.id,
            "pair_status": p.verification_status,
            "front_url": front_url,
            "rear_url": rear_url,
            "front_thumb_url": front_thumb_url,
            "rear_thumb_url": rear_thumb_url,
            "simulated_token": getattr(p, "submission_receipt_token", "") or "",
        })

    # Sort combined history items by timestamp descending
    history_items.sort(key=lambda x: str(x.get("timestamp") or ""), reverse=True)

    return JsonResponse({
        "success": True,
        "filter": flt,
        "date_scope": date_scope,
        "total": len(history_items),
        "items": history_items[:300],
    })


