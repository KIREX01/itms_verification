"""
System configuration, pipeline execution, media serving, and updater REST APIs.
"""
from __future__ import annotations

import csv
import io
import json
import logging
import os
import shutil
import subprocess
import sys
import uuid
from datetime import datetime
from pathlib import Path
from typing import Any, Dict, List, Optional, Union

from django.conf import settings
from django.http import HttpRequest, HttpResponse, JsonResponse, StreamingHttpResponse
from django.utils import timezone
from django.views.decorators.csrf import csrf_exempt
from django.views.decorators.http import require_GET, require_POST

from core.models import EvidenceImage, InstallationOrder, VehicleInstallationPair
from core.services import bond_service, config_service, date_service, vault_service
from core.services.pipeline_runner import runner as pipeline_runner
from core.services.update_service import update_service
from core.version import __version__

logger = logging.getLogger(__name__)

FORBIDDEN_MEDIA_EXTENSIONS = {
    ".py", ".pyc", ".pyd", ".env", ".json", ".sqlite3", ".db", ".key", ".pem",
    ".log", ".bak", ".ini", ".conf", ".cfg", ".sh", ".bat", ".ps1", ".cmd",
    ".exe", ".dll", ".so", ".bin"
}


def is_prohibited_system_directory(p: Union[Path, str]) -> bool:
    """Verifies that a folder path does not point to critical OS or system directories (CWE-22/CWE-552/S6549)."""
    try:
        raw_str = str(p).strip()
        if not raw_str or "\x00" in raw_str:
            return True
        norm_str = raw_str.replace("/", "\\")
        parts = [part for part in norm_str.split("\\") if part]
        if any(part in (".", "..") for part in parts):
            return True
        norm_upper = os.path.normpath(norm_str).upper()
        blocked_roots = ("C:\\WINDOWS", "C:\\PROGRAM FILES", "C:\\PROGRAM FILES (X86)", "\\ETC", "\\BIN", "\\SBIN", "\\USR", "\\SYS", "\\PROC", "\\DEV")
        if any(norm_upper == root or norm_upper.startswith(root + "\\") for root in blocked_roots):
            return True

        resolved = Path(raw_str).resolve()
        if len(resolved.parts) <= 1:  # Root directory (e.g. C:\ or /)
            return True
        prohibited_prefixes = [
            Path(os.environ.get("SystemRoot", "C:\\Windows")).resolve(),
            Path(os.environ.get("ProgramFiles", "C:\\Program Files")).resolve(),
            Path(os.environ.get("ProgramFiles(x86)", "C:\\Program Files (x86)")).resolve(),
            Path("/etc").resolve(),
            Path("/bin").resolve(),
            Path("/sbin").resolve(),
            Path("/usr").resolve(),
            Path("/boot").resolve(),
            Path("/root").resolve(),
            Path("/sys").resolve(),
            Path("/proc").resolve(),
            Path("/dev").resolve(),
        ]
        for pref in prohibited_prefixes:
            try:
                if resolved == pref or resolved.is_relative_to(pref):
                    return True
            except (ValueError, OSError):
                continue
    except (ValueError, OSError):
        return True
    return False


@require_POST
def api_run_pipeline(request: HttpRequest) -> JsonResponse:
    """Triggers background AI vision detection and pair matching."""
    if not (request.user and getattr(request.user, "is_authenticated", False)):
        return JsonResponse({"success": False, "error": "Authentication required.", "code": "AUTHENTICATION_REQUIRED"}, status=401)

    task_type = request.POST.get("task_type", "full_pipeline").strip()
    batch_id = request.POST.get("batch_id", "").strip() or None
    if task_type not in ("full_pipeline", "vision", "matcher"):
        task_type = "full_pipeline"

    if batch_id:
        # A batch is read now or right after the current job (never refused because the reader is busy).
        outcome = pipeline_runner.request_batch(batch_id, task_type, light=False)
        return JsonResponse({
            "success": True, "queued": outcome == "queued",
            "message": (f"Started {task_type.replace('_', ' ')} in background." if outcome == "started"
                        else "Queued: the plate reader will read this batch right after the current one."),
        })
    started = pipeline_runner.start_pipeline(task_type, batch_id=batch_id)
    if not started:
        return JsonResponse({
            "success": False,
            "message": "A pipeline task is already currently running.",
        }, status=409)

    return JsonResponse({
        "success": True,
        "message": f"Started {task_type.replace('_', ' ')} in background.",
    })


def _pipeline_status_for(request: HttpRequest) -> dict:
    """The reader's status as this person may see it: logs, messages and batch IDs only for a batch
    they can see (their account and bond); otherwise just that the reader is busy with another batch."""
    status = pipeline_runner.get_status()
    user = request.user
    job_batch = status.get("batch_id")
    visible = bool(getattr(user, "is_superuser", False))
    if not visible and job_batch:
        try:
            from core.models import IngestionBatch
            from core.services import bond_service
            qs = IngestionBatch.objects.filter(batch_id=job_batch)   # account-scoped manager
            allowed = bond_service.get_user_allowed_bond_codes(user)
            if allowed is not None:
                qs = qs.filter(facility_code__in=list(allowed))
            visible = qs.exists()
        except Exception:
            visible = False
    if not visible and status.get("running"):
        status.update({"batch_id": None, "logs": [], "message": "Reading another batch...", "other_batch": True})
    elif not visible:
        status.update({"batch_id": None, "logs": []})
    status.pop("user_id", None)
    wanted = (request.GET.get("batch_id") or "").strip()
    if wanted:
        status["batch_waiting"] = pipeline_runner.is_waiting(wanted)
    return status


@require_GET
def api_pipeline_status(request: HttpRequest) -> JsonResponse:
    """Returns current execution progress, stage, and recent logs from background runner."""
    if not (request.user and getattr(request.user, "is_authenticated", False)):
        return JsonResponse({"success": False, "error": "Authentication required.", "code": "AUTHENTICATION_REQUIRED"}, status=401)

    return JsonResponse(_pipeline_status_for(request))


