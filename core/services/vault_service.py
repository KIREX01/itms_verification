"""
Evidence Vault ingestion and storage service.

Handles:
- Ingestion batch creation with human-readable identifiers
- Structured directory layout: media/vault/YYYY-MM-DD/batch_HHMMSS_<id>/<uuid>.<ext>
- SHA-256 content hashing and cryptographic deduplication
- Tracking batch-level metrics (total, ingested, duplicate, failed)
"""
import hashlib
import logging
import os
import re
import shutil
import uuid
from datetime import date, datetime
from pathlib import Path
from typing import Any, BinaryIO, Dict, Optional, Tuple, Union

from django.conf import settings
from django.db import IntegrityError
from django.db.models import Q
from django.utils import timezone

from core.models import EvidenceImage, IngestionBatch
from core.services import platform_service
from core.vision.plate_enhancer import enhance_whole_image

logger = logging.getLogger(__name__)

VALID_EXTENSIONS = {".jpg", ".jpeg", ".png", ".bmp", ".tiff", ".tif", ".webp"}
HASH_CHUNK_SIZE = 1024 * 1024


def _sanitize_log_str(val: str, max_len: int = 100) -> str:
    """Sanitizes strings before logging to prevent CRLF log injection (CWE-117)."""
    return re.sub(r"[\x00-\x1f]", "", str(val or "")).strip()[:max_len]


def _resolve_batch_email(account_email: str, user: Optional[Any]) -> str:
    """Resolves active account email for batch attribution (per-user ITMS session first)."""
    if account_email:
        return account_email
    if user and getattr(user, "is_authenticated", False):
        try:
            # Their own connected ITMS account, or (Helper) the assigned Team Leader's.
            from core.services import account_scope, bond_scope
            acc = account_scope.capture_account_for(user, bond_scope.current_bond() or "")
            if acc:
                return acc
        except Exception:
            pass
        if getattr(user, "email", None) and str(user.email).strip():
            return str(user.email).strip()
    try:
        from core.services.itms_web_client import fallback_itms_account
        return fallback_itms_account() or ""
    except Exception:
        return ""


def _resolve_batch_label(source_label: str, user: Optional[Any], fallback_id: str) -> str:
    """Formats human-readable batch label including operator attribution."""
    label = (source_label or "").strip()
    if user and getattr(user, "is_authenticated", False):
        uname = getattr(user, "username", "Operator")
        if not label:
            return f"Uploaded by {uname}"
        if f"({uname})" not in label and uname not in label:
            return f"{label} ({uname})"
        return label
    return label or fallback_id



def _bump_batch(batch: "IngestionBatch", field: str, save: bool) -> None:
    """Counts one more file (and one more `field`) on a batch. Saved counts are incremented in the
    database itself, so photos arriving at the same moment never overwrite each other's count."""
    if not save:
        batch.total_files += 1
        setattr(batch, field, getattr(batch, field) + 1)
        return
    from django.db.models import F
    IngestionBatch.all_accounts.filter(pk=batch.pk).update(total_files=F("total_files") + 1,
                                                           **{field: F(field) + 1})
    batch.refresh_from_db(fields=["total_files", field])

def create_ingestion_batch(
    source_type: str = IngestionBatch.SourceType.CLI,
    source_label: str = "",
    account_email: str = "",
    user: Optional[Any] = None,
    facility_code: Optional[str] = None,
) -> IngestionBatch:
    """Creates a new IngestionBatch with a human-readable identifier and operator attribution."""
    # Local (Kampala) time so the ID's date matches the shift date shown in the UI.
    now = timezone.localtime(timezone.now())
    batch_prefix = now.strftime("BATCH-%Y%m%d-%H%M%S")
    short_uuid = uuid.uuid4().hex[:6]
    batch_id = f"{batch_prefix}-{short_uuid}"

    email = _resolve_batch_email(account_email, user)
    label = _resolve_batch_label(source_label, user, batch_id)

    facility = str(facility_code).strip().upper() if facility_code else ""
    if not facility and user and getattr(user, "is_authenticated", False):
        # The uploader's own bond first: the Review list shows only that bond, so uploads must land there.
        try:
            from core.services import bond_service
            facility = (bond_service.get_user_scoped_bond_code(user) or "").strip().upper()
        except Exception:
            facility = ""
    if not facility and user and getattr(user, "is_authenticated", False):
        try:
            from core.models import OperatorProfile, OperatorITMSSession
            prof = OperatorProfile.objects.filter(user=user).first()
            if prof and prof.active_facility:
                facility = prof.active_facility.strip().upper()
            else:
                sess = OperatorITMSSession.objects.filter(user=user).first()
                if sess and sess.active_bond_code:
                    facility = sess.active_bond_code.strip().upper()
        except Exception:
            pass
    if not facility:
        from core.services import config_service
        facility = config_service.get_active_bond().get("code", "AGM")

    return IngestionBatch.objects.create(
        batch_id=batch_id,
        source_type=source_type,
        source_label=label,
        account_email=email,
        operator=user if (user and getattr(user, "is_authenticated", False)) else None,
        facility_code=facility,
        created_at=now,
    )


