"""
Automated submission worker.

Takes an APPROVED VehicleInstallationPair, drives it through the
simulated ITMS 4-step workflow, and writes a SubmissionAuditLog row for
every step (success or failure). On any failure, the pair is marked
FAILED and a FALLBACK audit entry is written -- automation never blocks
the operator from taking over manually.
"""
from __future__ import annotations

import logging
from dataclasses import dataclass
from typing import Any, List, Optional

from django.conf import settings
from django.db import transaction
from django.utils import timezone

from core.models import EvidenceImage, InstallationOrder, SubmissionAuditLog, VehicleInstallationPair
from core.services import itms_client, itms_mock

logger = logging.getLogger(__name__)


@dataclass
class SubmissionOutcome:
    pair_id: int
    success: bool
    token: str = ""
    error: str = ""
    backend: str = "mock"
    dry_run: bool = True


def _log(
    pair: VehicleInstallationPair,
    action: str,
    result: str,
    message: str,
    token: str = "",
    operator: Optional[Any] = None,
):
    if operator is None and pair and pair.operator:
        operator = pair.operator
    op_user = operator if (operator and getattr(operator, "is_authenticated", False)) else None
    support_actor = getattr(op_user, "_support_actor", None) if op_user else None
    if support_actor:
        op_name = f"{support_actor.username} (assisting {op_user.username})"
        sup_reason = getattr(op_user, "_support_reason", "")
        if sup_reason and "[Support:" not in message:
            message = f"{message} [Support: {sup_reason}]"
    else:
        op_name = (op_user.get_full_name().strip() or op_user.username) if op_user else (str(operator) if operator else "System")
    op_email = op_user.email.strip() if (op_user and getattr(op_user, "email", None)) else (pair.account_email if pair else "")
    try:
        from core.services import app_logging
        lvl = logging.ERROR if result == SubmissionAuditLog.ResultStatus.FAILURE else logging.INFO
        app_logging.event(
            "ITMS",
            f"{action}: {message}",
            level=lvl,
            pair_id=getattr(pair, "id", None),
            plate=getattr(pair, "registration_number_detected", None),
            order=getattr(getattr(pair, "order", None), "order_number", None),
            result=result,
        )
    except Exception:
        pass
    return SubmissionAuditLog.objects.create(
        pair=pair,
        action=action,
        result=result,
        message=message,
        simulated_token=token,
        operator=op_user,
        operator_username=op_name,
        operator_email=op_email,
    )