@require_GET
def api_stream_events(request: HttpRequest) -> HttpResponse:
    """Streams real-time pipeline events and stats via Server-Sent Events (SSE)."""
    if not (request.user and getattr(request.user, "is_authenticated", False)):
        return HttpResponse("Unauthorized", status=401)

    import time

    def event_stream():
        # Each connection holds a server thread, so keep it short: stop as soon as the pipeline is idle and
        # after 15 s at most. The browser reconnects (retry) or falls back to polling.
        yield "retry: 3000\n\n"
        for _ in range(15):
            status_data = _pipeline_status_for(request)
            payload = {
                "timestamp": timezone.now().isoformat(),
                "pipeline": status_data,
            }
            yield f"data: {json.dumps(payload)}\n\n"
            if not status_data.get("running"):
                break
            time.sleep(1)

    response = StreamingHttpResponse(event_stream(), content_type="text/event-stream")
    response["Cache-Control"] = "no-cache"
    response["X-Accel-Buffering"] = "no"
    return response


@require_GET
def api_export_report(request: HttpRequest) -> HttpResponse:
    """
    Exports shift verification and operational reports as high-performance streaming CSVs.
    Supports:
    - 'master' / 'pairs': VehicleInstallationPairs with OCR, match, VIN, photos, timestamps.
    - 'stages' / 'all_orders': All installation orders across all given stages.
    - 'scanned_vs_skipped' / 'skipped': Operational discrepancy problem identifier.
    - 'unallocated': Kits physically dispatched to line without active order or archive.
    - 'archived': Officially completed orders archived on ITMS.
    - 'pending': Active installation orders awaiting or under fitment.

    Uses chunked streaming to handle 10,000+ records seamlessly with minimal memory footprint,
    and simultaneously saves an Excel-compatible (UTF-8 BOM, zero empty rows) backup to disk.
    """
    if not (request.user and getattr(request.user, "is_authenticated", False)):
        return HttpResponse("Unauthorized", status=401)

    from django.db.models import Q
    from core.services import report_service, stock_monitoring_service

    target_date = request.GET.get("date") or request.GET.get("date_suffix") or request.GET.get("suffix")
    if not target_date:
        scope_param = (request.GET.get("scope") or "").strip().upper()
        if scope_param == "ALL":
            target_date = "ALL"
        elif scope_param in ("SHIFT", "TODAY"):
            target_date = date_service.get_active_shift_suffix()
    export_type = (request.GET.get("type") or request.GET.get("category") or "master").lower().strip()

    is_all = (target_date or "").strip().upper() == "ALL"
    if is_all:
        selected_suffix = "ALL"
    else:
        work_d, selected_suffix = date_service.resolve_date_and_suffix(target_date)

    exports_dir = Path(settings.BASE_DIR) / "exports"
    exports_dir.mkdir(parents=True, exist_ok=True)
    date_str = date_service.now_kampala().strftime("%Y%m%d_%H%M")

    # 1. Order Stages Breakdown Export
    if export_type in ("stages", "all_orders", "orders_stages", "orders"):
        filename = (
            f"itms_order_stages_{selected_suffix}_{date_str}.csv"
            if selected_suffix != "ALL"
            else f"itms_order_stages_all_{date_str}.csv"
        )
        backup_file_path = exports_dir / filename
        _acc_email, fac_code = report_service.report_scope_for_user(request.user)

        if is_all:
            orders_qs = InstallationOrder.objects.all().order_by("order_status", "registration_number")
        else:
            orders_qs = InstallationOrder.objects.filter(
                Q(order_number__endswith=selected_suffix) |
                Q(order_number__icontains=selected_suffix)
            ).order_by("order_status", "registration_number")
        if fac_code:
            orders_qs = orders_qs.filter(facility_code__iexact=fac_code)

        def stream_stages_generator():
            with open(backup_file_path, "wb") as disk_file:
                bom = b"\xef\xbb\xbf"
                disk_file.write(bom)
                yield bom

                buffer = io.StringIO()
                writer = csv.writer(buffer, lineterminator="\r\n")
                writer.writerow([
                    "Row",
                    "Order Number",
                    "Plate Number",
                    "VIN",
                    "Order Status",
                    "ITMS Stage",
                    "Warehouse Facility",
                    "Installation Officer",
                    "Installation Date",
                    "Front Photo On ITMS",
                    "Rear Photo On ITMS",
                    "Archived On ITMS",
                    "Last Synced At (EAT)",
                ])
                chunk = buffer.getvalue().encode("utf-8")
                disk_file.write(chunk)
                yield chunk
                buffer.seek(0)
                buffer.truncate(0)

                row_idx = 1
                for o in orders_qs.iterator(chunk_size=1000):
                    writer.writerow([
                        row_idx,
                        o.order_number,
                        o.registration_number,
                        o.vin or "—",
                        o.order_status or "Ready for installation",
                        o.itms_stage or o.order_status or "STAGE_1_INSTALLATION",
                        o.warehouse_name or "AGM",
                        o.installation_officer or "—",
                        o.installation_date or "—",
                        "YES" if o.has_front_photo else "NO",
                        "YES" if o.has_rear_photo else "NO",
                        "YES" if o.is_archived else "NO",
                        date_service.format_itms_timestamp(o.last_synced_at),
                    ])
                    row_idx += 1
                    if row_idx % 200 == 0:
                        chunk = buffer.getvalue().encode("utf-8")
                        disk_file.write(chunk)
                        yield chunk
                        buffer.seek(0)
                        buffer.truncate(0)

                rem = buffer.getvalue()
                if rem:
                    chunk = rem.encode("utf-8")
                    disk_file.write(chunk)
                    yield chunk

        response = StreamingHttpResponse(stream_stages_generator(), content_type="text/csv; charset=utf-8")
        response["Content-Disposition"] = f'attachment; filename="{filename}"'
        response["Cache-Control"] = "no-cache, no-store, must-revalidate"
        return response

    # 2. Scanned vs Skipped Discrepancies Export (Problem Identifier)
    if export_type in ("scanned_vs_skipped", "skipped", "discrepancies", "spiked"):
        filename = (
            f"itms_scanned_vs_skipped_{selected_suffix}_{date_str}.csv"
            if selected_suffix != "ALL"
            else f"itms_scanned_vs_skipped_all_{date_str}.csv"
        )
        backup_file_path = exports_dir / filename

        acc_email, fac_code = report_service.report_scope_for_user(request.user)
        date_totals = report_service.get_date_driven_plate_totals(
            selected_suffix, account_email=acc_email, facility_code=fac_code)
        scanned_vs_skipped_data = date_totals.get("scanned_vs_skipped", {})
        skipped_items = scanned_vs_skipped_data.get("items", [])

        def stream_skipped_generator():
            with open(backup_file_path, "wb") as disk_file:
                bom = b"\xef\xbb\xbf"
                disk_file.write(bom)
                yield bom

                buffer = io.StringIO()
                writer = csv.writer(buffer, lineterminator="\r\n")
                writer.writerow([
                    "Row",
                    "Plate Number",
                    "Order Number",
                    "VIN",
                    "Discrepancy Classification",
                    "Current System Stage",
                    "Safe Room Dispatch Status",
                    "Camera Evidence Status",
                    "Operating Facility",
                    "Discrepancy Reason",
                    "Recommended Action Required",
                ])
                chunk = buffer.getvalue().encode("utf-8")
                disk_file.write(chunk)
                yield chunk
                buffer.seek(0)
                buffer.truncate(0)

                for row_idx, item in enumerate(skipped_items, start=1):
                    is_dispatch_miss = (item.get("problem_type") == "SKIPPED_SAFE_ROOM_SCAN")
                    writer.writerow([
                        row_idx,
                        item.get("plate", ""),
                        item.get("order_number", "—"),
                        item.get("vin", "—"),
                        item.get("problem_badge", "⚠️ Discrepancy"),
                        item.get("stage", "Unknown"),
                        "MISSING DISPATCH SCAN (Spiked on Line)" if is_dispatch_miss else "DISPATCHED / ON SITE",
                        "MISSING PHOTO EVIDENCE" if not is_dispatch_miss else "PRESENT OR QUEUED",
                        item.get("warehouse", "AGM"),
                        item.get("reason", "—"),
                        item.get("action_required", "—"),
                    ])
                    if row_idx % 200 == 0:
                        chunk = buffer.getvalue().encode("utf-8")
                        disk_file.write(chunk)
                        yield chunk
                        buffer.seek(0)
                        buffer.truncate(0)

                rem = buffer.getvalue()
                if rem:
                    chunk = rem.encode("utf-8")
                    disk_file.write(chunk)
                    yield chunk

        response = StreamingHttpResponse(stream_skipped_generator(), content_type="text/csv; charset=utf-8")
        response["Content-Disposition"] = f'attachment; filename="{filename}"'
        response["Cache-Control"] = "no-cache, no-store, must-revalidate"
        return response

    # 3. Floor Unallocated / Archived / Pending Category Exports
    if export_type in ("unallocated", "archived", "pending", "dispatched"):
        csv_content = stock_monitoring_service.generate_category_csv_content(export_type, selected_suffix)
        filename = f"itms_{export_type}_{selected_suffix}_{date_str}.csv"
        backup_file_path = exports_dir / filename
        backup_file_path.write_bytes(csv_content.encode("utf-8-sig"))

        response = HttpResponse(csv_content.encode("utf-8-sig"), content_type="text/csv; charset=utf-8")
        response["Content-Disposition"] = f'attachment; filename="{filename}"'
        response["Cache-Control"] = "no-cache, no-store, must-revalidate"
        return response

    # 4. Default: Verification Pairs Master Report
    _acc_email, fac_code = report_service.report_scope_for_user(request.user)
    pairs = (
        VehicleInstallationPair.objects.all()
        .select_related("order", "front_image", "rear_image")
        .only(
            "id",
            "registration_number_detected",
            "verification_status",
            "match_type",
            "match_score",
            "matched_via",
            "is_manual_override",
            "submitted_at",
            "updated_at",
            "order__order_number",
            "order__registration_number",
            "order__vin",
            "order__warehouse_name",
            "front_image__vault_file",
            "rear_image__vault_file",
        )
        .order_by("-updated_at")
    )
    if fac_code:
        pairs = pairs.filter(Q(facility_code__iexact=fac_code) | Q(order__facility_code__iexact=fac_code))

    if not is_all:
        work_d, _ = date_service.resolve_date_and_suffix(target_date)
        pairs = pairs.filter(
            Q(order__order_number__endswith=selected_suffix) |
            Q(order__order_number__icontains=selected_suffix) |
            Q(created_at__date=work_d) |
            Q(front_image__ingested_at__date=work_d) |
            Q(rear_image__ingested_at__date=work_d)
        )

    filename = (
        f"itms_shift_report_{selected_suffix}_{date_str}.csv"
        if selected_suffix != "ALL"
        else f"itms_shift_report_all_{date_str}.csv"
    )
    backup_file_path = exports_dir / filename

    def stream_report_generator():
        with open(backup_file_path, "wb") as disk_file:
            # UTF-8 BOM for Microsoft Excel compatibility
            bom = b"\xef\xbb\xbf"
            disk_file.write(bom)
            yield bom

            buffer = io.StringIO()
            writer = csv.writer(buffer, lineterminator="\r\n")

            writer.writerow([
                "Row",
                "Pair ID",
                "Detected Plate",
                "Verification Status",
                "Match Type",
                "Match Score (%)",
                "Matched Via",
                "Order Number",
                "Order Plate",
                "VIN",
                "Warehouse",
                "Front Photo",
                "Rear Photo",
                "Manual Override",
                "Submitted At (EAT)",
                "Updated At (EAT)",
            ])
            chunk = buffer.getvalue().encode("utf-8")
            disk_file.write(chunk)
            yield chunk
            buffer.seek(0)
            buffer.truncate(0)

            row_idx = 1
            for p in pairs.iterator(chunk_size=1000):
                order = p.order
                front = p.front_image
                rear = p.rear_image
                writer.writerow([
                    row_idx,
                    p.id,
                    p.registration_number_detected or "",
                    p.verification_status or "",
                    p.match_type or "",
                    f"{p.match_score:.1f}" if p.match_score is not None else "",
                    p.matched_via or "",
                    order.order_number if order else "",
                    order.registration_number if order else "",
                    order.vin if order else "",
                    order.warehouse_name if order else "",
                    front.vault_file if front else "",
                    rear.vault_file if rear else "",
                    "YES" if p.is_manual_override else "NO",
                    date_service.format_itms_timestamp(p.submitted_at),
                    date_service.format_itms_timestamp(p.updated_at),
                ])
                row_idx += 1
                if row_idx % 200 == 0:
                    chunk = buffer.getvalue().encode("utf-8")
                    disk_file.write(chunk)
                    yield chunk
                    buffer.seek(0)
                    buffer.truncate(0)

            rem = buffer.getvalue()
            if rem:
                chunk = rem.encode("utf-8")
                disk_file.write(chunk)
                yield chunk
                buffer.seek(0)
                buffer.truncate(0)

    response = StreamingHttpResponse(stream_report_generator(), content_type="text/csv; charset=utf-8")
    response["Content-Disposition"] = f'attachment; filename="{filename}"'
    response["Cache-Control"] = "no-cache, no-store, must-revalidate"
    return response


