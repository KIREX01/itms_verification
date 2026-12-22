"""
Evidence photo upload, batch ingestion, and batch management.
"""
import logging
from pathlib import Path

from django.contrib import messages
from django.contrib.auth.decorators import login_required
from django.db.models import Count, Q
from django.http import HttpRequest, HttpResponse, JsonResponse
from django.shortcuts import render
from django.utils import timezone
from django.views.decorators.csrf import csrf_exempt
from django.views.decorators.http import require_GET, require_POST

from core.models import (
    EvidenceImage,
    IngestionBatch,
    VehicleInstallationPair,
)
from core.services import vault_service

logger = logging.getLogger(__name__)


@login_required(login_url="/login/")
def upload_photos_view(request: HttpRequest) -> HttpResponse:
    """
    Web Upload Interface for operators to drag-and-drop or select photos.
    Supports separate front and rear photo uploads as well as general batches.
    """
    if request.method == "POST":
        front_files = request.FILES.getlist("front_photos")
        rear_files = request.FILES.getlist("rear_photos")
        general_files = request.FILES.getlist("photos")
        batch_label = request.POST.get("batch_label", "").strip() or "Web Upload"

        total_count = len(front_files) + len(rear_files) + len(general_files)
        if total_count == 0:
            if request.headers.get("X-Requested-With") == "XMLHttpRequest" or "application/json" in request.headers.get("Accept", ""):
                return JsonResponse({"success": False, "error": "No image files selected."}, status=400)
            messages.error(request, "No image files were selected for upload.")
            return render(request, "core/upload.html")

        batch = vault_service.create_ingestion_batch(
            source_type=IngestionBatch.SourceType.WEB,
            source_label=batch_label,
            user=request.user,
        )

        results = []
        new_images = []

        # Process FRONT photos
        for f in front_files:
            img, status = vault_service.ingest_uploaded_file(f, batch=batch, orientation_override="FRONT", update_batch=False)
            if img and status == "INGESTED":
                new_images.append(img)
            results.append({
                "name": f.name,
                "status": status,
                "orientation": "FRONT",
                "id": str(img.id) if img else None,
                "vault_file": img.vault_file if img else None,
            })

        # Process REAR photos
        for f in rear_files:
            img, status = vault_service.ingest_uploaded_file(f, batch=batch, orientation_override="REAR", update_batch=False)
            if img and status == "INGESTED":
                new_images.append(img)
            results.append({
                "name": f.name,
                "status": status,
                "orientation": "REAR",
                "id": str(img.id) if img else None,
                "vault_file": img.vault_file if img else None,
            })

        # Process General photos (detect orientation from filename or path)
        for f in general_files:
            img, status = vault_service.ingest_uploaded_file(f, batch=batch, update_batch=False)
            if img and status == "INGESTED":
                new_images.append(img)
            results.append({
                "name": f.name,
                "status": status,
                "orientation": img.orientation if img else "",
                "id": str(img.id) if img else None,
                "vault_file": img.vault_file if img else None,
            })

        # Plates are read by the background reader (this request no longer holds a server thread
        # for minutes while it reads each photo).
        if new_images:
            try:
                from core.services.pipeline_runner import runner as pipeline_runner
                pipeline_runner.request_batch(batch.batch_id, "full_pipeline", light=False)
            except Exception as ve:
                logger.warning("Could not queue plate reading for batch %s: %s", batch.batch_id, ve)

        # Aggregate batch counts in a single update instead of per-image saves
        batch.total_files = len(results)
        batch.ingested_count = sum(1 for r in results if r["status"] == "INGESTED")
        batch.duplicate_count = sum(1 for r in results if r["status"] == "DUPLICATE_SKIPPED")
        batch.failed_count = sum(1 for r in results if r["status"] in ("INVALID_EXT", "READ_ERROR"))
        batch.save(update_fields=["total_files", "ingested_count", "duplicate_count", "failed_count"])

        counts = batch.images.aggregate(
            front=Count("id", filter=Q(orientation="FRONT")),
            rear=Count("id", filter=Q(orientation="REAR")),
        )
        front_count = counts["front"] or 0
        rear_count = counts["rear"] or 0
        is_symmetric = (front_count == rear_count and front_count > 0)
        discrepancy = abs(front_count - rear_count)

        count_warning = ""
        if front_count > 0 and rear_count > 0 and not is_symmetric:
            missing_side = "REAR" if front_count > rear_count else "FRONT"
            count_warning = f"⚠️ Photo count mismatch: {front_count} Front vs {rear_count} Rear ({discrepancy} missing from {missing_side}). Pairs will be incomplete."
            messages.warning(request, count_warning)
        elif front_count > 0 and rear_count > 0 and is_symmetric:
            messages.success(request, f"✓ Symmetric batch validated: {front_count} Front and {rear_count} Rear photos uploaded into {batch.batch_id} (1:1 ratio).")
        elif front_count > 0 and rear_count == 0:
            count_warning = f"⚠️ Incomplete upload: {front_count} Front photos uploaded without any Rear photos."
            messages.warning(request, count_warning)
        elif rear_count > 0 and front_count == 0:
            count_warning = f"⚠️ Incomplete upload: {rear_count} Rear photos uploaded without any Front photos."
            messages.warning(request, count_warning)

        # Automatically execute initial association & order matching on newly uploaded batch
        try:
            from core.matcher import association, order_matcher
            association.run_association(batch_id=batch.batch_id)
            order_matcher.match_all_pending_pairs()
        except Exception as assoc_err:
            logger.warning("Auto-association warning on upload %s: %s", batch.batch_id, assoc_err)

        pairs_count = VehicleInstallationPair.objects.filter(Q(front_image__batch=batch) | Q(rear_image__batch=batch)).count()

        from core.services import app_logging
        app_logging.event(
            "UPLOAD",
            "Batch uploaded and queued",
            batch=batch.batch_id,
            total=batch.total_files,
            ingested=batch.ingested_count,
            duplicates=batch.duplicate_count,
            failed=batch.failed_count,
            pairs=pairs_count,
        )

        # AJAX / JSON response
        if request.headers.get("X-Requested-With") == "XMLHttpRequest" or "application/json" in request.headers.get("Accept", ""):
            return JsonResponse({
                "pairs_count": pairs_count,
                "success": True,
                "batch_id": batch.batch_id,
                "batch_label": batch.source_label,
                "total_files": batch.total_files,
                "ingested": batch.ingested_count,
                "ingested_count": batch.ingested_count,
                "duplicates": batch.duplicate_count,
                "duplicate_count": batch.duplicate_count,
                "failed": batch.failed_count,
                "failed_count": batch.failed_count,
                "front_count": front_count,
                "rear_count": rear_count,
                "is_symmetric": is_symmetric,
                "discrepancy": discrepancy,
                "count_warning": count_warning,
                "results": results,
            })

        # Regular HTML response
        context = {
            "batch": batch,
            "front_count": front_count,
            "rear_count": rear_count,
            "is_symmetric": is_symmetric,
            "discrepancy": discrepancy,
            "count_warning": count_warning,
            "results": results,
            "success": True,
        }
        return render(request, "core/upload.html", context)

    recent_batches = IngestionBatch.objects.all().order_by("-created_at")[:10]
    return render(request, "core/upload.html", {"recent_batches": recent_batches})