def get_vault_root() -> Path:
    """
    Returns the absolute directory path to the active Evidence Vault.
    Reads storage.vault_path from secure/config.json with fallback to settings.VAULT_ROOT.
    Ensures directory exists and keeps settings.VAULT_ROOT synchronized.
    """
    from core.services import config_service
    configured_path = config_service.get_setting("storage.vault_path", None)
    media_dir = Path(getattr(settings, "MEDIA_ROOT", Path(__file__).resolve().parent.parent.parent / "media"))
    vault_subdir = getattr(settings, "VAULT_SUBDIR", "vault")

    if configured_path and isinstance(configured_path, (str, Path)) and configured_path not in ("media/vault", "media\\vault"):
        raw_str = str(configured_path).strip()
        # Cross-platform sanity: ignore POSIX root paths when running on Windows, and Windows drive paths on Linux
        if platform_service.IS_WINDOWS and raw_str.startswith(("/opt", "/var", "/usr", "/home")):
            p = media_dir / vault_subdir
        elif platform_service.IS_POSIX and (":" in raw_str or "\\" in raw_str):
            p = media_dir / vault_subdir
        else:
            p = Path(configured_path)
            if not p.is_absolute():
                base = getattr(settings, "BASE_DIR", None) or Path(__file__).resolve().parent.parent.parent
                p = (Path(base) / p).resolve()
    else:
        p = Path(getattr(settings, "VAULT_ROOT", media_dir / vault_subdir))

    p.mkdir(parents=True, exist_ok=True)
    platform_service.safe_chmod(p, 0o755)
    try:
        settings.VAULT_ROOT = p
    except Exception:
        pass
    return p


def set_vault_root(new_path: Union[str, Path]) -> Path:
    """
    Updates and persists the Evidence Vault storage location in secure/config.json.
    """
    from core.services import config_service
    p = Path(new_path).resolve()
    p.mkdir(parents=True, exist_ok=True)
    config_service.set_setting("storage.vault_path", str(p))
    try:
        settings.VAULT_ROOT = p
    except Exception:
        pass
    return p


def resolve_vault_path(rel_or_abs: Union[str, Path]) -> Path:
    """
    Safely resolves an EvidenceImage vault_file path to an absolute path on disk,
    checking active vault_root, MEDIA_ROOT, and absolute paths with strict path traversal guards (CWE-22).
    """
    vault_root = get_vault_root().resolve()
    if not rel_or_abs:
        return vault_root

    raw_str = str(rel_or_abs).strip()
    if not raw_str or "\x00" in raw_str:
        return vault_root

    media_root = Path(getattr(settings, "MEDIA_ROOT", vault_root.parent)).resolve()

    p = Path(raw_str)
    if p.is_absolute():
        try:
            resolved_p = p.resolve()
            if resolved_p.exists() and (resolved_p.is_relative_to(vault_root) or resolved_p.is_relative_to(media_root)):
                return resolved_p
        except (ValueError, OSError):
            pass

    clean_str = raw_str.replace("\\", "/").strip("/")
    # Disallow path traversal sequences
    if ".." in clean_str.split("/"):
        return vault_root

    # Candidate resolution within allowed roots
    candidates = []
    # Check 1: strip 'media/vault/' or 'vault/' prefix if path has it
    if clean_str.startswith("media/vault/"):
        sub = clean_str[12:].lstrip("/")
        candidates.append((vault_root / sub, vault_root))
    elif clean_str.startswith("vault/"):
        sub = clean_str[6:].lstrip("/")
        candidates.append((vault_root / sub, vault_root))
    # Check 2: direct in active vault root
    candidates.append((vault_root / clean_str, vault_root))
    # Check 3: fallback to Django settings.MEDIA_ROOT
    if clean_str.startswith("media/"):
        sub = clean_str[6:].lstrip("/")
        candidates.append((media_root / sub, media_root))
    candidates.append((media_root / clean_str, media_root))

    for candidate, base_dir in candidates:
        try:
            resolved_cand = candidate.resolve()
            if resolved_cand.is_relative_to(base_dir) and resolved_cand.exists():
                return resolved_cand
        except (ValueError, OSError):
            continue

    # Default fallback within vault_root
    try:
        clean_rel = clean_str
        if clean_str.startswith("media/vault/"):
            clean_rel = clean_str[12:].lstrip("/")
        elif clean_str.startswith("vault/"):
            clean_rel = clean_str[6:].lstrip("/")
        fallback = (vault_root / clean_rel).resolve()
        if fallback.is_relative_to(vault_root):
            return fallback
    except (ValueError, OSError):
        pass

    return vault_root


def get_batch_vault_dir(batch: Optional[IngestionBatch] = None) -> Path:
    """
    Returns the absolute directory path for storing files in the vault.
    Layout: media/vault/YYYY-MM-DD/batch_HHMMSS_<id>/
    """
    vault_root = get_vault_root()
    today_str = date.today().isoformat()

    if batch:
        # Extract time and short id from batch_id (e.g. BATCH-20260907-142030-ab12 -> batch_142030_ab12)
        parts = batch.batch_id.split("-")
        if len(parts) >= 4:
            subfolder_name = f"batch_{parts[2]}_{parts[3]}"
        else:
            subfolder_name = f"batch_{batch.id.hex[:8]}"
        target_dir = vault_root / today_str / subfolder_name
    else:
        target_dir = vault_root / today_str

    target_dir.mkdir(parents=True, exist_ok=True)
    platform_service.safe_chmod(target_dir, 0o755)
    return target_dir