# Settings an authenticated (non-admin) operator may change from the web Settings tab.
# Everything not listed here (itms.*, maintenance.*, security*, submission.*,
# outbox.*, sync.*, bond.active_bond_code, bond.strict_bond_scoping, crawl/database/network/vision/storage/...) is admin-only.
_ADMIN_ONLY_SETTING_PREFIXES = (
    "crawl.", "database.", "network.", "vision.", "matcher.", "storage.", "simulation.",
    "system.developer_mode", "itms.", "maintenance.", "security.", "security_access.", "outbox.",
    "submission.", "sync.", "queue.", "mobile.",
)
_ADMIN_ONLY_SETTING_KEYS = {"bond.strict_bond_scoping", "bond.active_bond_code"}
_OPERATOR_SETTING_EXCEPTIONS: set[str] = set()


def _is_operator_setting_key(key: str) -> bool:
    key = (key or "").strip()
    if not key or key in _ADMIN_ONLY_SETTING_KEYS:
        return False
    if key in _OPERATOR_SETTING_EXCEPTIONS:
        return key in config_service.USER_SETTINGS_SCHEMA
    if any(key.startswith(p) for p in _ADMIN_ONLY_SETTING_PREFIXES):
        return False
    return key in config_service.USER_SETTINGS_SCHEMA