@require_POST
def api_upload_photos(request: HttpRequest) -> JsonResponse:
    """REST API endpoint for multi-photo upload from curl or third-party tools."""
    if not (request.user and getattr(request.user, "is_authenticated", False)):
        return JsonResponse({"success": False, "error": "Authentication required.", "code": "AUTHENTICATION_REQUIRED"}, status=401)

    if request.method != "POST":
        return JsonResponse({"error": "Method not allowed. Use POST."}, status=405)

    front_files = request.FILES.getlist("front_photos")
    rear_files = request.FILES.getlist("rear_photos")
    general_files = request.FILES.getlist("photos")

    if not (front_files or rear_files or general_files):
        return JsonResponse({"error": "No files provided under 'front_photos', 'rear_photos', or 'photos'."}, status=400)

    batch_label = request.POST.get("batch_label", "").strip() or "API Upload"
    batch = vault_service.create_ingestion_batch(
        source_type=IngestionBatch.SourceType.API,
        source_label=batch_label,
        user=request.user,
    )

    items = []
    new_images = []
    for f in front_files:
        img, status = vault_service.ingest_uploaded_file(f, batch=batch, orientation_override="FRONT", update_batch=False)
        if img and status == "INGESTED":
            new_images.append(img)
        items.append({
            "filename": f.name,
            "status": status,
            "orientation": "FRONT",
            "id": str(img.id) if img else None,
            "vault_file": img.vault_file if img else None,
        })

    for f in rear_files:
        img, status = vault_service.ingest_uploaded_file(f, batch=batch, orientation_override="REAR", update_batch=False)
        if img and status == "INGESTED":
            new_images.append(img)
        items.append({
            "filename": f.name,
            "status": status,
            "orientation": "REAR",
            "id": str(img.id) if img else None,
            "vault_file": img.vault_file if img else None,
        })

    for f in general_files:
        img, status = vault_service.ingest_uploaded_file(f, batch=batch, update_batch=False)
        if img and status == "INGESTED":
            new_images.append(img)
        items.append({
            "filename": f.name,
            "status": status,
            "orientation": img.orientation if img else "",
            "id": str(img.id) if img else None,
            "vault_file": img.vault_file if img else None,
        })

    # The web app sends defer_processing=1 and starts the pipeline for this batch right after,
    # so the upload answers as soon as the photos are saved (no minutes-long wait on a phone).
    defer = str(request.POST.get("defer_processing", "")).strip().lower() in ("1", "true", "yes")

    # Run vision pipeline on each newly ingested photo for ALPR plate detection
    for new_img in ([] if defer else new_images):
        try:
            vault_service.process_single_image_vision(new_img)
        except Exception as ve:
            logger.warning("Vision processing warning for API uploaded image %s: %s", new_img.id, ve)

    # Aggregate batch counts in a single update
    batch.total_files = len(items)
    batch.ingested_count = sum(1 for item in items if item["status"] == "INGESTED")
    batch.duplicate_count = sum(1 for item in items if item["status"] == "DUPLICATE_SKIPPED")
    batch.failed_count = sum(1 for item in items if item["status"] in ("INVALID_EXT", "READ_ERROR"))
    batch.save(update_fields=["total_files", "ingested_count", "duplicate_count", "failed_count"])

    counts = batch.images.aggregate(
        front=Count("id", filter=Q(orientation="FRONT")),
        rear=Count("id", filter=Q(orientation="REAR")),
    )
    front_count = counts["front"] or 0
    rear_count = counts["rear"] or 0
    is_symmetric = (front_count == rear_count and front_count > 0)
    discrepancy = abs(front_count - rear_count)

    # Automatic initial association & order matching (the pipeline does this when deferred)
    if not defer:
        try:
            from core.matcher import association, order_matcher
            association.run_association(batch_id=batch.batch_id)
            order_matcher.match_all_pending_pairs()
        except Exception as assoc_err:
            logger.warning("Auto-association warning on API upload %s: %s", batch.batch_id, assoc_err)

    pairs_count = VehicleInstallationPair.objects.filter(Q(front_image__batch=batch) | Q(rear_image__batch=batch)).count()

    return JsonResponse({
        "success": True,
        "batch_id": batch.batch_id,
        "processing_deferred": defer,
        "pairs_count": pairs_count,
        "source_type": batch.source_type,
        "source_label": batch.source_label,
        "total_files": batch.total_files,
        "ingested_count": batch.ingested_count,
        "ingested": batch.ingested_count,
        "duplicate_count": batch.duplicate_count,
        "duplicates": batch.duplicate_count,
        "failed_count": batch.failed_count,
        "failed": batch.failed_count,
        "front_count": front_count,
        "rear_count": rear_count,
        "is_symmetric": is_symmetric,
        "discrepancy": discrepancy,
        "items": items,
    }, status=201)