def submit_pair(
    pair: VehicleInstallationPair,
    backend: Optional[str] = None,
    dry_run: Optional[bool] = None,
    submit_step3: Optional[bool] = None,
    log_callback: Optional[Any] = None,
    operator: Optional[Any] = None,
    blocking_lock: bool = False,
    lock_timeout: float = 10.0,
    front_plate_id: Optional[str] = None,
    rear_plate_id: Optional[str] = None,
    tracker_id: Optional[str] = None,
) -> SubmissionOutcome:
    """Drive a single pair through the ITMS workflow (mock, live API, or live_web) with full audit logging."""
    if operator is None and pair and pair.operator:
        operator = pair.operator
    from core.services import config_service, vault_service
    backend_mode = (
        (backend or "").strip()
        or (config_service.get_setting("submission.backend") or "").strip()
        or (getattr(settings, "ITMS_SUBMISSION_BACKEND", "web") or "").strip()
        or "web"
    ).lower()
    if backend_mode not in ("live_web", "web", "live", "mock", "api"):
        backend_mode = "web"
    if backend_mode == "mock" and not (backend or "").strip() and not (
            getattr(settings, "DEBUG", False) or getattr(settings, "IS_TESTING", False)):
        # Safety net: a stray "mock" in config.json must never turn real submissions into simulated ones.
        logger.warning("submission.backend=mock ignored outside DEBUG/tests; using %s",
                       getattr(settings, "ITMS_SUBMISSION_BACKEND", "web"))
        backend_mode = (getattr(settings, "ITMS_SUBMISSION_BACKEND", "web") or "web").lower()
        if backend_mode == "mock":
            backend_mode = "web"
    
    if config_service.is_dry_run_enforced_by_backoffice():
        is_dry_run = True
    elif dry_run is not None:
        is_dry_run = bool(dry_run)
    else:
        is_dry_run = config_service.is_dry_run_mode(getattr(settings, "ITMS_WEB_DRY_RUN", True))

    if submit_step3 is not None:
        is_submit_step3 = bool(submit_step3)
    else:
        is_submit_step3 = config_service.get_setting("submission.submit_step3", getattr(settings, "ITMS_SUBMIT_STEP3", True))

    if not pair.order:
        _log(pair, SubmissionAuditLog.Action.ORDER_LOOKUP, SubmissionAuditLog.ResultStatus.FAILURE,
             f"[{backend_mode.upper()}] No matched InstallationOrder on this pair; cannot submit.", operator=operator)
        pair.verification_status = VehicleInstallationPair.VerificationStatus.FAILED
        pair.save(update_fields=["verification_status"])
        return SubmissionOutcome(pair_id=pair.id, success=False, error="No matched order", backend=backend_mode, dry_run=is_dry_run)

    if not (pair.front_image and pair.rear_image):
        _log(pair, SubmissionAuditLog.Action.VALIDATE, SubmissionAuditLog.ResultStatus.FAILURE,
             f"[{backend_mode.upper()}] Pair is missing front or rear evidence; cannot submit.", operator=operator)
        pair.verification_status = VehicleInstallationPair.VerificationStatus.FAILED
        pair.save(update_fields=["verification_status"])
        return SubmissionOutcome(pair_id=pair.id, success=False, error="Incomplete evidence", backend=backend_mode, dry_run=is_dry_run)

    order = pair.order
    effective_operator = operator if (operator and getattr(operator, "is_authenticated", False)) else getattr(pair, "operator", None)

    # Cross-Account Safety Check: ensure session matches order account ownership
    if backend_mode in ("live_web", "web", "live"):
        from core.services import account_scope
        from core.services.itms_web_client import get_web_client
        # A Helper's capture is submitted with their Team Leader's ITMS session (whose account it is).
        web_client = get_web_client(user=account_scope.submission_user_for(effective_operator))

        active_session_email = (web_client.session_store.session.user_email or "").strip().lower()
        order_acc = (order.account_email or "").strip().lower()
        # Allowed: the order's first owner or any account ITMS showed it to (shared orders).
        if active_session_email and order_acc and not account_scope.account_sees_order(active_session_email, order):
            err_msg = (
                f"Cross-account submission blocked: Order #{order.order_number} is linked to "
                f"'{order.account_email}', but active ITMS session is '{active_session_email}'."
            )
            _log(pair, SubmissionAuditLog.Action.SUBMIT, SubmissionAuditLog.ResultStatus.FAILURE, err_msg, operator=effective_operator)
            pair.verification_status = VehicleInstallationPair.VerificationStatus.CONFLICT
            pair.save(update_fields=["verification_status"])
            return SubmissionOutcome(pair_id=pair.id, success=False, error=err_msg, backend=backend_mode, dry_run=is_dry_run)

    # Phase 4.1: Pre-Submission SHA-256 Tamper & Integrity Verification
    front_path = vault_service.resolve_vault_path(pair.front_image.vault_file)
    rear_path = vault_service.resolve_vault_path(pair.rear_image.vault_file)

    if front_path.is_file() and rear_path.is_file():
        front_hash = vault_service.hash_file_path(front_path)
        rear_hash = vault_service.hash_file_path(rear_path)
        if front_hash != pair.front_image.file_hash or rear_hash != pair.rear_image.file_hash:
            err_msg = (
                f"Tamper detection failed! Photo SHA-256 mismatch: "
                f"Front ({front_hash[:8]} vs {pair.front_image.file_hash[:8]}), "
                f"Rear ({rear_hash[:8]} vs {pair.rear_image.file_hash[:8]})."
            )
            _log(pair, SubmissionAuditLog.Action.VALIDATE, SubmissionAuditLog.ResultStatus.FAILURE, err_msg, operator=effective_operator)
            pair.verification_status = VehicleInstallationPair.VerificationStatus.CONFLICT
            pair.save(update_fields=["verification_status"])
            return SubmissionOutcome(pair_id=pair.id, success=False, error=err_msg, backend=backend_mode, dry_run=is_dry_run)
    elif not getattr(settings, "TESTING", False) and not is_dry_run and backend_mode != "mock":
        err_msg = f"Evidence file missing on disk: Front={front_path.exists()}, Rear={rear_path.exists()}"
        _log(pair, SubmissionAuditLog.Action.VALIDATE, SubmissionAuditLog.ResultStatus.FAILURE, err_msg, operator=effective_operator)
        pair.verification_status = VehicleInstallationPair.VerificationStatus.FAILED
        pair.save(update_fields=["verification_status"])
        return SubmissionOutcome(pair_id=pair.id, success=False, error=err_msg, backend=backend_mode, dry_run=is_dry_run)

    # Central policy gate: an enrolled install that hasn't reached the central server within the
    # offline grace period keeps working locally but may not submit to ITMS.
    try:
        from governance.services.policy_sync import is_policy_stale
        if backend_mode != "mock" and is_policy_stale():
            stale_msg = ("This install hasn't synced with the central server within the offline grace period. "
                         "Reconnect to the network; submissions resume after the next successful check-in.")
            _log(pair, SubmissionAuditLog.Action.SUBMIT, SubmissionAuditLog.ResultStatus.INFO, stale_msg, operator=effective_operator)
            return SubmissionOutcome(pair_id=pair.id, success=False, error=stale_msg, backend=backend_mode, dry_run=is_dry_run)
    except Exception as exc:
        logger.debug("Policy staleness check skipped: %s", exc)

    # Quality gate: an OPEN Quality Inspector flag on the pair, its order or its kit blocks submission.
    from core.services.quality_flag_service import submission_block_message
    flag_block = submission_block_message(pair)
    if flag_block:
        _log(pair, SubmissionAuditLog.Action.SUBMIT, SubmissionAuditLog.ResultStatus.INFO, flag_block, operator=effective_operator)
        if log_callback:
            try:
                log_callback(f"[bold yellow][FLAGGED][/bold yellow] {pair.registration_number_detected}: {flag_block}")
            except Exception:
                pass
        return SubmissionOutcome(pair_id=pair.id, success=False, error=flag_block, backend=backend_mode, dry_run=is_dry_run)

    # Check ITMS Master Service Switch
    if backend_mode != "mock" and not config_service.is_itms_enabled():
        err_msg = "ITMS Master Switch is PAUSED. Local vehicle pair held in current state; remote submission suspended."
        _log(pair, SubmissionAuditLog.Action.SUBMIT, SubmissionAuditLog.ResultStatus.INFO, err_msg, operator=effective_operator)
        if log_callback:
            try:
                log_callback(f"[bold yellow][ITMS PAUSED][/bold yellow] Held {pair.registration_number_detected} locally (master switch is off).")
            except Exception:
                pass
        return SubmissionOutcome(pair_id=pair.id, success=False, error=err_msg, backend=backend_mode, dry_run=is_dry_run)

    # Order already closed/installed directly in the ITMS app (with no other submitted pair):
    # reconcile and finalize this approved photo pair locally without re-running the ITMS wizard.
    if (
        order.is_archived
        or order.status == InstallationOrder.Status.INSTALLED
        or (order.order_status or "").strip().lower() in ("installed", "closed", "archived")
    ):
        already_submitted_other = VehicleInstallationPair.objects.filter(
            is_deleted=False,
            order=order,
            verification_status=VehicleInstallationPair.VerificationStatus.SUBMITTED,
        ).exclude(id=pair.id).exists()
        if already_submitted_other:
            err_msg = f"Order #{order.order_number} was already submitted on another pair."
            _log(pair, SubmissionAuditLog.Action.SUBMIT, SubmissionAuditLog.ResultStatus.FAILURE, err_msg, operator=effective_operator)
            pair.verification_status = VehicleInstallationPair.VerificationStatus.CONFLICT
            pair.save(update_fields=["verification_status"])
            return SubmissionOutcome(pair_id=pair.id, success=False, error=err_msg, backend=backend_mode, dry_run=is_dry_run)

        token = "ALREADY_ARCHIVED_ON_ITMS" if not is_dry_run else "DRY_RUN_ALREADY_ARCHIVED"
        if not is_dry_run:
            pair.verification_status = VehicleInstallationPair.VerificationStatus.SUBMITTED
            pair.submitted_at = timezone.now()
            pair.save(update_fields=["verification_status", "submitted_at"])
        _log(
            pair,
            SubmissionAuditLog.Action.SUBMIT,
            SubmissionAuditLog.ResultStatus.SUCCESS,
            f"Order #{order.order_number} already closed in ITMS Archive; linked photo evidence reconciled locally.",
            token=token,
            operator=effective_operator,
        )
        return SubmissionOutcome(
            pair_id=pair.id,
            success=True,
            token=token,
            backend=backend_mode,
            dry_run=is_dry_run,
        )

    # Live Web Wizard Backend (Yii2 WebApp stock.itms.ug)
    if backend_mode in ("live_web", "web", "live"):
        from core.services.itms_web_client import get_web_client
        from core.services.submission_lock import submission_lock, SubmissionLockError
        from core.services import account_scope

        web_client = get_web_client(user=account_scope.submission_user_for(effective_operator))
        actual_front_path = str(front_path) if front_path.is_file() else pair.front_image.vault_file
        actual_rear_path = str(rear_path) if rear_path.is_file() else pair.rear_image.vault_file
        op_name = getattr(effective_operator, "username", str(effective_operator or "Operator"))

        try:
            with submission_lock(
                pair_id=pair.id,
                order_number=order.order_number,
                registration_number=pair.registration_number_detected,
                operator=op_name,
                blocking=blocking_lock,
                timeout=lock_timeout,
            ):
                res = web_client.execute_installation_order_workflow(
                    order_identifier=order.order_number,
                    front_photo_path=actual_front_path,
                    rear_photo_path=actual_rear_path,
                    pair_id=pair.id,
                    dry_run=is_dry_run,
                    submit_step3=is_submit_step3,
                    log_callback=log_callback,
                    front_plate_id=front_plate_id,
                    rear_plate_id=rear_plate_id,
                    tracker_id=tracker_id,
                )
        except SubmissionLockError as lock_err:
            err_msg = str(lock_err)
            logger.warning("Submission blocked by concurrency lock: %s", err_msg)
            _log(pair, SubmissionAuditLog.Action.SUBMIT, SubmissionAuditLog.ResultStatus.FAILURE, f"[LOCKED] {err_msg}", operator=effective_operator)
            return SubmissionOutcome(pair_id=pair.id, success=False, error=err_msg, backend=backend_mode, dry_run=is_dry_run)

        if not res.get("success"):
            err_msg = res.get("error", "Web workflow failed")
            err_lower = str(err_msg).lower()
            is_net_err = any(k in err_lower for k in ("connection", "timeout", "10054", "offline", "unreachable", "getaddrinfo", "host", "reset by peer"))
            is_archive_fail = res.get("code") in ("ARCHIVE_VERIFICATION_FAILED", "ARCHIVE_VERIFICATION_TIMEOUT")

            if is_net_err and not is_archive_fail:
                try:
                    from governance.services import switches
                    outbox_enabled = bool(switches.is_on("outbox.enabled"))
                except Exception:
                    outbox_enabled = bool(config_service.get_setting("outbox.enabled", True))
                if outbox_enabled:
                    pair.verification_status = VehicleInstallationPair.VerificationStatus.OFFLINE_OUTBOX
                    pair.save(update_fields=["verification_status"])
                    _log(pair, SubmissionAuditLog.Action.OUTBOX_QUEUE, SubmissionAuditLog.ResultStatus.INFO,
                         f"Network dropped during upload. Queued into Offline Outbox for automatic synchronization: {err_msg}", operator=operator)
                    if log_callback:
                        try:
                            log_callback(f"📦 [bold magenta][OFFLINE OUTBOX][/bold magenta] Queued {pair.registration_number_detected} for auto-sync.")
                        except Exception:
                            pass
                    return SubmissionOutcome(pair_id=pair.id, success=False, error=f"Queued to Offline Outbox: {err_msg}", backend="live_web", dry_run=is_dry_run)
                else:
                    _log(pair, SubmissionAuditLog.Action.SUBMIT, SubmissionAuditLog.ResultStatus.FAILURE, f"[WEB NETWORK DROP] {err_msg}", operator=operator)
                    _log(pair, SubmissionAuditLog.Action.FALLBACK, SubmissionAuditLog.ResultStatus.INFO,
                         "Network dropped during upload. Vehicle pair preserved in APPROVED status for retry once connection is restored.", operator=operator)
            elif is_archive_fail:
                _log(pair, SubmissionAuditLog.Action.SUBMIT, SubmissionAuditLog.ResultStatus.FAILURE, f"[ARCHIVE UNCONFIRMED] {err_msg}", operator=operator)
                _log(pair, SubmissionAuditLog.Action.FALLBACK, SubmissionAuditLog.ResultStatus.INFO,
                     "Step 3 submitted, but order was not confirmed in ITMS Archive. Manual operator review required.", operator=operator)
                pair.verification_status = VehicleInstallationPair.VerificationStatus.FAILED
                pair.save(update_fields=["verification_status"])
                order.status = InstallationOrder.Status.FAILED
                order.save(update_fields=["status"])
            else:
                _log(pair, SubmissionAuditLog.Action.SUBMIT, SubmissionAuditLog.ResultStatus.FAILURE, f"[WEB] {err_msg}", operator=operator)
                _log(pair, SubmissionAuditLog.Action.FALLBACK, SubmissionAuditLog.ResultStatus.INFO,
                     "Automation halted. Manual operator fallback required for this order.", operator=operator)
                pair.verification_status = VehicleInstallationPair.VerificationStatus.FAILED
                pair.save(update_fields=["verification_status"])
                order.status = InstallationOrder.Status.FAILED
                order.save(update_fields=["status"])
            return SubmissionOutcome(pair_id=pair.id, success=False, error=err_msg, backend="live_web", dry_run=is_dry_run)

        token = res.get("redirect_url", res.get("order_uuid", ""))
        dry_run_tag = " [DRY-RUN]" if is_dry_run else ""
        _log(pair, SubmissionAuditLog.Action.SUBMIT, SubmissionAuditLog.ResultStatus.SUCCESS,
             f"[WEB]{dry_run_tag} Successfully completed ITMS installation wizard ({res.get('message', '')})", token=token, operator=operator)

        now = timezone.now()
        with transaction.atomic():
            pair.verification_status = VehicleInstallationPair.VerificationStatus.SUBMITTED
            pair.submitted_at = now
            pair.save(update_fields=["verification_status", "submitted_at"])

            if not is_dry_run and res.get("verified_in_archive"):
                order.status = InstallationOrder.Status.INSTALLED
                order.is_archived = True
                order.order_status = "Installed"
                order.save(update_fields=["status", "is_archived", "order_status"])
            else:
                order.status = InstallationOrder.Status.SUBMITTED
                order.save(update_fields=["status"])

            for image in (pair.front_image, pair.rear_image):
                if image:
                    image.status = EvidenceImage.Status.SUBMITTED
                    image.submitted_at = now
                    image.save(update_fields=["status", "submitted_at"])

        return SubmissionOutcome(pair_id=pair.id, success=True, token=token, backend="live_web", dry_run=is_dry_run)

    if backend_mode == "api":
        itms_service = itms_client.default_client
    elif backend_mode == "mock":
        itms_service = itms_mock
    else:
        # Failsafe: if somehow not handled by live_web, route through live_web
        from core.services.itms_web_client import get_web_client
        web_client = get_web_client(user=effective_operator)
        actual_front_path = str(front_path) if front_path.is_file() else pair.front_image.vault_file
        actual_rear_path = str(rear_path) if rear_path.is_file() else pair.rear_image.vault_file
        res = web_client.execute_installation_order_workflow(
            order_identifier=order.order_number,
            front_photo_path=actual_front_path,
            rear_photo_path=actual_rear_path,
            pair_id=pair.id,
            dry_run=is_dry_run,
            submit_step3=is_submit_step3,
            log_callback=log_callback,
            front_plate_id=front_plate_id,
            rear_plate_id=rear_plate_id,
            tracker_id=tracker_id,
        )
        if not res.get("success"):
            err_msg = res.get("error", "Web workflow failed")
            return SubmissionOutcome(pair_id=pair.id, success=False, error=err_msg, backend="live_web", dry_run=is_dry_run)
        return SubmissionOutcome(pair_id=pair.id, success=True, token=res.get("order_uuid", ""), backend="live_web", dry_run=is_dry_run)

    try:
        step = itms_service.lookup_order(order.order_number)
        _log(pair, SubmissionAuditLog.Action.ORDER_LOOKUP, SubmissionAuditLog.ResultStatus.SUCCESS, f"[{backend_mode.upper()}] {step.message}", operator=effective_operator)

        step = itms_service.verify_serial(order.order_number, order.plate_serial, order.tracker_id)
        _log(pair, SubmissionAuditLog.Action.SERIAL_VERIFY, SubmissionAuditLog.ResultStatus.SUCCESS, f"[{backend_mode.upper()}] {step.message}", operator=effective_operator)

        step = itms_service.upload_front_photo(order.order_number, pair.front_image.vault_file)
        _log(pair, SubmissionAuditLog.Action.UPLOAD_FRONT, SubmissionAuditLog.ResultStatus.SUCCESS, f"[{backend_mode.upper()}] {step.message}", operator=effective_operator)

        step = itms_service.upload_rear_photo(order.order_number, pair.rear_image.vault_file)
        _log(pair, SubmissionAuditLog.Action.UPLOAD_REAR, SubmissionAuditLog.ResultStatus.SUCCESS, f"[{backend_mode.upper()}] {step.message}", operator=effective_operator)

        step = itms_service.validate_and_finalize(order.order_number)
        _log(pair, SubmissionAuditLog.Action.SUBMIT, SubmissionAuditLog.ResultStatus.SUCCESS, f"[{backend_mode.upper()}] {step.message}", token=step.token or "", operator=effective_operator)

    except itms_mock.ITMSError as exc:
        _log(pair, SubmissionAuditLog.Action.SUBMIT, SubmissionAuditLog.ResultStatus.FAILURE, f"[{backend_mode.upper()}] {exc}", operator=effective_operator)
        _log(pair, SubmissionAuditLog.Action.FALLBACK, SubmissionAuditLog.ResultStatus.INFO,
             "Automation halted. Manual operator fallback required for this order.", operator=effective_operator)
        pair.verification_status = VehicleInstallationPair.VerificationStatus.FAILED
        pair.save(update_fields=["verification_status"])
        order.status = InstallationOrder.Status.FAILED
        order.save(update_fields=["status"])
        return SubmissionOutcome(pair_id=pair.id, success=False, error=str(exc), backend=backend_mode, dry_run=is_dry_run)

    now = timezone.now()
    with transaction.atomic():
        pair.verification_status = VehicleInstallationPair.VerificationStatus.SUBMITTED
        pair.submitted_at = now
        pair.save(update_fields=["verification_status", "submitted_at"])

        order.status = InstallationOrder.Status.SUBMITTED
        order.save(update_fields=["status"])

        for image in (pair.front_image, pair.rear_image):
            if image:
                image.status = EvidenceImage.Status.SUBMITTED
                image.submitted_at = now
                image.save(update_fields=["status", "submitted_at"])

    return SubmissionOutcome(pair_id=pair.id, success=True, token=step.token or "", backend=backend_mode, dry_run=is_dry_run)