def api_settings(request: HttpRequest) -> JsonResponse:
    """
    GET: Returns current system configuration, user settings, developer settings, and active engine.
    POST: Updates configuration parameters dynamically.
    """
    if not (request.user and getattr(request.user, "is_authenticated", False)):
        return JsonResponse({"success": False, "error": "Authentication required.", "code": "AUTHENTICATION_REQUIRED"}, status=401)

    is_admin = bool(request.user and request.user.is_authenticated and request.user.is_superuser)

    if request.method == "POST":
        if not request.user.is_authenticated:
            return JsonResponse({"success": False, "error": "Authentication required to update system settings."}, status=401)
        updated_keys = []
        payload = {}
        if request.content_type == "application/json" and request.body:
            try:
                payload = json.loads(request.body.decode("utf-8"))
            except Exception:
                pass
        else:
            payload = dict(request.POST.items())

        items_to_set = []
        if "key" in payload and "value" in payload:
            items_to_set.append((str(payload["key"]).strip(), payload["value"]))
        elif "settings" in payload and isinstance(payload["settings"], dict):
            for k, v in payload["settings"].items():
                items_to_set.append((str(k).strip(), v))
        else:
            for k, v in payload.items():
                if k not in ("csrfmiddlewaretoken",):
                    items_to_set.append((str(k).strip(), v))

        # Non-admins may only change operator-level keys; everything else (policy, kill switches,
        # security, infrastructure) is administrator-only. Validate ALL keys before writing any.
        if not is_admin:
            for k, _v in items_to_set:
                if not _is_operator_setting_key(k):
                    return JsonResponse({
                        "success": False,
                        "error": f"Setting '{k}' requires administrator privileges.",
                        "code": "ADMIN_REQUIRED",
                    }, status=403)

        from governance.services import audit, flags, switches
        for k, v in items_to_set:
            old_val = config_service.get_setting(k, None)
            if k in switches.SWITCHES:
                switches.set_switch(k, str(v).strip().lower() in ("true", "1", "yes", "on"),
                                    actor=request.user, reason="Updated via /api/settings/", request=request)
            elif k.startswith("sync.") or k.startswith("submission.") or k.startswith("vision.") or k.startswith("network.") or k.startswith("storage."):
                config_service.set_setting(k, v)
                if is_admin and old_val != v:
                    audit.record(request.user, "settings.update", target_type="setting", target_id=k,
                                 target_label=k, before={"value": old_val}, after={"value": v},
                                 reason="Updated via /api/settings/", request=request)
            else:
                config_service.set_setting(k, v)
                if is_admin and old_val != v:
                    audit.record(request.user, "settings.update", target_type="setting", target_id=k,
                                 target_label=k, before={"value": old_val}, after={"value": v},
                                 reason="Updated via /api/settings/", request=request)
            if "yolo_weights" in k:
                try:
                    from core.vision import detector
                    detector.set_yolo_weights(v)
                except Exception:
                    pass
            updated_keys.append(k)

        cfg = config_service.load_config()
        db_info = config_service.get_active_database_info()
        effective_dry = config_service.is_dry_run_mode(cfg.get("submission", {}).get("dry_run_mode", True))
        return JsonResponse({
            "success": True,
            "message": f"Updated {len(updated_keys)} setting(s).",
            "updated_keys": updated_keys,
            "dry_run": effective_dry,
            "dry_run_locked": config_service.is_dry_run_enforced_by_backoffice(),
            "submit_step3": cfg.get("submission", {}).get("submit_step3", True),
            "developer_mode": config_service.is_developer_mode() if is_admin else False,
            "user_settings": config_service.get_user_settings(),
            "developer_settings": config_service.get_developer_settings() if is_admin else {},
            "active_shift_date": date_service.get_active_shift_info(),
            "database": db_info.get("display", "SQLite") if is_admin else "Connected & Synchronized",
            "active_engine": db_info.get("vendor", "sqlite") if is_admin else "connected",
        })

    cfg = config_service.load_config()
    db_info = config_service.get_active_database_info()
    effective_dry = config_service.is_dry_run_mode(cfg.get("submission", {}).get("dry_run_mode", True))
    return JsonResponse({
        "success": True,
        "dry_run": effective_dry,
        "dry_run_locked": config_service.is_dry_run_enforced_by_backoffice(),
        "submit_step3": cfg.get("submission", {}).get("submit_step3", True),
        "developer_mode": config_service.is_developer_mode() if is_admin else False,
        "user_settings": config_service.get_user_settings(),
        "developer_settings": config_service.get_developer_settings() if is_admin else {},
        "active_bond": bond_service.get_user_active_bond(request.user),
        "active_shift_date": date_service.get_active_shift_info(),
        "database": db_info.get("display", "SQLite") if is_admin else "Connected & Synchronized",
        "active_engine": db_info.get("vendor", "sqlite") if is_admin else "connected",
        "version": __version__,
        "version_tag": f"v{__version__}",
    })