def api_batch_detail(request: HttpRequest, batch_id: str) -> JsonResponse:
    """Returns batch metadata and list of associated images with pair assignments."""
    if not (request.user and getattr(request.user, "is_authenticated", False)):
        return JsonResponse({"success": False, "error": "Authentication required.", "code": "AUTHENTICATION_REQUIRED"}, status=401)

    batch = IngestionBatch.objects.filter(batch_id=batch_id).first()
    if not batch:
        return JsonResponse({"success": False, "error": f"Batch '{batch_id}' not found."}, status=404)
    batch_images = list(batch.images.all())
    image_ids = [img.id for img in batch_images]

    # Find pairs associated with any image in this batch
    pairs = VehicleInstallationPair.objects.filter(
        Q(front_image_id__in=image_ids) | Q(rear_image_id__in=image_ids)
    ).select_related("order")

    pair_map = {}
    for p in pairs:
        if p.front_image_id:
            pair_map[p.front_image_id] = (p, "FRONT")
        if p.rear_image_id:
            pair_map[p.rear_image_id] = (p, "REAR")

    images = []
    for img in batch_images:
        p_info = None
        if img.id in pair_map:
            p, role = pair_map[img.id]
            p_info = {
                "pair_id": p.id,
                "detected_plate": p.registration_number_detected,
                "verification_status": p.verification_status,
                "role": role,
                "order_number": p.order.order_number if p.order else None,
                "order_plate": p.order.registration_number if p.order else None,
            }

        vault_path = str(img.vault_file).replace("\\", "/").strip().lstrip("/")
        img_url = f"/{vault_path}" if vault_path.startswith("media/") else f"/media/{vault_path}"
        thumb_path = str(img.thumbnail_file or "").replace("\\", "/").strip().lstrip("/")
        thumb_url = (f"/{thumb_path}" if thumb_path.startswith("media/") else f"/media/{thumb_path}") if thumb_path else None
        preview_path = str(img.preview_file or "").replace("\\", "/").strip().lstrip("/")
        preview_url = (f"/{preview_path}" if preview_path.startswith("media/") else f"/media/{preview_path}") if preview_path else None
        images.append({
            "id": str(img.id),
            "file_name": Path(img.original_source_path or img.vault_file).name,
            "url": img_url,
            "thumb_url": thumb_url,
            "preview_url": preview_url,
            "vault_file": vault_path,
            "status": img.status,
            "orientation": img.orientation,
            "detected_plate": img.detected_plate,
            "ocr_confidence": round(img.ocr_confidence * 100, 1) if img.ocr_confidence is not None else None,
            "captured_at": img.captured_at.strftime("%Y-%m-%d %H:%M:%S") if img.captured_at else None,
            "file_size_kb": round(img.file_size_bytes / 1024, 1) if img.file_size_bytes else 0,
            "pair": p_info,
        })

    pairs_count = VehicleInstallationPair.objects.filter(Q(front_image__batch=batch) | Q(rear_image__batch=batch)).count()

    return JsonResponse({
        "success": True,
        "batch_id": batch.batch_id,
        "pairs_count": pairs_count,
        "source_type": batch.source_type,
        "source_label": batch.source_label,
        "created_at": batch.created_at.strftime("%Y-%m-%d %H:%M:%S") if batch.created_at else "",
        "total_files": batch.total_files,
        "ingested_count": batch.ingested_count,
        "duplicate_count": batch.duplicate_count,
        "failed_count": batch.failed_count,
        "images": images,
    })