def hash_file_path(path: Union[str, Path]) -> str:
    """Computes SHA-256 hash of a local file path."""
    path = Path(path)
    digest = hashlib.sha256()
    with path.open("rb") as f:
        for chunk in iter(lambda: f.read(HASH_CHUNK_SIZE), b""):
            digest.update(chunk)
    return digest.hexdigest()


def hash_stream(stream: BinaryIO) -> str:
    """Computes SHA-256 hash of an open binary stream, resetting seek pointer."""
    digest = hashlib.sha256()
    stream.seek(0)
    for chunk in iter(lambda: stream.read(HASH_CHUNK_SIZE), b""):
        digest.update(chunk)
    stream.seek(0)
    return digest.hexdigest()


def detect_folder_orientation(path: Union[str, Path]) -> str:
    """
    Infers vehicle orientation from directory names or path components.
    Recognizes 'front', 'forward', 'fronts' vs 'rear', 'back', 'rears', 'backs'.
    """
    raw_str = str(path).replace("\\", "/").strip().lower()
    # Check parent directory segments (ignoring the filename itself)
    parts = [seg for seg in raw_str.split("/")[:-1] if seg]
    for part in reversed(parts):
        tokens = [t.strip() for t in part.replace("_", " ").replace("-", " ").split()]
        if any(f in tokens or f == part for f in ("front", "forward", "fronts")):
            return EvidenceImage.Orientation.FRONT
        if any(r in tokens or r == part for r in ("rear", "back", "rears", "backs")):
            return EvidenceImage.Orientation.REAR
        if any(f in part for f in ("front", "forward")):
            return EvidenceImage.Orientation.FRONT
        if any(r in part for r in ("rear", "back")):
            return EvidenceImage.Orientation.REAR

    # Check filename stem fallback
    stem = Path(path).stem.lower()
    stem_tokens = [t.strip() for t in stem.replace("_", " ").replace("-", " ").split()]
    if any(f in stem_tokens for f in ("front", "forward", "fronts")):
        return EvidenceImage.Orientation.FRONT
    if any(r in stem_tokens for r in ("rear", "back", "rears", "backs")):
        return EvidenceImage.Orientation.REAR

    return ""


def extract_exif_timestamp(path: Union[str, Path]) -> Optional[datetime]:
    """Extracts capture timestamp from EXIF DateTimeOriginal with fallback to mtime."""
    from PIL import Image
    from datetime import datetime as _dt
    p = Path(path)
    if not p.exists():
        return None
    try:
        with Image.open(p) as img:
            exif = img.getexif()
            dt_str = exif.get(0x9003) or exif.get(0x0132)
            if not dt_str:
                exif_ifd = exif.get_ifd(0x8769)
                dt_str = exif_ifd.get(0x9003) or exif_ifd.get(0x9004) or exif_ifd.get(0x0132)
            if dt_str:
                dt = _dt.strptime(str(dt_str), "%Y:%m:%d %H:%M:%S")
                return timezone.make_aware(dt) if timezone.is_naive(dt) else dt
    except Exception:
        pass
    # 2. Check if filename encodes capture timestamp (Samsung, Pixel, Xiaomi, Tecno, WhatsApp)
    try:
        from core.services.camera_naming import parse_camera_filename
        sig = parse_camera_filename(p.name)
        if sig.embedded_datetime:
            return sig.embedded_datetime
    except Exception:
        pass
    # 3. Fallback to file system mtime
    try:
        mtime = p.stat().st_mtime
        dt = _dt.fromtimestamp(mtime)
        return timezone.make_aware(dt) if timezone.is_naive(dt) else dt
    except Exception:
        return None


def generate_thumbnails(vault_abs_path: Union[str, Path]) -> Tuple[str, str]:
    """Generates small (320x240) and medium (960x720) high-fidelity WebP thumbnails for an image in the vault.
    Returns: (thumb_relative_path, preview_relative_path)
    """
    from PIL import Image
    src_path = Path(vault_abs_path)
    if not src_path.is_file():
        return "", ""

    target_dir = src_path.parent
    stem = src_path.stem
    thumb_path = target_dir / f"{stem}_sm.webp"
    preview_path = target_dir / f"{stem}_md.webp"

    try:
        with Image.open(src_path) as img:
            rgb_img = img.convert("RGB") if img.mode in ("RGBA", "LA", "P") else img
            try:
                # 1. Medium Preview (960x720 max bounds, high fidelity)
                if not preview_path.exists():
                    preview = rgb_img.copy()
                    try:
                        preview.thumbnail((960, 720), Image.Resampling.LANCZOS)
                        preview.save(preview_path, format="WEBP", quality=85, method=4)
                    finally:
                        preview.close()

                # 2. Small Thumbnail (320x240 max bounds, crisp retina display)
                if not thumb_path.exists():
                    thumb = rgb_img.copy()
                    try:
                        thumb.thumbnail((320, 240), Image.Resampling.LANCZOS)
                        thumb.save(thumb_path, format="WEBP", quality=82, method=3)
                    finally:
                        thumb.close()
            finally:
                if rgb_img is not img:
                    rgb_img.close()

        try:
            thumb_rel = str(thumb_path.relative_to(settings.MEDIA_ROOT)).replace("\\", "/")
        except ValueError:
            thumb_rel = str(thumb_path.resolve()).replace("\\", "/")

        try:
            preview_rel = str(preview_path.relative_to(settings.MEDIA_ROOT)).replace("\\", "/")
        except ValueError:
            preview_rel = str(preview_path.resolve()).replace("\\", "/")

        return thumb_rel, preview_rel
    except Exception as exc:
        logger.warning("Failed to generate thumbnails for %s: %s", src_path, exc)
        return "", ""