@require_POST
def api_toggle_dry_run(request: HttpRequest) -> JsonResponse:
    """Toggles or sets safe simulation / dry-run mode for ITMS submissions."""
    if not (request.user and getattr(request.user, "is_authenticated", False)):
        return JsonResponse({"success": False, "error": "Authentication required.", "code": "AUTHENTICATION_REQUIRED"}, status=401)

    from governance.services import authz, switches
    is_admin = bool(authz.is_platform_admin(request.user))
    if authz.enforcement_enabled() and not is_admin:
        return JsonResponse({
            "success": False,
            "error": "Only the administrator can switch dry run on or off.",
            "code": "ADMIN_REQUIRED",
        }, status=403)

    mode_param = request.POST.get("mode") or request.POST.get("dry_run")
    if mode_param is not None and str(mode_param).strip() != "":
        new_val = str(mode_param).strip().lower() in ("true", "1", "yes", "dry_run", "dry")
    else:
        curr = config_service.is_dry_run_mode(True)
        new_val = not curr

    if config_service.is_dry_run_enforced_by_backoffice() and not is_admin and not new_val:
        return JsonResponse({
            "success": False,
            "error": "Dry run mode is locked ON from Backoffice Controls.",
            "code": "BACKOFFICE_LOCKED",
        }, status=403)

    if is_admin:
        switches.set_switch(
            "submission.dry_run_mode",
            new_val,
            actor=request.user,
            reason="Toggled from operator console",
            request=request,
        )
    else:
        config_service.set_setting("submission.dry_run_mode", new_val)
        settings.ITMS_WEB_DRY_RUN = new_val
    return JsonResponse({
        "success": True,
        "dry_run": new_val,
        "dry_run_mode": new_val,
        "dry_run_locked": config_service.is_dry_run_enforced_by_backoffice(),
        "message": f"Simulation mode {'ENABLED' if new_val else 'DISABLED'}.",
    })


@require_GET
def api_check_updates(request: HttpRequest) -> JsonResponse:
    """Checks GitHub Releases for updates."""
    if not (request.user and getattr(request.user, "is_authenticated", False)):
        return JsonResponse({"success": False, "error": "Authentication required.", "code": "AUTHENTICATION_REQUIRED"}, status=401)

    force = request.GET.get("force", "false").lower() in ("true", "1", "yes")
    result = update_service.check_for_updates(force=force)
    return JsonResponse(result)


@require_POST
def api_apply_update(request: HttpRequest) -> JsonResponse:
    """Safely applies pending update from GitHub Releases."""
    if not request.user.is_authenticated:
        return JsonResponse({"success": False, "error": "Authentication required."}, status=401)
    if not request.user.is_superuser:
        return JsonResponse({"success": False, "error": "Administrator privileges required."}, status=403)

    download_url = None
    if request.content_type == "application/json" and request.body:
        try:
            body = json.loads(request.body.decode("utf-8"))
            download_url = body.get("download_url")
        except Exception:
            pass
    if not download_url:
        download_url = request.POST.get("download_url")

    if download_url and not update_service.validate_download_url(download_url):
        return JsonResponse({"success": False, "error": "Untrusted or invalid download URL."}, status=400)

    result = update_service.apply_update(download_url=download_url)
    status_code = 200 if result.get("success") else 400
    return JsonResponse(result, status=status_code)


def _get_dir_disk_stats(path: Path) -> dict:
    try:
        usage = shutil.disk_usage(path)
        return {
            "total_gb": round(usage.total / (1024 ** 3), 1),
            "used_gb": round(usage.used / (1024 ** 3), 1),
            "free_gb": round(usage.free / (1024 ** 3), 1),
        }
    except Exception:
        return {"total_gb": 0, "used_gb": 0, "free_gb": 0}