@require_GET
def api_batches_list(request: HttpRequest) -> JsonResponse:
    """Returns list of photo ingestion batches with shift scope filtering."""
    if not (request.user and getattr(request.user, "is_authenticated", False)):
        return JsonResponse({"success": False, "error": "Authentication required.", "code": "AUTHENTICATION_REQUIRED"}, status=401)

    from core.services import account_scope, bond_service, date_service
    date_param = (
        request.GET.get("date")
        or request.GET.get("date_suffix")
        or request.GET.get("suffix")
        or request.GET.get("target_date")
    )
    is_all_dates = bool(date_param and str(date_param).strip().upper() == "ALL")
    target_date = None
    if date_param and not is_all_dates and str(date_param).strip() != "":
        target_date = date_service.parse_date_input(date_param)

    today = target_date or date_service.today_kampala()
    scope = request.GET.get("scope", "DATE" if target_date else "ALL" if is_all_dates else "SHIFT").upper().strip()

    qs = IngestionBatch.objects.all().order_by("-created_at")
    envelope = getattr(request, "envelope", None)
    allowed_bonds = bond_service.get_user_allowed_bond_codes(request.user)
    if envelope and envelope.is_valid and envelope.facility_code:
        qs = qs.filter(
            Q(facility_code=envelope.facility_code) | Q(facility_code="") | Q(facility_code__isnull=True)
        )
    elif allowed_bonds is not None:
        qs = qs.filter(facility_code__in=allowed_bonds)
    else:
        from governance.services import authz
        if not authz.is_platform_admin(request.user):
            itms_acc = account_scope.capture_account_for(request.user)
            if itms_acc or authz.enforcement_enabled():
                own_q = Q(operator=request.user)
                if itms_acc:
                    own_q |= Q(account_email__iexact=itms_acc)
                qs = qs.filter(own_q)
    # Shared per facility: every operator sees the facility's batches, matching the
    # Review Queue (api_pairs_list), which is scoped by facility, not by operator.

    latest_batch = qs.first()
    total_batches = qs.count()
    today_batches_cnt = qs.filter(created_at__date=today).count()
    carryover_batches_cnt = qs.exclude(created_at__date=today).count()

    if is_all_dates or scope == "ALL":
        # All batches across history - no date restriction
        pass
    elif target_date:
        qs = qs.filter(date_service.batches_on_date_q(target_date))
    elif scope in ("TODAY", "SHIFT", "DATE"):
        qs = qs.filter(date_service.batches_on_date_q(date_service.today_kampala()))
    elif scope == "ACTIVE_BATCH" and latest_batch:
        qs = qs.filter(id=latest_batch.id)
    elif scope == "CARRYOVER":
        live_today = date_service.today_kampala()
        qs = qs.exclude(created_at__date=live_today)

    def _local(dt):
        # Display and compare in Kampala time, not UTC (UTC is 3h behind and shifts
        # batches made between 00:00 and 03:00 onto the previous day).
        return timezone.localtime(dt, date_service.KAMPALA_TZ)

    batches = [
        {
            "id": str(b.id),
            "batch_id": b.batch_id,
            "source_type": b.source_type,
            "source_label": b.source_label,
            "created_at": _local(b.created_at).strftime("%Y-%m-%d %H:%M:%S"),
            "created_date": _local(b.created_at).strftime("%Y-%m-%d"),
            "is_today": bool(b.created_at and _local(b.created_at).date() == today),
            "is_latest": bool(latest_batch and b.id == latest_batch.id),
            "total_files": b.total_files,
            "ingested_count": b.ingested_count,
            "duplicate_count": b.duplicate_count,
            "failed_count": b.failed_count,
        }
        for b in qs[:60]
    ]
    date_suffix = date_service.format_date_suffix(today) if today else ""
    return JsonResponse({
        "success": True,
        "batches": batches,
        "scope": scope,
        "target_date": today.isoformat() if today else None,
        "date_suffix": date_suffix,
        "latest_batch_id": latest_batch.batch_id if latest_batch else None,
        "total_batches": total_batches,
        "today_batches": today_batches_cnt,
        "carryover_batches": carryover_batches_cnt,
    })