def ensure_image_thumbnails(image: EvidenceImage) -> Tuple[str, str]:
    """Ensures thumbnail_file and preview_file exist for the given EvidenceImage. Generates if missing."""
    if image.thumbnail_file and image.preview_file:
        return image.thumbnail_file, image.preview_file
    abs_path = resolve_vault_path(image.vault_file)
    if not abs_path.is_file():
        return "", ""
    thumb_rel, preview_rel = generate_thumbnails(abs_path)
    update_fields = []
    if thumb_rel and not image.thumbnail_file:
        image.thumbnail_file = thumb_rel
        update_fields.append("thumbnail_file")
    if preview_rel and not image.preview_file:
        image.preview_file = preview_rel
        update_fields.append("preview_file")
    if update_fields:
        image.save(update_fields=update_fields)
    return image.thumbnail_file, image.preview_file


def ingest_from_disk(
    path: Union[str, Path],
    batch: Optional[IngestionBatch] = None,
    orientation_override: Optional[str] = None,
    update_batch: bool = True,
) -> Tuple[Optional[EvidenceImage], str]:
    """
    Ingests a photo from local disk into the vault.
    Supports explicit orientation_override ('FRONT' or 'REAR').
    Returns: (EvidenceImage or None, status_code: "INGESTED" | "DUPLICATE_SKIPPED" | "INVALID_EXT" | "READ_ERROR")
    """
    path = Path(path)
    suffix = path.suffix.lower()
    if suffix not in VALID_EXTENSIONS:
        if batch:
            _bump_batch(batch, "failed_count", update_batch)
        return None, "INVALID_EXT"

    try:
        file_hash = hash_file_path(path)
    except OSError:
        if batch:
            _bump_batch(batch, "failed_count", update_batch)
        return None, "READ_ERROR"

    # Deduplication check
    existing = EvidenceImage.objects.filter(file_hash=file_hash).first()
    if existing:
        if batch:
            _bump_batch(batch, "duplicate_count", update_batch)
        if orientation_override and existing.orientation == EvidenceImage.Orientation.UNKNOWN:
            clean_orient = orientation_override.upper()
            if clean_orient in (EvidenceImage.Orientation.FRONT, EvidenceImage.Orientation.REAR):
                existing.folder_orientation = clean_orient
                existing.orientation = clean_orient
                existing.orientation_confidence = 1.0
                existing.save(update_fields=["folder_orientation", "orientation", "orientation_confidence"])
        return existing, "DUPLICATE_SKIPPED"

    target_dir = get_batch_vault_dir(batch)
    vault_filename = f"{uuid.uuid4()}{suffix}"
    vault_abs_path = target_dir / vault_filename
    shutil.copy2(path, vault_abs_path)

    platform_service.safe_chmod(target_dir, 0o755)
    platform_service.safe_chmod(vault_abs_path, 0o644)

    # Enhance the vault copy in-place: autocontrast, dynamic contrast,
    # saturation boost, sharpness, brightness normalization.
    enhance_whole_image(str(vault_abs_path))

    # Compute final SHA-256 cryptographic hash and file size of the immutable vault file
    final_file_hash = hash_file_path(vault_abs_path)
    final_size_bytes = vault_abs_path.stat().st_size

    # Deduplication guard: Check if the enhanced image matches an existing vault record
    existing_final = EvidenceImage.objects.filter(file_hash=final_file_hash).first()
    if existing_final:
        vault_abs_path.unlink(missing_ok=True)
        if batch:
            _bump_batch(batch, "duplicate_count", update_batch)
        if orientation_override and existing_final.orientation == EvidenceImage.Orientation.UNKNOWN:
            clean_orient = orientation_override.upper()
            if clean_orient in (EvidenceImage.Orientation.FRONT, EvidenceImage.Orientation.REAR):
                existing_final.folder_orientation = clean_orient
                existing_final.orientation = clean_orient
                existing_final.orientation_confidence = 1.0
                existing_final.save(update_fields=["folder_orientation", "orientation", "orientation_confidence"])
        return existing_final, "DUPLICATE_SKIPPED"

    try:
        vault_relative = str(vault_abs_path.relative_to(settings.MEDIA_ROOT)).replace("\\", "/")
    except ValueError:
        vault_relative = str(vault_abs_path.resolve()).replace("\\", "/")

    clean_override = orientation_override.upper() if orientation_override else None
    if clean_override in (EvidenceImage.Orientation.FRONT, EvidenceImage.Orientation.REAR):
        folder_orient = clean_override
        initial_orient = clean_override
        initial_orient_conf = 1.0
    else:
        folder_orient = detect_folder_orientation(path)
        initial_orient = folder_orient if folder_orient else EvidenceImage.Orientation.UNKNOWN
        initial_orient_conf = 1.0 if folder_orient else None

    captured_at = extract_exif_timestamp(path)
    thumb_rel, preview_rel = generate_thumbnails(vault_abs_path)

    try:
        image = EvidenceImage.objects.create(
            batch=batch,
            file_hash=final_file_hash,
            original_source_path=str(path),
            vault_file=vault_relative,
            thumbnail_file=thumb_rel,
            preview_file=preview_rel,
            file_size_bytes=final_size_bytes,
            status=EvidenceImage.Status.NEW,
            folder_orientation=folder_orient,
            orientation=initial_orient,
            orientation_confidence=initial_orient_conf,
            captured_at=captured_at,
        )
    except IntegrityError:
        vault_abs_path.unlink(missing_ok=True)
        if thumb_rel:
            try:
                resolve_vault_path(thumb_rel).unlink(missing_ok=True)
            except Exception:
                pass
        if preview_rel:
            try:
                resolve_vault_path(preview_rel).unlink(missing_ok=True)
            except Exception:
                pass
        existing_dup = EvidenceImage.objects.filter(file_hash=final_file_hash).first()
        if batch:
            _bump_batch(batch, "duplicate_count", update_batch)
        return existing_dup, "DUPLICATE_SKIPPED"

    if batch:
        _bump_batch(batch, "ingested_count", update_batch)

    return image, "INGESTED"