def api_vault_folder(request: HttpRequest) -> JsonResponse:
    """
    GET: Returns current active Evidence Vault folder, disk space, and presets.
    POST: Updates and persists the Evidence Vault storage location in config.json.
    """
    if not (request.user and getattr(request.user, "is_authenticated", False)):
        return JsonResponse({"success": False, "error": "Authentication required.", "code": "AUTHENTICATION_REQUIRED"}, status=401)

    is_admin = bool(request.user and request.user.is_authenticated and request.user.is_superuser)
    default_vault = (settings.BASE_DIR / "media" / "vault").resolve()
    docs_vault = (Path.home() / "Documents" / "ITMS_Vault").resolve()
    pics_vault = (Path.home() / "Pictures" / "ITMS_Vault").resolve()

    if request.method == "POST":
        if not request.user.is_authenticated:
            return JsonResponse({"success": False, "error": "Authentication required."}, status=401)
        if not is_admin:
            return JsonResponse({"success": False, "error": "Evidence vault folder configuration is restricted to the TUI console."}, status=403)
        new_path_raw = ""
        migrate_files = False
        if request.content_type == "application/json" and request.body:
            try:
                body = json.loads(request.body.decode("utf-8"))
                new_path_raw = str(body.get("path", "")).strip()
                migrate_files = bool(body.get("migrate", False))
            except Exception:
                pass
        if not new_path_raw:
            new_path_raw = request.POST.get("path", "").strip()
            migrate_files = request.POST.get("migrate", "").lower() in ("true", "1", "yes")

        if not new_path_raw:
            return JsonResponse({"success": False, "error": "Folder path cannot be empty."}, status=400)

        if is_prohibited_system_directory(Path(new_path_raw)):
            return JsonResponse({
                "success": False,
                "error": "Specified folder cannot be used as an Evidence Vault because it is a protected system directory."
            }, status=400)

        # Handle presets and safe custom vault paths
        if new_path_raw.lower() in ("default", "media/vault", "media\\vault"):
            target_path = default_vault
        elif new_path_raw.lower() in ("documents", "docs"):
            target_path = docs_vault
        elif new_path_raw.lower() in ("pictures", "pics"):
            target_path = pics_vault
        else:
            media_root = (settings.BASE_DIR / "media").resolve()
            leaf_name = Path(new_path_raw).name
            cand = (media_root / leaf_name).resolve()
            try:
                cand.relative_to(media_root)
                target_path = cand
            except ValueError:
                return JsonResponse({
                    "success": False,
                    "error": "Custom vault directory must reside within authorized application folders."
                }, status=400)

        if is_prohibited_system_directory(target_path):
            return JsonResponse({
                "success": False,
                "error": f"Directory '{target_path}' cannot be used as an Evidence Vault because it is a protected system directory."
            }, status=400)

        old_vault = vault_service.get_vault_root().resolve()

        try:
            target_path.mkdir(parents=True, exist_ok=True)
            # Test write access
            test_probe = target_path / f".write_test_{uuid.uuid4().hex[:6]}"
            test_probe.write_text("ok", encoding="utf-8")
            test_probe.unlink(missing_ok=True)
        except Exception as exc:
            return JsonResponse({"success": False, "error": f"Cannot write to specified directory: {exc}"}, status=400)

        # Migrate existing files if requested
        migrated_count = 0
        if migrate_files and old_vault != target_path and old_vault.is_dir():
            try:
                for item in old_vault.rglob("*"):
                    if item.is_file():
                        rel = item.relative_to(old_vault)
                        dest = target_path / rel
                        dest.parent.mkdir(parents=True, exist_ok=True)
                        if not dest.exists():
                            shutil.copy2(item, dest)
                            migrated_count += 1
            except Exception as exc:
                logger.warning("Error migrating vault files: %s", exc)

        # Set and persist new vault path
        vault_service.set_vault_root(target_path)
        stats = _get_dir_disk_stats(target_path)

        return JsonResponse({
            "success": True,
            "message": f"Evidence vault location updated to '{target_path}'.",
            "vault_path": str(target_path),
            "is_default": target_path == default_vault,
            "migrated_count": migrated_count,
            "stats": stats,
        })

    # GET request
    current_vault = vault_service.get_vault_root().resolve()
    stats = _get_dir_disk_stats(current_vault)
    is_default = (current_vault == default_vault)

    try:
        photo_count = sum(1 for p in current_vault.rglob("*") if p.suffix.lower() in vault_service.VALID_EXTENSIONS)
    except Exception:
        photo_count = EvidenceImage.objects.count()

    if not is_admin:
        return JsonResponse({
            "success": True,
            "vault_path": "Server Managed",
            "is_default": is_default,
            "photo_count": photo_count,
            "stats": {"free_gb": stats.get("free_gb", 0), "total_gb": stats.get("total_gb", 0)},
            "presets": {},
            "is_restricted": True,
        })

    return JsonResponse({
        "success": True,
        "vault_path": str(current_vault),
        "is_default": is_default,
        "photo_count": photo_count,
        "stats": stats,
        "presets": {
            "default": str(default_vault),
            "documents": str(docs_vault),
            "pictures": str(pics_vault),
        },
    })