def submit_approved_pairs(
    auto_approve: bool = False,
    retry_failed: bool = False,
    backend: Optional[str] = None,
    dry_run: Optional[bool] = None,
    submit_step3: Optional[bool] = None,
    progress_callback: Optional[Any] = None,
    log_callback: Optional[Any] = None,
    operator: Optional[Any] = None,
) -> List[SubmissionOutcome]:
    """
    Submits every pair currently APPROVED. If auto_approve=True, also
    promotes high-confidence PENDING_REVIEW pairs (complete + EXACT/FUZZY
    match) to APPROVED first, for unattended batch runs.
    If retry_failed=True, resets complete FAILED pairs to APPROVED.
    """
    if retry_failed:
        failed_candidates = list(VehicleInstallationPair.objects.filter(
            verification_status=VehicleInstallationPair.VerificationStatus.FAILED,
            is_complete=True,
            order__isnull=False,
        ).select_related("order"))
        if failed_candidates:
            op_user = operator if (operator and getattr(operator, "is_authenticated", False)) else None
            op_name = getattr(op_user, "username", str(operator)) if operator else "System"
            logs_to_create = []
            orders_to_update = set()
            now = timezone.now()
            for pair in failed_candidates:
                pair.verification_status = VehicleInstallationPair.VerificationStatus.APPROVED
                if pair.order and pair.order.status != InstallationOrder.Status.PENDING:
                    pair.order.status = InstallationOrder.Status.PENDING
                    orders_to_update.add(pair.order)
                logs_to_create.append(SubmissionAuditLog(
                    pair=pair,
                    action=SubmissionAuditLog.Action.OPERATOR_APPROVE,
                    result=SubmissionAuditLog.ResultStatus.INFO,
                    message="Reset from FAILED to APPROVED for retry submission.",
                    operator=op_user,
                    operator_username=op_name,
                    timestamp=now,
                ))
            with transaction.atomic():
                VehicleInstallationPair.objects.bulk_update(failed_candidates, ["verification_status"], batch_size=200)
                if orders_to_update:
                    InstallationOrder.objects.bulk_update(list(orders_to_update), ["status"], batch_size=200)
                SubmissionAuditLog.objects.bulk_create(logs_to_create, batch_size=200)

    if auto_approve:
        candidates = list(VehicleInstallationPair.objects.filter(
            verification_status=VehicleInstallationPair.VerificationStatus.PENDING_REVIEW,
            is_complete=True,
            match_type__in=[VehicleInstallationPair.MatchType.EXACT, VehicleInstallationPair.MatchType.FUZZY],
            order__isnull=False,
        ))
        if candidates:
            op_user = operator if (operator and getattr(operator, "is_authenticated", False)) else None
            op_name = getattr(op_user, "username", str(operator)) if operator else "System"
            logs_to_create = []
            now = timezone.now()
            for pair in candidates:
                pair.verification_status = VehicleInstallationPair.VerificationStatus.APPROVED
                logs_to_create.append(SubmissionAuditLog(
                    pair=pair,
                    action=SubmissionAuditLog.Action.OPERATOR_APPROVE,
                    result=SubmissionAuditLog.ResultStatus.INFO,
                    message="Auto-approved by --auto-approve batch run (high-confidence match).",
                    operator=op_user,
                    operator_username=op_name,
                    timestamp=now,
                ))
            with transaction.atomic():
                VehicleInstallationPair.objects.bulk_update(candidates, ["verification_status"], batch_size=200)
                SubmissionAuditLog.objects.bulk_create(logs_to_create, batch_size=200)

    outcomes = []
    approved_qs = list(
        VehicleInstallationPair.objects.filter(
            verification_status=VehicleInstallationPair.VerificationStatus.APPROVED
        ).select_related("order", "front_image", "rear_image")
    )
    total_count = len(approved_qs)

    from core.services import config_service
    import time
    pacing_seconds = float(config_service.get_setting("submission.batch_pacing_seconds", 2.0))

    for idx, pair in enumerate(approved_qs, 1):
        if idx > 1 and pacing_seconds > 0:
            if log_callback:
                try:
                    log_callback(f"⏳ Pacing batch upload: waiting {pacing_seconds:.1f}s before next order...")
                except Exception:
                    pass
            time.sleep(pacing_seconds)
        outcome = submit_pair(
            pair,
            backend=backend,
            dry_run=dry_run,
            submit_step3=submit_step3,
            log_callback=log_callback,
            operator=operator,
            blocking_lock=True,
            lock_timeout=25.0,
        )
        outcomes.append(outcome)
        if progress_callback:
            try:
                progress_callback(idx, total_count, pair, outcome)
            except Exception:
                pass

    return outcomes