def ingest_uploaded_file(
    uploaded_file,
    batch: Optional[IngestionBatch] = None,
    orientation_override: Optional[str] = None,
    update_batch: bool = True,
) -> Tuple[Optional[EvidenceImage], str]:
    """
    Ingests an in-memory or temporary UploadedFile (from Django request.FILES).
    Supports explicit orientation_override ('FRONT' or 'REAR').
    Returns: (EvidenceImage or None, status_code: "INGESTED" | "DUPLICATE_SKIPPED" | "INVALID_EXT" | "READ_ERROR")
    """
    name = getattr(uploaded_file, "name", "upload.jpg")
    suffix = Path(name).suffix.lower()
    if suffix not in VALID_EXTENSIONS:
        if batch:
            _bump_batch(batch, "failed_count", update_batch)
        return None, "INVALID_EXT"

    try:
        file_hash = hash_stream(uploaded_file)
    except Exception:
        if batch:
            _bump_batch(batch, "failed_count", update_batch)
        return None, "READ_ERROR"

    existing = EvidenceImage.objects.filter(file_hash=file_hash).first()
    if existing:
        if batch:
            _bump_batch(batch, "duplicate_count", update_batch)
        if orientation_override and existing.orientation == EvidenceImage.Orientation.UNKNOWN:
            clean_orient = orientation_override.upper()
            if clean_orient in (EvidenceImage.Orientation.FRONT, EvidenceImage.Orientation.REAR):
                existing.folder_orientation = clean_orient
                existing.orientation = clean_orient
                existing.orientation_confidence = 1.0
                existing.save(update_fields=["folder_orientation", "orientation", "orientation_confidence"])
        return existing, "DUPLICATE_SKIPPED"

    target_dir = get_batch_vault_dir(batch)
    vault_filename = f"{uuid.uuid4()}{suffix}"
    vault_abs_path = target_dir / vault_filename

    uploaded_file.seek(0)
    with vault_abs_path.open("wb") as dest:
        for chunk in uploaded_file.chunks():
            dest.write(chunk)

    platform_service.safe_chmod(target_dir, 0o755)
    platform_service.safe_chmod(vault_abs_path, 0o644)

    # Enhance the vault copy in-place: autocontrast, dynamic contrast,
    # saturation boost, sharpness, brightness normalization.
    enhance_whole_image(str(vault_abs_path))

    final_file_hash = hash_file_path(vault_abs_path)
    final_size_bytes = vault_abs_path.stat().st_size

    # Deduplication guard: Check if the enhanced image matches an existing vault record
    existing_final = EvidenceImage.objects.filter(file_hash=final_file_hash).first()
    if existing_final:
        vault_abs_path.unlink(missing_ok=True)
        if batch:
            _bump_batch(batch, "duplicate_count", update_batch)
        if orientation_override and existing_final.orientation == EvidenceImage.Orientation.UNKNOWN:
            clean_orient = orientation_override.upper()
            if clean_orient in (EvidenceImage.Orientation.FRONT, EvidenceImage.Orientation.REAR):
                existing_final.folder_orientation = clean_orient
                existing_final.orientation = clean_orient
                existing_final.orientation_confidence = 1.0
                existing_final.save(update_fields=["folder_orientation", "orientation", "orientation_confidence"])
        return existing_final, "DUPLICATE_SKIPPED"

    try:
        vault_relative = str(vault_abs_path.relative_to(settings.MEDIA_ROOT)).replace("\\", "/")
    except ValueError:
        vault_relative = str(vault_abs_path.resolve()).replace("\\", "/")

    clean_override = orientation_override.upper() if orientation_override else None
    if clean_override in (EvidenceImage.Orientation.FRONT, EvidenceImage.Orientation.REAR):
        folder_orient = clean_override
        initial_orient = clean_override
        initial_orient_conf = 1.0
    else:
        folder_orient = detect_folder_orientation(name)
        initial_orient = folder_orient if folder_orient else EvidenceImage.Orientation.UNKNOWN
        initial_orient_conf = 1.0 if folder_orient else None

    # Extract EXIF timestamp from the vaulted file
    captured_at = extract_exif_timestamp(vault_abs_path)
    thumb_rel, preview_rel = generate_thumbnails(vault_abs_path)

    try:
        image = EvidenceImage.objects.create(
            batch=batch,
            file_hash=final_file_hash,
            original_source_path=name,
            vault_file=vault_relative,
            thumbnail_file=thumb_rel,
            preview_file=preview_rel,
            file_size_bytes=final_size_bytes,
            status=EvidenceImage.Status.NEW,
            folder_orientation=folder_orient,
            orientation=initial_orient,
            orientation_confidence=initial_orient_conf,
            captured_at=captured_at,
        )
    except IntegrityError:
        vault_abs_path.unlink(missing_ok=True)
        if thumb_rel:
            try:
                resolve_vault_path(thumb_rel).unlink(missing_ok=True)
            except Exception:
                pass
        if preview_rel:
            try:
                resolve_vault_path(preview_rel).unlink(missing_ok=True)
            except Exception:
                pass
        existing_dup = EvidenceImage.objects.filter(file_hash=final_file_hash).first()
        if batch:
            _bump_batch(batch, "duplicate_count", update_batch)
        return existing_dup, "DUPLICATE_SKIPPED"

    if batch:
        _bump_batch(batch, "ingested_count", update_batch)

    return image, "INGESTED"