@require_GET
def api_batch_candidates(request: HttpRequest, batch_id: str) -> JsonResponse:
    """Returns candidate photos from a batch for the replacement image picker modal."""
    if not (request.user and getattr(request.user, "is_authenticated", False)):
        return JsonResponse({"success": False, "error": "Authentication required.", "code": "AUTHENTICATION_REQUIRED"}, status=401)

    batch = IngestionBatch.objects.filter(batch_id=batch_id).first()
    if not batch:
        return JsonResponse({"success": False, "error": f"Batch '{batch_id}' not found."}, status=404)

    orientation_filter = request.GET.get("orientation", "ALL").upper().strip()
    unassigned_only = request.GET.get("unassigned_only", "false").lower().strip() in ("true", "1", "yes")

    qs = batch.images.filter(is_file_pruned=False)
    if orientation_filter in ("FRONT", "REAR"):
        qs = qs.filter(orientation=orientation_filter)

    # Active pairs in this batch
    pairs = VehicleInstallationPair.objects.filter(
        is_deleted=False
    ).filter(
        Q(front_image__batch=batch) | Q(rear_image__batch=batch)
    )
    pair_map = {}
    for p in pairs:
        if p.front_image_id:
            pair_map[p.front_image_id] = p.id
        if p.rear_image_id:
            pair_map[p.rear_image_id] = p.id

    candidates = []
    made_here = 0   # previews made inside this request (each takes a moment): a few, the rest in the background
    late = []
    for img in qs:
        is_assigned = (img.id in pair_map)
        if unassigned_only and is_assigned:
            continue

        vault_p = str(img.vault_file).replace("\\", "/").strip().lstrip("/")
        img_url = f"/{vault_p}" if vault_p.startswith("media/") else f"/media/{vault_p}"

        # Ensure high-fidelity preview and thumbnail exist
        if not img.preview_file or not img.thumbnail_file:
            if made_here < 6:
                made_here += 1
                try:
                    vault_service.ensure_image_thumbnails(img)
                except Exception:
                    pass
            else:
                late.append(img.pk)

        thumb_p = str(img.thumbnail_file or "").replace("\\", "/").strip().lstrip("/")
        thumb_url = (f"/{thumb_p}" if thumb_p.startswith("media/") else f"/media/{thumb_p}") if thumb_p else img_url
        preview_p = str(img.preview_file or "").replace("\\", "/").strip().lstrip("/")
        preview_url = (f"/{preview_p}" if preview_p.startswith("media/") else f"/media/{preview_p}") if preview_p else img_url

        candidates.append({
            "id": str(img.id),
            "url": img_url,
            "thumb_url": thumb_url,
            "preview_url": preview_url,
            "orientation": img.orientation,
            "detected_plate": img.detected_plate,
            "ocr_confidence": round(img.ocr_confidence * 100, 1) if img.ocr_confidence is not None else None,
            "captured_at": img.captured_at.strftime("%H:%M:%S") if img.captured_at else "",
            "is_assigned": is_assigned,
            "current_pair_id": pair_map.get(img.id),
        })

    if late:
        _make_previews_later(late)

    return JsonResponse({
        "success": True,
        "batch_id": batch.batch_id,
        "candidates": candidates,
        "count": len(candidates),
    })