def api_browse_vault_folder(request: HttpRequest) -> JsonResponse:
    """
    Launches the host operating system's native folder browser dialog
    and returns the selected folder path with input sanitization and command injection defense.
    """
    if not request.user.is_authenticated:
        return JsonResponse({"success": False, "error": "Authentication required to open native folder browser."}, status=401)
    if not request.user.is_superuser:
        return JsonResponse({"success": False, "error": "Folder browser is restricted to server administrators."}, status=403)

    current_vault = vault_service.get_vault_root().resolve()
    selected_path = None

    try:
        if sys.platform == "win32":
            # Modern Windows FolderBrowserDialog via PowerShell with safe environment parameter passing
            env = os.environ.copy()
            env["ITMS_INITIAL_DIR"] = str(current_vault)
            ps_script = """
Add-Type -AssemblyName System.Windows.Forms
$dialog = New-Object System.Windows.Forms.FolderBrowserDialog
$dialog.Description = 'Select Evidence Vault Storage Folder'
$dialog.ShowNewFolderButton = $true
$initDir = $env:ITMS_INITIAL_DIR
if ($initDir -and (Test-Path -LiteralPath $initDir)) {
    $dialog.SelectedPath = $initDir
}
$form = New-Object System.Windows.Forms.Form
$form.TopMost = $true
$res = $dialog.ShowDialog($form)
if ($res -eq [System.Windows.Forms.DialogResult]::OK) {
    Write-Output $dialog.SelectedPath
}
"""
            proc = subprocess.run(
                ["powershell.exe", "-NoProfile", "-NonInteractive", "-Command", ps_script],
                capture_output=True,
                text=True,
                timeout=120,
                env=env,
                check=False,
            )
            out = proc.stdout.strip()
            if out and os.path.isdir(out):
                selected_path = out
        elif sys.platform == "darwin":
            clean_initial = str(current_vault).replace('"', '\\"').replace('\\', '\\\\')
            as_cmd = f'POSIX path of (choose folder with prompt "Select Evidence Vault Storage Folder" default location POSIX file "{clean_initial}")'
            proc = subprocess.run(["osascript", "-e", as_cmd], capture_output=True, text=True, timeout=120, check=False)
            out = proc.stdout.strip()
            if out and os.path.isdir(out):
                selected_path = out
        elif sys.platform == "linux":
            if shutil.which("zenity"):
                proc = subprocess.run(
                    ["zenity", "--file-selection", "--directory", f"--filename={current_vault}/", "--title=Select Evidence Vault Storage Folder"],
                    capture_output=True,
                    text=True,
                    timeout=120,
                    check=False,
                )
                out = proc.stdout.strip()
                if out and os.path.isdir(out):
                    selected_path = out
    except subprocess.TimeoutExpired:
        return JsonResponse({"success": False, "canceled": True, "error": "Folder selection timed out."})
    except Exception as exc:
        logger.warning("Native folder picker invocation error: %s", exc)

    if selected_path:
        return JsonResponse({
            "success": True,
            "selected_path": selected_path,
            "canceled": False,
        })
    else:
        return JsonResponse({
            "success": True,
            "selected_path": None,
            "canceled": True,
        })


def _x_accel_path(target: Path, vault_root: Path, media_root: Path) -> str:
    """With CLOSE_MEDIA_X_ACCEL=1 (server, nginx-close.conf has the internal locations), the internal
    nginx path for a checked file; "" means Django streams it itself."""
    import os
    from urllib.parse import quote
    if os.environ.get("CLOSE_MEDIA_X_ACCEL", "") != "1":
        return ""
    for prefix, root in (("/_close_vault/", vault_root), ("/_close_media/", media_root)):
        try:
            rel = target.relative_to(root)
        except ValueError:
            continue
        return prefix + quote(str(rel).replace("\\", "/"))
    return ""


def serve_media(request: HttpRequest, path: str) -> HttpResponse:
    """
    Dynamically serves photographic evidence and crops with strict path traversal protection.
    Resolves vault files against the active vault root, even if outside MEDIA_ROOT.
    Includes strict path traversal guards to prevent arbitrary file disclosure.
    """
    if not (request.user and getattr(request.user, "is_authenticated", False)):
        return HttpResponse("Unauthorized media access", status=401, content_type="text/plain")

    import mimetypes

    from django.http import FileResponse, Http404

    clean_path = path.replace("\\", "/").strip("/")

    # Reject null bytes, empty paths, and path traversal attempts
    if not clean_path or "\x00" in clean_path or ".." in clean_path.split("/"):
        raise Http404("Invalid media path")

    target_suffix = Path(clean_path).suffix.lower()
    if target_suffix in FORBIDDEN_MEDIA_EXTENSIONS:
        raise Http404("Forbidden media file type")

    vault_root = vault_service.get_vault_root().resolve()
    media_root = Path(settings.MEDIA_ROOT).resolve()

    # Normalize clean_path if it starts with 'media/'
    normalized_path = clean_path
    if normalized_path.startswith("media/"):
        normalized_path = normalized_path[6:].lstrip("/")

    candidate_files = []

    # Check if path starts with 'vault/'
    if normalized_path.startswith("vault/"):
        sub_rel = normalized_path[6:].lstrip("/")
        candidate_files.append((vault_root / sub_rel, vault_root))

    # Check vault root directly
    candidate_files.append((vault_root / normalized_path, vault_root))

    # Fallback to settings.MEDIA_ROOT (e.g. for crops/)
    candidate_files.append((media_root / normalized_path, media_root))
    candidate_files.append((media_root / clean_path, media_root))

    # Delegate to vault_service.resolve_vault_path for comprehensive resolution
    service_resolved = vault_service.resolve_vault_path(normalized_path)
    if service_resolved != vault_root and service_resolved.is_file():
        candidate_files.append((service_resolved, vault_root if service_resolved.is_relative_to(vault_root) else media_root))

    for target, base_dir in candidate_files:
        try:
            resolved_target = target.resolve()
            if (
                resolved_target.is_file()
                and (resolved_target.is_relative_to(vault_root) or resolved_target.is_relative_to(media_root) or resolved_target.is_relative_to(base_dir))
                and not resolved_target.name.startswith(".")
                and resolved_target.suffix.lower() not in FORBIDDEN_MEDIA_EXTENSIONS
            ):
                mime, _ = mimetypes.guess_type(str(resolved_target))
                st = resolved_target.stat()
                etag = f'W/"{st.st_size:x}-{int(st.st_mtime):x}"'
                if etag in (request.META.get("HTTP_IF_NONE_MATCH") or ""):
                    not_modified = HttpResponse(status=304)
                    not_modified["ETag"] = etag
                    not_modified["Cache-Control"] = "private, max-age=86400"
                    return not_modified
                accel = _x_accel_path(resolved_target, vault_root, media_root)
                if accel:
                    # nginx sends the file (CLOSE_MEDIA_X_ACCEL=1): the request thread is free at once.
                    response = HttpResponse(content_type=mime or "image/jpeg")
                    response["X-Accel-Redirect"] = accel
                else:
                    response = FileResponse(resolved_target.open("rb"), content_type=mime or "image/jpeg")
                response["ETag"] = etag
                # Private: evidence photos are per-user and must never sit in shared caches.
                response["Cache-Control"] = "private, max-age=86400"
                return response
        except (ValueError, RuntimeError, OSError):
            continue

    raise Http404("Media file not found")