def get_or_create_mobile_batch(
    source_label: str = "",
    bike_client_id: str = "",
    force_new: bool = False,
    max_photos: Optional[int] = None,
    user: Optional[Any] = None,
) -> IngestionBatch:
    """
    Finds or creates today's active MOBILE batch with a 200-photo limit (100 pairs: 100 Front + 100 Rear).
    Scoped by operator user when authenticated so multi-account uploads never mix.
    """
    import re
    from core.models import VehicleInstallationPair

    today = timezone.localdate()
    from core.services import config_service
    limit = max_photos or max(20, min(2000, int(config_service.get_setting("mobile.max_batch_photos", getattr(settings, "MAX_MOBILE_BATCH_PHOTOS", 200)) or 200)))
    is_auth_user = bool(user and getattr(user, "is_authenticated", False))

    # 1. Pair Affinity Guard: If this bike already has an image uploaded today, keep both in the SAME batch!
    clean_bike_id = str(bike_client_id).strip()
    if clean_bike_id and not force_new:
        pair_qs = VehicleInstallationPair.objects.filter(
            operator_note__contains=f"bike_id:{clean_bike_id}",
            created_at__date=today,
        )
        if is_auth_user:
            pair_qs = pair_qs.filter(
                Q(front_image__batch__operator=user) | Q(rear_image__batch__operator=user)
            )
        existing_pair = pair_qs.first()
        if existing_pair:
            linked_img = existing_pair.front_image or existing_pair.rear_image
            if linked_img and linked_img.batch and linked_img.batch.source_type == IngestionBatch.SourceType.MOBILE:
                logger.info(
                    "Pair affinity: Binding bike '%s' to existing batch %s (%d photos)",
                    _sanitize_log_str(clean_bike_id), linked_img.batch.batch_id, linked_img.batch.ingested_count
                )
                return linked_img.batch

    # Query all mobile batches created today, scoped to this operator when authenticated
    qs = IngestionBatch.objects.filter(
        created_at__date=today,
        source_type=IngestionBatch.SourceType.MOBILE,
    )
    if is_auth_user:
        qs = qs.filter(operator=user)
    qs = qs.order_by("created_at")

    # If force_new is not requested, look for the latest batch that still has capacity (< limit)
    if not force_new:
        latest = qs.last()
        if latest and latest.ingested_count < limit:
            return latest

    # If all existing batches today have reached capacity (>= limit), or force_new is True, or none exist:
    num_existing = qs.count()
    batch_index = num_existing + 1

    if source_label:
        clean_label = source_label.strip()
        clean_label = re.sub(r"\s*#\d+$", "", clean_label)
        clean_label = re.sub(r"\s*\(Batch\s*#?\d+\)$", "", clean_label, flags=re.IGNORECASE)
        label = f"{clean_label} #{batch_index}"
    else:
        label = f"Mobile Camera Session {today.strftime('%Y-%m-%d')} #{batch_index}"

    new_batch = create_ingestion_batch(
        source_type=IngestionBatch.SourceType.MOBILE,
        source_label=label,
        user=user if is_auth_user else None,
    )
    logger.info("Created sequential mobile batch: %s (%s) [Limit: %d photos / %d pairs]", new_batch.batch_id, label, limit, limit // 2)
    return new_batch


def get_or_create_uturn_batch(
    uturn_session_id: str = "",
    batch_index: Optional[int] = None,
    source_label: str = "",
    force_new: bool = False,
    user: Optional[Any] = None,
) -> IngestionBatch:
    """
    Finds or creates a distinct IngestionBatch for an Off-Conveyor (U-Turn walk) session.
    Scoped by operator user when authenticated so multi-account walk batches stay isolated.
    """
    from core.services import date_service
    active_shift_d = date_service.get_active_shift_date()
    shift_suffix = date_service.format_date_suffix(active_shift_d)
    clean_session_id = str(uturn_session_id).strip()
    is_auth_user = bool(user and getattr(user, "is_authenticated", False))

    if clean_session_id and not force_new:
        existing_qs = IngestionBatch.objects.filter(
            source_type=IngestionBatch.SourceType.MOBILE,
            source_label__contains=clean_session_id,
        )
        if is_auth_user:
            existing_qs = existing_qs.filter(operator=user)
        existing = existing_qs.first()
        if existing:
            return existing

    if not clean_session_id and not force_new:
        return get_or_create_mobile_batch(source_label=source_label, user=user)

    # Count existing walk batches today to determine daily sequential walk batch index (1, 2, 3...)
    from django.db.models import Q
    qs = IngestionBatch.objects.filter(
        created_at__date=active_shift_d,
        source_type=IngestionBatch.SourceType.MOBILE,
    ).filter(Q(source_label__icontains="Walk Batch") | Q(source_label__icontains="U-Turn"))
    if is_auth_user:
        qs = qs.filter(operator=user)

    b_idx = batch_index or (qs.count() + 1)
    base_label = f"Walk Batch #{b_idx} ({shift_suffix})"
    if source_label and shift_suffix not in source_label:
        base_label = f"{source_label} ({shift_suffix})"
    elif source_label:
        base_label = source_label

    if clean_session_id and clean_session_id not in base_label:
        label = f"{base_label} [{clean_session_id}]"
    else:
        label = base_label

    new_batch = create_ingestion_batch(
        source_type=IngestionBatch.SourceType.MOBILE,
        source_label=label,
        user=user if is_auth_user else None,
    )
    logger.info("Created distinct Off-Conveyor walk batch: %s (%s)", new_batch.batch_id, _sanitize_log_str(label))
    return new_batch


def link_or_create_conveyor_pair(
    bike_client_id: str,
    image: EvidenceImage,
    orientation: str,
    sequence_num: int = 1,
) -> Tuple["VehicleInstallationPair", bool]:
    """
    Directly associates Front and Rear photos belonging to the same motorcycle on the conveyor.
    Guarantees pairwise symmetry (1 Front + 1 Rear) and preserves the source of truth.
    Returns: (pair, is_now_complete)
    """
    from core.matcher.association import _resolve_images_ownership
    from core.models import VehicleInstallationPair

    clean_id = str(bike_client_id).strip()
    placeholder_plate = f"BIKE-{clean_id[-8:].upper()}" if len(clean_id) >= 4 else f"CONVEYOR-#{sequence_num:03d}"
    pair_facility, pair_operator, curr_acc = _resolve_images_ownership([image])

    # Search for an existing pair created under this bike_client_id or image reference
    pair = None
    if image.orientation == EvidenceImage.Orientation.FRONT:
        pair = VehicleInstallationPair.objects.filter(front_image=image).first()
    elif image.orientation == EvidenceImage.Orientation.REAR:
        pair = VehicleInstallationPair.objects.filter(rear_image=image).first()

    if not pair:
        # Search for pair with this operator note or placeholder (scoped to same facility)
        cand_qs = VehicleInstallationPair.objects.filter(
            operator_note__contains=f"bike_id:{clean_id}"
        )
        if pair_facility:
            cand_qs = cand_qs.filter(facility_code=pair_facility)
        pair = cand_qs.first()

    if not pair:
        # If no pair exists yet for this bike, create one
        pair = VehicleInstallationPair.objects.create(
            registration_number_detected=image.detected_plate or placeholder_plate,
            verification_status=VehicleInstallationPair.VerificationStatus.INCOMPLETE,
            matched_via=VehicleInstallationPair.MatchedVia.MOBILE_CONVEYOR,
            facility_code=pair_facility,
            operator=pair_operator,
            account_email=curr_acc,
            operator_note=f"Mobile On-Conveyor (Bike #{sequence_num} | bike_id:{clean_id})",
        )
    else:
        if pair_facility and pair.facility_code != pair_facility:
            pair.facility_code = pair_facility
        if pair_operator and not pair.operator_id:
            pair.operator = pair_operator
        if curr_acc and not pair.account_email:
            pair.account_email = curr_acc

    # Attach the image to the appropriate orientation slot
    is_front = (orientation.upper() == EvidenceImage.Orientation.FRONT)
    if is_front:
        pair.front_image = image
    else:
        pair.rear_image = image

    # Update canonical detected plate if image has a detected plate
    if image.detected_plate and (pair.registration_number_detected.startswith("BIKE-") or pair.registration_number_detected.startswith("CONVEYOR-")):
        pair.registration_number_detected = image.detected_plate

    pair.refresh_completeness()
    if pair.is_complete:
        pair.verification_status = VehicleInstallationPair.VerificationStatus.PENDING_REVIEW
        pair.operator_note = f"Auto-paired via Mobile On-Conveyor Direct Capture (Bike #{sequence_num} | 1F + 1R Complete | bike_id:{clean_id})"
        image.status = EvidenceImage.Status.MATCHED
        image.save(update_fields=["status"])
        if is_front and pair.rear_image:
            pair.rear_image.status = EvidenceImage.Status.MATCHED
            pair.rear_image.save(update_fields=["status"])
        elif not is_front and pair.front_image:
            pair.front_image.status = EvidenceImage.Status.MATCHED
            pair.front_image.save(update_fields=["status"])
    else:
        missing_side = "REAR" if is_front else "FRONT"
        pair.operator_note = f"Mobile On-Conveyor: Bike #{sequence_num} awaiting {missing_side} photo (bike_id:{clean_id})"
        image.status = EvidenceImage.Status.INCOMPLETE
        image.save(update_fields=["status"])

    pair.save()
    return pair, pair.is_complete


def purge_evidence_file(image: EvidenceImage) -> bool:
    """
    Safely unlinks physical vault files (vault_file, thumbnail_file, preview_file)
    from disk and updates the EvidenceImage record to PRUNED without deleting the database row.
    """
    for file_field in [image.vault_file, image.thumbnail_file, image.preview_file]:
        if not file_field:
            continue
        try:
            abs_p = resolve_vault_path(file_field)
            if abs_p and abs_p.exists() and abs_p.is_file():
                abs_p.unlink(missing_ok=True)
                logger.info("Purged vault file from disk: %s", abs_p)
        except Exception as exc:
            logger.warning("Failed to unlink evidence file %s: %s", file_field, exc)

    image.is_file_pruned = True
    image.pruned_at = timezone.now()
    image.status = EvidenceImage.Status.PRUNED
    image.save(update_fields=["is_file_pruned", "pruned_at", "status"])
    return True


def process_single_image_vision(image: EvidenceImage, save_crops: bool = False) -> Dict[str, Any]:
    """
    Executes the vision pipeline on a single EvidenceImage (plate detection, OCR, normalization)
    and updates the image record attributes in-place.
    """
    from core.vision import detector, normalizer, ocr_engine, preprocess

    try:
        abs_path = resolve_vault_path(image.vault_file)
        if not abs_path or not abs_path.exists():
            image.status = EvidenceImage.Status.FAILED
            image.error_message = "Vault file missing on disk for vision processing."
            image.save(update_fields=["status", "error_message"])
            return {"success": False, "error": image.error_message}

        raw_img = preprocess.load_image(str(abs_path))
        pre = preprocess.preprocess_pipeline(raw_img)

        from core.vision import INFERENCE_LOCK
        with INFERENCE_LOCK:
            det = detector.detect_plate(pre)
            crop = detector.crop_raw_detection(raw_img, pre, det) if det else None
            ocr_res = ocr_engine.read_plate_text(crop) if crop is not None else None
        raw_plate = ocr_res.text if ocr_res else ""
        conf = ocr_res.confidence if ocr_res else 0.0

        min_conf = float(getattr(settings, "OCR_MIN_CONFIDENCE", 0.55))
        norm = normalizer.normalize_plate(raw_plate) if raw_plate else {"canonical": "", "is_valid": False}

        if det:
            image.bbox = det.bbox
            image.detector_confidence = det.confidence
        image.detected_plate = norm["canonical"] or raw_plate[:32]
        image.ocr_confidence = conf

        if norm["is_valid"] and (conf is None or conf >= min_conf):
            image.status = EvidenceImage.Status.PLATE_DETECTED
            image.error_message = ""
        else:
            image.status = EvidenceImage.Status.NEEDS_REVIEW
            if not raw_plate:
                image.error_message = "Plate localized but OCR extracted no readable text."
            elif not norm["is_valid"]:
                image.error_message = f"Invalid plate syntax '{image.detected_plate}'"
            else:
                image.error_message = f"OCR confidence {conf:.2f} below threshold"

        image.processed_at = timezone.now()
        image.save(update_fields=[
            "bbox", "detector_confidence", "detected_plate",
            "ocr_confidence", "status", "error_message", "processed_at"
        ])

        return {
            "success": True,
            "detected_plate": image.detected_plate,
            "ocr_confidence": image.ocr_confidence,
            "detector_confidence": image.detector_confidence,
            "status": image.status,
            "error_message": image.error_message,
        }
    except Exception as exc:
        logger.exception("Error processing single image vision for %s: %s", image.id, exc)
        image.status = EvidenceImage.Status.FAILED
        image.error_message = f"Vision error: {exc}"
        image.save(update_fields=["status", "error_message"])
        return {"success": False, "error": str(exc)}


import threading as _threading

# Photos from one phone (or two tabs) can arrive at the same moment. Finding-or-creating a batch and
# a conveyor pair are check-then-create steps, so they run one at a time in this process (the web
# server is one process) to never make two "#1" batches or two half-pairs for the same bike.
_BATCH_LOCK = _threading.RLock()
_PAIR_LOCK = _threading.RLock()


def _one_at_a_time(fn, lock):
    import functools

    @functools.wraps(fn)
    def run(*args, **kwargs):
        with lock:
            return fn(*args, **kwargs)
    return run


def _writers_see_every_account() -> None:
    """Ingestion and pairing write records with globally unique keys (file hash, batch id, one pair per
    photo): they must see every account's rows even when an upload request starts them."""
    from core.services.account_scope import system_task
    for _name in ("create_ingestion_batch", "ingest_from_disk", "ingest_uploaded_file", "get_or_create_mobile_batch",
                  "get_or_create_uturn_batch", "link_or_create_conveyor_pair", "process_single_image_vision"):
        globals()[_name] = system_task(globals()[_name])
    for _name in ("get_or_create_mobile_batch", "get_or_create_uturn_batch"):
        globals()[_name] = _one_at_a_time(globals()[_name], _BATCH_LOCK)
    globals()["link_or_create_conveyor_pair"] = _one_at_a_time(globals()["link_or_create_conveyor_pair"], _PAIR_LOCK)


_writers_see_every_account()