def _make_previews_later(image_ids) -> None:
    """Makes missing previews off the request thread; the next look at the list gets the small files."""
    import threading

    from core.services import bond_scope

    def run():
        from django.db import close_old_connections
        try:
            for img in EvidenceImage.objects.filter(pk__in=list(image_ids)):
                try:
                    vault_service.ensure_image_thumbnails(img)
                except Exception as exc:
                    logger.debug("Preview not made for %s: %s", img.pk, exc)
        finally:
            close_old_connections()
    threading.Thread(target=bond_scope.carry(run), daemon=True, name="CLOSE-Previews").start()


@require_POST
def api_replace_batch_image(request: HttpRequest, image_id: str) -> JsonResponse:
    """Replaces a photo directly in a batch and updates any referencing active pairs."""
    if not (request.user and getattr(request.user, "is_authenticated", False)):
        return JsonResponse({"success": False, "error": "Authentication required.", "code": "AUTHENTICATION_REQUIRED"}, status=401)

    image = EvidenceImage.objects.filter(id=image_id).select_related("batch").first()
    from core.services import account_scope
    if not image or not account_scope.image_visible(image, request.user):
        return JsonResponse({"success": False, "error": f"Image '{image_id}' not found."}, status=404)

    photo_file = request.FILES.get("photo")
    if not photo_file:
        return JsonResponse({"success": False, "error": "No photo file provided."}, status=400)

    purge_old = request.POST.get("purge_old", "true").lower().strip() in ("true", "1", "yes")

    new_image, _status = vault_service.ingest_uploaded_file(
        uploaded_file=photo_file,
        batch=image.batch,
        orientation_override=image.orientation,
    )
    if not new_image:
        return JsonResponse({"success": False, "error": "Failed to ingest replacement photo."}, status=500)

    # Run vision on the replacement image
    vault_service.process_single_image_vision(new_image)

    # Rebind any active pairs referencing this image
    active_pairs = VehicleInstallationPair.objects.filter(
        is_deleted=False
    ).filter(
        Q(front_image=image) | Q(rear_image=image)
    )

    affected_pair_ids = []
    for pair in active_pairs:
        if pair.front_image_id == image.id:
            pair.front_image = new_image
        if pair.rear_image_id == image.id:
            pair.rear_image = new_image
        pair.refresh_completeness()
        pair.save()
        affected_pair_ids.append(pair.id)

    if purge_old:
        vault_service.purge_evidence_file(image)

    vault_p = str(new_image.vault_file).replace("\\", "/").strip().lstrip("/")
    img_url = f"/{vault_p}" if vault_p.startswith("media/") else f"/media/{vault_p}"
    thumb_p = str(new_image.thumbnail_file or "").replace("\\", "/").strip().lstrip("/")
    thumb_url = (f"/{thumb_p}" if thumb_p.startswith("media/") else f"/media/{thumb_p}") if thumb_p else img_url

    return JsonResponse({
        "success": True,
        "message": f"Photo replaced in batch {image.batch.batch_id}.",
        "new_image": {
            "id": str(new_image.id),
            "url": img_url,
            "thumb_url": thumb_url,
            "orientation": new_image.orientation,
            "detected_plate": new_image.detected_plate,
            "ocr_confidence": round(new_image.ocr_confidence * 100, 1) if new_image.ocr_confidence is not None else None,
        },
        "affected_pair_ids": affected_pair_ids,
    })