def api_browse_path(request: HttpRequest) -> JsonResponse:
    if not request.user.is_authenticated:
        return JsonResponse({"success": False, "error": "Authentication required"}, status=401)
        
    try:
        import json
        data = json.loads(request.body)
        browse_type = data.get("type", "folder")
        title = data.get("title", "Select Path")
        initial_dir = data.get("initial_dir", "")
    except Exception:
        browse_type = request.GET.get("type", "folder")
        title = request.GET.get("title", "Select Path")
        initial_dir = request.GET.get("initial_dir", "")

    if sys.platform == "win32":
        import subprocess
        env = os.environ.copy()
        env["ITMS_INITIAL_DIR"] = str(initial_dir)
        env["ITMS_TITLE"] = str(title)
        
        if browse_type == "file":
            ps_script = '''
Add-Type -AssemblyName System.Windows.Forms
$dialog = New-Object System.Windows.Forms.OpenFileDialog
$dialog.Title = $env:ITMS_TITLE
$dialog.Filter = "All Files (*.*)|*.*|PyTorch/ONNX Models (*.pt;*.onnx)|*.pt;*.onnx"
if ($env:ITMS_INITIAL_DIR -and (Test-Path -LiteralPath $env:ITMS_INITIAL_DIR)) {
    $dialog.InitialDirectory = $env:ITMS_INITIAL_DIR
}
$form = New-Object System.Windows.Forms.Form
$form.TopMost = $true
$res = $dialog.ShowDialog($form)
if ($res -eq [System.Windows.Forms.DialogResult]::OK) {
    Write-Output $dialog.FileName
}
'''
        else:
            ps_script = '''
Add-Type -AssemblyName System.Windows.Forms
$dialog = New-Object System.Windows.Forms.FolderBrowserDialog
$dialog.Description = $env:ITMS_TITLE
$dialog.ShowNewFolderButton = $true
if ($env:ITMS_INITIAL_DIR -and (Test-Path -LiteralPath $env:ITMS_INITIAL_DIR)) {
    $dialog.SelectedPath = $env:ITMS_INITIAL_DIR
}
$form = New-Object System.Windows.Forms.Form
$form.TopMost = $true
$res = $dialog.ShowDialog($form)
if ($res -eq [System.Windows.Forms.DialogResult]::OK) {
    Write-Output $dialog.SelectedPath
}
'''
        try:
            result = subprocess.run(["powershell", "-STA", "-WindowStyle", "Hidden", "-NoProfile", "-Command", ps_script], capture_output=True, text=True, env=env)
            out = result.stdout.strip()
            if out:
                return JsonResponse({"success": True, "selected_path": out})
            return JsonResponse({"success": False, "canceled": True})
        except Exception as e:
            return JsonResponse({"success": False, "error": str(e)})
            
    return JsonResponse({"success": False, "error": "Native browsing not supported on this OS"})


def api_shift_date(request: HttpRequest) -> JsonResponse:
    """
    GET: Returns current active shift date and available shift dates.
    POST: Sets the system-wide active operating shift date.
    When updated, all features (Reports, Stock Management, Explorer) follow this date.
    """
    if request.method == "POST":
        target = ""
        if request.content_type == "application/json" and request.body:
            try:
                body = json.loads(request.body.decode("utf-8"))
                target = body.get("target_date") or body.get("date") or body.get("suffix") or body.get("mode") or ""
            except Exception:
                pass
        else:
            target = request.POST.get("target_date") or request.POST.get("date") or request.POST.get("suffix") or request.POST.get("mode") or ""

        # The working day is per person (session); it never changes anyone else's day or the server default.
        target_str = str(target).strip()
        today = date_service.today_kampala()
        if target_str.lower() in ("today", "live", ""):
            day = today
        elif target_str.lower() == "yesterday":
            day = date_service.yesterday_kampala()
        else:
            day = date_service.parse_date_input(target_str) if target_str.upper() != "ALL" else None
            if day is None:
                return JsonResponse({"success": False, "error": "Choose a day."}, status=400)
        day = date_service.clamp_working_day(day)
        request.session[date_service.WORKING_DAY_SESSION_KEY] = day.isoformat()
        tokens = date_service.set_request_working_day(day)
        try:
            active_shift = date_service.get_active_shift_info()
        finally:
            date_service.reset_request_working_day(tokens)
        try:
            from core.services import background
            background.request("order_sync", "notify_day_orders_detected", active_shift.get("suffix"))
        except Exception:
            pass
        return JsonResponse({
            "success": True,
            "message": f"Active operating shift date set to {active_shift['display']}",
            "active_shift": active_shift,
        })

    # GET
    return JsonResponse({
        "success": True,
        "active_shift": date_service.get_active_shift_info(),
        "available_dates": date_service.get_available_shift_dates(),
    })