def claim_outbox_pair(pair_id: int) -> bool:
    """Moves one pair from OFFLINE_OUTBOX to APPROVED in a single UPDATE.

    Only one caller wins, so the background sender, "Submit approved" and a single submit can never
    send the same parked pair twice (the web server runs several processes).
    """
    return VehicleInstallationPair.objects.filter(
        pk=pair_id, verification_status=VehicleInstallationPair.VerificationStatus.OFFLINE_OUTBOX,
    ).update(verification_status=VehicleInstallationPair.VerificationStatus.APPROVED) == 1


def drain_offline_outbox(
    backend: Optional[str] = None,
    dry_run: Optional[bool] = None,
    submit_step3: Optional[bool] = None,
    progress_callback: Optional[Any] = None,
    log_callback: Optional[Any] = None,
    operator: Optional[Any] = None,
) -> List[SubmissionOutcome]:
    """
    Submits every pair currently in OFFLINE_OUTBOX status when network connection is restored.
    Seamlessly resumes the queue without re-verification.
    """
    from core.services import config_service

    if not config_service.is_itms_enabled():
        if log_callback:
            try:
                log_callback("[bold yellow][ITMS PAUSED][/bold yellow] Offline outbox drain skipped (master switch is off).")
            except Exception:
                pass
        return []

    outbox_qs = list(
        VehicleInstallationPair.objects.filter(
            verification_status=VehicleInstallationPair.VerificationStatus.OFFLINE_OUTBOX,
            order__isnull=False,
            is_complete=True,
        ).select_related("order", "front_image", "rear_image")
    )
    if not outbox_qs:
        return []

    outcomes = []
    total = len(outbox_qs)
    for idx, pair in enumerate(outbox_qs, 1):
        if not claim_outbox_pair(pair.id):
            continue  # already being sent by someone else
        pair.verification_status = VehicleInstallationPair.VerificationStatus.APPROVED
        _log(
            pair,
            SubmissionAuditLog.Action.OUTBOX_DRAIN,
            SubmissionAuditLog.ResultStatus.INFO,
            f"Draining Offline Outbox [{idx}/{total}] for {pair.registration_number_detected}: Auto-sync initiated.",
            operator=operator,
        )
        if log_callback:
            try:
                log_callback(f"⚡ [bold cyan][OUTBOX AUTO-SYNC][/bold cyan] [{idx}/{total}] Submitting {pair.registration_number_detected}...")
            except Exception:
                pass

        outcome = submit_pair(
            pair,
            backend=backend,
            dry_run=dry_run,
            submit_step3=submit_step3,
            log_callback=log_callback,
            operator=operator,
        )
        outcomes.append(outcome)
        if progress_callback:
            try:
                progress_callback(idx, total, pair, outcome)
            except Exception:
                pass

    return outcomes