def _format_media_url(rel_path: str | None) -> str | None:
    """Normalizes a vault/preview/thumbnail relative path to a /media/ URL."""
    cleaned = str(rel_path or "").replace("\\", "/").strip().lstrip("/")
    if not cleaned:
        return None
    return f"/{cleaned}" if cleaned.startswith("media/") else f"/media/{cleaned}"


@require_GET
def api_images_list(request: HttpRequest) -> JsonResponse:
    """
    Paginated server-wide EvidenceImage explorer for inspecting all uploaded photos
    across accounts, facilities, batches, and dates.
    """
    if not (request.user and getattr(request.user, "is_authenticated", False)):
        return JsonResponse(
            {"success": False, "error": "Authentication required.", "code": "AUTHENTICATION_REQUIRED"},
            status=401,
        )

    qs = EvidenceImage.objects.select_related("batch").order_by("-ingested_at")
    batches = IngestionBatch.objects.all()

    # Bond & ITMS account access: platform admins see every bond; everyone else only photos attached
    # to their active/allowed bond(s) or connected ITMS account (plus their own uploads).
    from core.services import account_scope, bond_service
    from governance.services import authz
    is_admin = authz.is_platform_admin(request.user)
    allowed_bonds = bond_service.get_user_allowed_bond_codes(request.user)
    envelope = getattr(request, "envelope", None)
    active_env_bond = (envelope.facility_code or "").strip().upper() if (envelope and envelope.is_valid) else ""

    if not is_admin:
        if allowed_bonds is not None:
            if active_env_bond and active_env_bond in allowed_bonds:
                target_bonds = [active_env_bond]
            else:
                target_bonds = list(allowed_bonds)
            qs = qs.filter(batch__facility_code__in=target_bonds)
            batches = batches.filter(facility_code__in=target_bonds)
        else:
            itms_acc = account_scope.capture_account_for(request.user, active_env_bond)
            own_q = Q(operator=request.user)
            if itms_acc:
                own_q |= Q(account_email__iexact=itms_acc)
            if active_env_bond:
                own_q |= Q(facility_code__iexact=active_env_bond)
            batches = batches.filter(own_q)
            qs = qs.filter(batch_id__in=batches.values("id"))

        # Even when GOVERNANCE_ENFORCE / middleware scope is inactive locally, honor connected ITMS account
        # for non-Supervisor/non-QI accounts when they have a connected ITMS session.
        if account_scope.current() is not None:
            qs = qs.filter(batch_id__in=batches.values("id"))
        else:
            user_scope = account_scope.scope_for_user(request.user)
            if user_scope is not None:
                accounts_set, uid, open_bonds = user_scope
                vis_q = Q(operator_id=uid) if uid else Q(pk__in=[])
                if accounts_set:
                    vis_q |= Q(account_email__in=list(accounts_set))
                if open_bonds:
                    vis_q |= Q(facility_code__in=list(open_bonds))
                batches = batches.filter(vis_q)
                qs = qs.filter(batch_id__in=batches.values("id"))
            else:
                itms_acc = account_scope.capture_account_for(request.user, active_env_bond)
                if itms_acc:
                    vis_q = Q(operator=request.user) | Q(account_email__iexact=itms_acc)
                    if allowed_bonds:
                        # Include batches at allowed bonds without a conflicting other ITMS account
                        vis_q |= Q(facility_code__in=list(allowed_bonds), account_email="")
                    batches = batches.filter(vis_q)
                    qs = qs.filter(batch_id__in=batches.values("id"))

    q = (request.GET.get("q") or "").strip()
    if q:
        qs = qs.filter(
            Q(detected_plate__icontains=q)
            | Q(order_guided_plate__icontains=q)
            | Q(original_source_path__icontains=q)
            | Q(batch__batch_id__icontains=q)
            | Q(batch__account_email__icontains=q)
            | Q(batch__source_label__icontains=q)
        )

    account_email = (request.GET.get("account_email") or "").strip()
    if account_email and account_email.upper() != "ALL":
        qs = qs.filter(batch__account_email__iexact=account_email)

    facility = (request.GET.get("facility") or "").strip()
    if facility and facility.upper() != "ALL":
        qs = qs.filter(batch__facility_code__iexact=facility)

    status_filter = (request.GET.get("status") or "").strip().upper()
    if status_filter and status_filter != "ALL":
        qs = qs.filter(status=status_filter)

    orientation_filter = (request.GET.get("orientation") or "").strip().upper()
    if orientation_filter and orientation_filter != "ALL":
        qs = qs.filter(orientation=orientation_filter)

    batch_id = (request.GET.get("batch_id") or "").strip()
    if batch_id and batch_id.upper() != "ALL":
        qs = qs.filter(batch__batch_id=batch_id)

    date_param = (request.GET.get("date") or "").strip()
    if date_param and date_param.upper() != "ALL":
        from datetime import date as dt_date
        try:
            target_date = dt_date.fromisoformat(date_param)
            qs = qs.filter(ingested_at__date=target_date)
        except ValueError:
            return JsonResponse({"success": False, "error": f"Invalid date '{date_param}'. Use YYYY-MM-DD."}, status=400)

    include_pruned = (request.GET.get("include_pruned") or "1").strip().lower()
    if include_pruned in ("0", "false", "no"):
        qs = qs.filter(is_file_pruned=False)

    try:
        page = max(1, int(request.GET.get("page") or 1))
    except ValueError:
        page = 1
    try:
        page_size = min(200, max(1, int(request.GET.get("page_size") or 40)))
    except ValueError:
        page_size = 40

    total = qs.count()
    total_pages = max(1, (total + page_size - 1) // page_size)
    if page > total_pages:
        page = total_pages
    offset = (page - 1) * page_size

    rows = list(qs[offset : offset + page_size])
    images = []
    for img in rows:
        b = img.batch
        ing_local = timezone.localtime(img.ingested_at) if img.ingested_at else None
        sub_local = timezone.localtime(img.submitted_at) if img.submitted_at else None
        images.append({
            "id": str(img.id),
            "file_name": Path(img.original_source_path or img.vault_file or str(img.id)).name,
            "url": _format_media_url(img.vault_file),
            "thumb_url": _format_media_url(img.thumbnail_file),
            "preview_url": _format_media_url(img.preview_file),
            "detected_plate": img.detected_plate or "",
            "order_guided_plate": img.order_guided_plate or "",
            "orientation": img.orientation,
            "status": img.status,
            "is_file_pruned": img.is_file_pruned,
            "ocr_confidence": round(img.ocr_confidence * 100, 1) if img.ocr_confidence is not None else None,
            "ingested_at": ing_local.strftime("%Y-%m-%d %H:%M:%S") if ing_local else None,
            "submitted_at": sub_local.strftime("%Y-%m-%d %H:%M:%S") if sub_local else None,
            "batch_id": b.batch_id if b else None,
            "account_email": b.account_email if b else "",
            "facility_code": b.facility_code if b else "",
            "source_label": b.source_label if b else "",
        })

    accounts = list(
        batches.exclude(account_email="")
        .values_list("account_email", flat=True)
        .distinct()
        .order_by("account_email")
    )
    facilities = list(
        batches.exclude(facility_code="")
        .values_list("facility_code", flat=True)
        .distinct()
        .order_by("facility_code")
    )

    return JsonResponse({
        "success": True,
        "message": f"Loaded {len(images)} of {total} server photos.",
        "data": {
            "total": total,
            "page": page,
            "page_size": page_size,
            "total_pages": total_pages,
            "accounts": accounts,
            "facilities": facilities,
            "images": images,
        },
    })
