"""
Pairwise association engine.

Groups EvidenceImage rows by their normalized `detected_plate`, then
evaluates the orientation makeup of each group against the rules from
the roadmap:

    1 FRONT + 1 REAR  -> is_complete=True,  verification_status=PENDING_REVIEW
    only 1 photo       -> is_complete=False, verification_status=INCOMPLETE
    2 FRONTs or 2 REARs -> verification_status=CONFLICT (operator must pick)

This module only touches EvidenceImage + VehicleInstallationPair; order
matching against InstallationOrder is handled separately in
core/matcher/order_matcher.py so the two concerns stay independently
testable.
"""
import logging
from collections import defaultdict
from dataclasses import dataclass, field
from typing import Any, Dict, Iterable, List, Optional, Tuple

from django.db import transaction

from core.models import EvidenceImage, VehicleInstallationPair
from core.services.camera_naming import extract_chronological_sort_key, parse_camera_filename

logger = logging.getLogger(__name__)


def _resolve_images_ownership(
    images: Iterable[Optional[EvidenceImage]],
    batch: Optional[Any] = None,
) -> Tuple[str, Optional[Any], str]:
    """
    Resolves (facility_code, operator, account_email) from an IngestionBatch
    or its EvidenceImage rows so pairs always inherit their batch's bond and
    connected ITMS account rather than falling back to model default 'AGM'.
    """
    from core.services import account_scope, bond_service

    batch_cand = batch
    if batch_cand is None:
        for img in images:
            if img is not None and getattr(img, "batch_id", None):
                batch_cand = img.batch
                if batch_cand is not None:
                    break

    operator = getattr(batch_cand, "operator", None) if batch_cand else None
    account_email = str(getattr(batch_cand, "account_email", "") or "").strip()
    facility_code = str(getattr(batch_cand, "facility_code", "") or "").strip().upper()

    if operator is not None and not account_email:
        try:
            account_email = account_scope.capture_account_for(operator, facility_code) or ""
        except Exception:
            account_email = ""
        if not account_email:
            try:
                from core.models import OperatorITMSSession

                sess = OperatorITMSSession.objects.filter(user=operator).first()
                if sess and sess.itms_email and str(sess.itms_email).strip():
                    account_email = str(sess.itms_email).strip()
                if not facility_code and sess and sess.active_bond_code:
                    facility_code = str(sess.active_bond_code).strip().upper()
            except Exception:
                pass
        if not account_email and getattr(operator, "email", None):
            account_email = str(operator.email).strip()

    if not account_email:
        try:
            from core.services.itms_web_client import fallback_itms_account

            account_email = str(fallback_itms_account() or "").strip()
        except Exception:
            account_email = ""

    if not facility_code:
        if operator is not None:
            try:
                facility_code = (bond_service.get_user_scoped_bond_code(operator) or "").strip().upper()
            except Exception:
                facility_code = ""
        if not facility_code and operator is not None:
            try:
                from core.models import OperatorProfile

                prof = OperatorProfile.objects.filter(user=operator).first()
                if prof and prof.active_facility:
                    facility_code = str(prof.active_facility).strip().upper()
            except Exception:
                pass
        if not facility_code:
            facility_code = bond_service.resolve_facility_code(account_email=account_email)

    return (facility_code or "AGM", operator, account_email)


@dataclass
class AssociationSummary:
    groups_processed: int = 0
    complete_pairs: int = 0
    incomplete: int = 0
    conflicts: int = 0
    pairs_created: int = 0
    pairs_updated: int = 0
    discrepancies: List[str] = field(default_factory=list)
    missing_photos: List[Dict] = field(default_factory=list)
    details: List[str] = field(default_factory=list)


def _group_eligible_images() -> Dict[str, List[EvidenceImage]]:
    """
    Group images that have a plate detected and aren't already terminal
    (submitted/duplicate) by their canonical plate string.
    """
    excluded_status = {EvidenceImage.Status.SUBMITTED, EvidenceImage.Status.DUPLICATE_SKIPPED}
    qs = (
        EvidenceImage.objects.exclude(status__in=excluded_status)
        .exclude(detected_plate="")
        .order_by("ingested_at")
    )
    groups: Dict[str, List[EvidenceImage]] = defaultdict(list)
    for image in qs:
        groups[image.detected_plate].append(image)
    return groups


def _resolve_group(
    plate: str,
    images: List[EvidenceImage],
    active_orders: Optional[List[Dict]] = None,
    registry: Optional[List] = None,
    order_map: Optional[Dict[int, "InstallationOrder"]] = None,
) -> VehicleInstallationPair:
    fronts = [img for img in images if img.orientation == EvidenceImage.Orientation.FRONT]
    rears = [img for img in images if img.orientation == EvidenceImage.Orientation.REAR]

    from core.matcher.order_matcher import match_pair_to_order
    # Whose work this is: the photos' batch account (the operator who uploaded), never another
    # operator's shared server session.
    pair_facility, pair_operator, curr_acc = _resolve_images_ownership(images)

    # Strictly never reuse or overwrite historical SUBMITTED or operator-APPROVED pairs
    locked_statuses = (
        VehicleInstallationPair.VerificationStatus.SUBMITTED,
        VehicleInstallationPair.VerificationStatus.APPROVED,
    )
    pair_qs = VehicleInstallationPair.objects.filter(
        registration_number_detected=plate,
    ).exclude(
        verification_status__in=locked_statuses
    )
    if pair_facility:
        pair_qs = pair_qs.filter(facility_code=pair_facility)
    pair = pair_qs.first()

    if not pair:
        pair = VehicleInstallationPair.objects.create(
            registration_number_detected=plate,
            verification_status=VehicleInstallationPair.VerificationStatus.INCOMPLETE,
            facility_code=pair_facility,
            operator=pair_operator,
            account_email=curr_acc,
        )
    if pair_facility and pair.facility_code != pair_facility:
        pair.facility_code = pair_facility
    if pair_operator and not pair.operator_id:
        pair.operator = pair_operator
    if curr_acc and not pair.account_email:
        pair.account_email = curr_acc

    if len(fronts) == 1 and len(rears) == 1:
        pair.front_image = fronts[0]
        pair.rear_image = rears[0]
        pair.is_complete = True
        pair.operator_note = f"Auto-paired via Plate String Equality ('{plate}') | 1 Front + 1 Rear detected"
        for img in (fronts[0], rears[0]):
            img.status = EvidenceImage.Status.MATCHED
            img.save(update_fields=["status"])
        match_pair_to_order(pair, active_orders=active_orders, registry=registry, order_map=order_map)

    elif len(fronts) + len(rears) == 1:
        pair.is_complete = False
        pair.verification_status = VehicleInstallationPair.VerificationStatus.INCOMPLETE
        pair.order = None
        only = (fronts + rears)[0]
        if fronts:
            pair.front_image = only
            pair.rear_image = None
            pair.operator_note = f"Incomplete Pair: Only 1 FRONT photo detected for plate '{plate}' (Rear photo missing)"
        else:
            pair.front_image = None
            pair.rear_image = only
            pair.operator_note = f"Incomplete Pair: Only 1 REAR photo detected for plate '{plate}' (Front photo missing)"
        only.status = EvidenceImage.Status.INCOMPLETE
        only.save(update_fields=["status"])

    else:
        # 2+ fronts, 2+ rears, or some other ambiguous mix
        pair.is_complete = False
        pair.verification_status = VehicleInstallationPair.VerificationStatus.CONFLICT
        pair.order = None
        pair.operator_note = f"Conflict: Ambiguous orientation makeup ({len(fronts)} Fronts, {len(rears)} Rears) detected for plate '{plate}'"
        for img in images:
            img.status = EvidenceImage.Status.NEEDS_REVIEW
            img.save(update_fields=["status"])

    pair.save()
    return pair


import os
from difflib import SequenceMatcher
from typing import Optional


def _plate_similarity(p1: str, p2: str) -> float:
    """Returns character similarity between two plates (0.0 to 1.0).

    Strict Guardrails:
    1. If both strings are valid complete plates (or canonicalized Ugandan plates)
       and are not equal (e.g. UMA496QV vs UMA496QW), they belong to TWO DIFFERENT
       vehicles. Similarity MUST be 0.0 to prevent cross-pairing sibling series plates.
    2. If both plates contain numeric digits, and their digits differ (e.g. 496 vs 497),
       similarity MUST be 0.0.
    3. If both plates share the same numeric digits (e.g. 496) but their letter suffixes
       differ (e.g. QV vs QW), they are sibling series plates, NOT an OCR mistake!
       Similarity MUST be 0.0.
    4. Two plates are only similar (>0.0) if one is an OCR confusable/noisy corruption
       of the other, or they canonicalize to the identical plate string.
    """
    if not p1 or not p2:
        return 0.0
    p1_clean = "".join(c for c in p1.upper() if c.isalnum())
    p2_clean = "".join(c for c in p2.upper() if c.isalnum())
    if p1_clean == p2_clean:
        return 1.0

    from core.vision import normalizer

    # 1. If both are valid Ugandan plates and differ, they are distinct physical vehicles
    if normalizer.is_valid_plate(p1_clean) and normalizer.is_valid_plate(p2_clean):
        return 0.0

    # 2. Positional normalization comparison (e.g. OCR read 0 as O or 8 as B in letter/digit slots)
    norm1 = normalizer.normalize_plate(p1_clean)
    norm2 = normalizer.normalize_plate(p2_clean)
    if norm1.get("canonical") and norm2.get("canonical"):
        if norm1["canonical"] == norm2["canonical"]:
            return 0.98

    # 3. Numeric sequence & sibling suffix comparison
    import re
    d1_match = re.findall(r"\d+", p1_clean)
    d2_match = re.findall(r"\d+", p2_clean)
    if d1_match and d2_match:
        digits1 = "".join(d1_match)
        digits2 = "".join(d2_match)
        # If numbers differ completely (e.g. 496 vs 497), never pair
        if digits1 != digits2:
            return 0.0
        # If numbers are identical (e.g. both '496')
        # Check suffixes: if both have trailing letters and they differ, they are sibling plates!
        sfx1 = re.sub(r"^\D*\d+", "", p1_clean)
        sfx2 = re.sub(r"^\D*\d+", "", p2_clean)
        if sfx1 and sfx2 and sfx1 != sfx2:
            return 0.0

    # Guard against short prefixes (like 'UMA') matching every plate via substring
    if (p1_clean in p2_clean or p2_clean in p1_clean) and min(len(p1_clean), len(p2_clean)) >= 7:
        return 0.85
    ratio = SequenceMatcher(None, p1_clean, p2_clean).ratio()
    return ratio if ratio < 0.85 else 0.0


def _clean_stem_name(path_str: str) -> str:
    """Strips common orientation tokens and prefixes to find canonical base matching stem."""
    if not path_str:
        return ""
    base = os.path.basename(path_str)
    stem, _ = os.path.splitext(base)
    stem_clean = stem.lower().strip()
    # Remove leading common prefixes
    for pfx in ("front_", "rear_", "front-", "rear-", "f_", "r_", "img_", "image_", "dsc_", "pic_", "cam01_", "cam02_", "cam1_", "cam2_"):
        if stem_clean.startswith(pfx):
            stem_clean = stem_clean[len(pfx):]
            break
    # Remove trailing common orientation suffixes
    for sfx in ("_front", "_rear", "-front", "-rear", "_f", "_r", "-f", "-r"):
        if stem_clean.endswith(sfx):
            stem_clean = stem_clean[:-len(sfx)]
            break
    return stem_clean.strip()


def _align_and_pair_candidates(
    fronts: List[EvidenceImage],
    rears: List[EvidenceImage],
    batch,
    summary: AssociationSummary,
    paired_image_ids: set,
    label_prefix: str = "",
    active_orders: Optional[List[Dict]] = None,
    registry: Optional[List] = None,
    order_map: Optional[Dict[int, "InstallationOrder"]] = None,
) -> Tuple[List[EvidenceImage], List[EvidenceImage]]:
    """Runs multi-tier association on candidate front and rear image sets.

    Tiers:
      Tier 1: Filename Synergy (Matching stems & camera shutter sequence counters)
      Tier 2: Plate OCR Direct Match (Anchor matching for high-confidence plates)
      [Clock Drift Calibration]: Computes relative clock skew Δt between field cameras from anchor pairs
      Tier 3: Temporal Trajectory Alignment (U-Turn Walk with calibrated camera timestamps)
      Tier 4: Temporal Proximity Alignment (Parallel Walk with calibrated camera timestamps)

    Returns:
      (surplus_fronts, surplus_rears)
    """
    import os
    import statistics
    from django.db.models import Q
    from core.matcher.order_matcher import match_pair_to_order

    unpaired_fronts = list(fronts)
    unpaired_rears = list(rears)
    resolved_pairs = []

    # Detect if this candidate set belongs to an Off-Conveyor U-Turn walk
    batch_label = (batch.source_label or "") if batch else ""
    is_uturn_context = (
        "u-turn" in batch_label.lower()
        or "uturn" in batch_label.lower()
        or any(
            ("uturn" in (img.original_source_path or img.vault_file or "").lower() or
             "u-turn" in (img.original_source_path or img.vault_file or "").lower())
            for img in (fronts + rears)
        )
    )

    def _is_image_uturn(img: EvidenceImage) -> bool:
        if not img:
            return False
        p = (img.original_source_path or img.vault_file or "").lower()
        return "uturn" in p or "u-turn" in p

    # --- Tier 1: Filename Synergy (Matching Stems & Shutter Indices) ---
    # 1A: Exact stem match (e.g. front/01.jpg <-> rear/01.jpg or front/bike1.jpg <-> rear/bike1.jpg)
    matched_f_ids = set()
    matched_r_ids = set()
    if not is_uturn_context:
        for f_img in unpaired_fronts:
            if _is_image_uturn(f_img):
                continue
            f_clean = _clean_stem_name(f_img.original_source_path or f_img.vault_file)
            if not f_clean or f_clean in ("front", "rear"):
                continue
            for r_img in unpaired_rears:
                if r_img.id in matched_r_ids or _is_image_uturn(r_img):
                    continue
                r_clean = _clean_stem_name(r_img.original_source_path or r_img.vault_file)
                if r_clean == f_clean:
                    matched_f_ids.add(f_img.id)
                    matched_r_ids.add(r_img.id)
                    canonical_plate = r_img.detected_plate or f_img.detected_plate or f"PAIR-{f_clean.upper()}"
                    f_name = os.path.basename(f_img.original_source_path or f_img.vault_file)
                    r_name = os.path.basename(r_img.original_source_path or r_img.vault_file)
                    note = f"Auto-paired via Filename Stem Alignment ('{f_name}' <-> '{r_name}') | Identical stem '{f_clean}'"
                    resolved_pairs.append((f_img, r_img, canonical_plate, note))
                    break

        unpaired_fronts = [f for f in unpaired_fronts if f.id not in matched_f_ids]
        unpaired_rears = [r for r in unpaired_rears if r.id not in matched_r_ids]

    # 1B: Exact shutter sequence index match (e.g. CAM01_0005 vs CAM02_0005)
    matched_f_ids = set()
    matched_r_ids = set()
    if not is_uturn_context:
        for f_img in unpaired_fronts:
            if _is_image_uturn(f_img):
                continue
            f_sig = parse_camera_filename(f_img.original_source_path or f_img.vault_file)
            if f_sig.sequence_number is None:
                continue
            for r_img in unpaired_rears:
                if r_img.id in matched_r_ids or _is_image_uturn(r_img):
                    continue
                r_sig = parse_camera_filename(r_img.original_source_path or r_img.vault_file)
                if r_sig.sequence_number == f_sig.sequence_number:
                    matched_f_ids.add(f_img.id)
                    matched_r_ids.add(r_img.id)
                    canonical_plate = r_img.detected_plate or f_img.detected_plate or f"PAIR-SEQ{f_sig.sequence_number:02d}"
                    note = f"Auto-paired via Camera Shutter Index (#{f_sig.sequence_number} <-> #{r_sig.sequence_number}) | {f_sig.vendor_convention}"
                    resolved_pairs.append((f_img, r_img, canonical_plate, note))
                    break

        unpaired_fronts = [f for f in unpaired_fronts if f.id not in matched_f_ids]
        unpaired_rears = [r for r in unpaired_rears if r.id not in matched_r_ids]

    # --- Tier 2: Plate OCR Direct Match (High-Confidence Anchors) ---
    matched_f_ids = set()
    matched_r_ids = set()
    for f_img in unpaired_fronts:
        if not f_img.detected_plate:
            continue
        best_r = None
        best_sim = 0.0
        for r_img in unpaired_rears:
            if r_img.id in matched_r_ids or not r_img.detected_plate:
                continue
            sim = _plate_similarity(f_img.detected_plate, r_img.detected_plate)
            if sim >= 0.85 and sim > best_sim:
                best_sim = sim
                best_r = r_img
        if best_r:
            matched_f_ids.add(f_img.id)
            matched_r_ids.add(best_r.id)
            canonical_plate = best_r.detected_plate or f_img.detected_plate
            sim_pct = int(best_sim * 100)
            note = f"Auto-paired via Plate OCR Match ('{canonical_plate}', {sim_pct}% similarity)"
            resolved_pairs.append((f_img, best_r, canonical_plate, note))

    unpaired_fronts = [f for f in unpaired_fronts if f.id not in matched_f_ids]
    unpaired_rears = [r for r in unpaired_rears if r.id not in matched_r_ids]

    # --- Clock Drift Calibration for Multi-Camera Setups ---
    # Calculate relative time offset Δt = t_front - t_rear from confirmed anchor pairs
    clock_offsets = []
    for f_img, r_img, _, _ in resolved_pairs:
        f_t = (f_img.captured_at or f_img.ingested_at).timestamp()
        r_t = (r_img.captured_at or r_img.ingested_at).timestamp()
        clock_offsets.append(f_t - r_t)

    estimated_skew = statistics.median(clock_offsets) if clock_offsets else 0.0

    def _get_f_time(img: EvidenceImage) -> float:
        return (img.captured_at or img.ingested_at).timestamp()

    def _get_r_time(img: EvidenceImage) -> float:
        # Apply camera clock drift calibration if detected
        return (img.captured_at or img.ingested_at).timestamp() + estimated_skew

    # --- Tier 3: Temporal Trajectory Alignment (U-Turn Walk Detection) ---
    if unpaired_fronts and unpaired_rears:
        from core.services import config_service
        uturn_threshold = int(config_service.get_setting("matcher.uturn_threshold_seconds", 1800))

        unpaired_rears.sort(key=lambda img: extract_chronological_sort_key(img.original_source_path or img.vault_file, img.captured_at, img.ingested_at))
        unpaired_fronts.sort(key=lambda img: extract_chronological_sort_key(img.original_source_path or img.vault_file, img.captured_at, img.ingested_at))

        r_first_time = _get_r_time(unpaired_rears[0])
        r_last_time = _get_r_time(unpaired_rears[-1])
        f_first_time = _get_f_time(unpaired_fronts[0])
        f_last_time = _get_f_time(unpaired_fronts[-1])

        gap_uturn = min(abs(f_first_time - r_last_time), abs(r_first_time - f_last_time))
        gap_parallel = abs(f_first_time - r_first_time)
        is_uturn = is_uturn_context or (
            (len(unpaired_fronts) > 1 or len(unpaired_rears) > 1)
            and (gap_uturn <= gap_parallel)
            and (gap_uturn <= uturn_threshold)
        )

        if is_uturn:
            skew_desc = f" [Clock Skew Calibrated: Δt={int(estimated_skew)}s]" if abs(estimated_skew) >= 1.0 else ""
            walk_desc = f"Temporal Trajectory (U-Turn Walk, Δt turnaround = {int(gap_uturn)}s{skew_desc})"

            t_pair_count = min(len(unpaired_rears), len(unpaired_fronts))

            if f_first_time >= r_first_time:
                # Rears captured outbound (R_0 .. R_{N-1}), turnaround, Fronts captured return (F_0 .. F_{M-1})
                # Turnaround anchor is between R_{N-1} and F_0:
                # Step k from turnaround: R_{N-1-k} <-> F_k
                for step_idx, k in enumerate(range(t_pair_count - 1, -1, -1), 1):
                    r_img = unpaired_rears[len(unpaired_rears) - 1 - k]
                    f_img = unpaired_fronts[k]
                    canonical_plate = r_img.detected_plate or f_img.detected_plate
                    if not canonical_plate:
                        batch_tag = batch.batch_id.split("-")[-1] if batch else "SEQ"
                        pair_num = summary.complete_pairs + len(resolved_pairs) + 1
                        canonical_plate = f"PAIR-{batch_tag.upper()}-{pair_num:02d}"
                    note = f"Auto-paired via {walk_desc} | Row Position #{step_idx}"
                    resolved_pairs.append((f_img, r_img, canonical_plate, note))

                surplus_rears = unpaired_rears[:len(unpaired_rears) - t_pair_count]
                surplus_fronts = unpaired_fronts[t_pair_count:]
            else:
                # Fronts captured outbound (F_0 .. F_{M-1}), turnaround, Rears captured return (R_0 .. R_{N-1})
                # Turnaround anchor is between F_{M-1} and R_0:
                # Step k from turnaround: F_{M-1-k} <-> R_k
                for step_idx, k in enumerate(range(t_pair_count - 1, -1, -1), 1):
                    f_img = unpaired_fronts[len(unpaired_fronts) - 1 - k]
                    r_img = unpaired_rears[k]
                    canonical_plate = r_img.detected_plate or f_img.detected_plate
                    if not canonical_plate:
                        batch_tag = batch.batch_id.split("-")[-1] if batch else "SEQ"
                        pair_num = summary.complete_pairs + len(resolved_pairs) + 1
                        canonical_plate = f"PAIR-{batch_tag.upper()}-{pair_num:02d}"
                    note = f"Auto-paired via {walk_desc} | Row Position #{step_idx}"
                    resolved_pairs.append((f_img, r_img, canonical_plate, note))

                surplus_fronts = unpaired_fronts[:len(unpaired_fronts) - t_pair_count]
                surplus_rears = unpaired_rears[t_pair_count:]

            unpaired_fronts = surplus_fronts
            unpaired_rears = surplus_rears

    # --- Tier 4: Temporal Proximity Alignment (Parallel Walk) ---
    if unpaired_fronts and unpaired_rears:
        unpaired_rears.sort(key=lambda img: extract_chronological_sort_key(img.original_source_path or img.vault_file, img.captured_at, img.ingested_at))
        unpaired_fronts.sort(key=lambda img: extract_chronological_sort_key(img.original_source_path or img.vault_file, img.captured_at, img.ingested_at))

        r_first_time = _get_r_time(unpaired_rears[0])
        f_first_time = _get_f_time(unpaired_fronts[0])
        gap_parallel = abs(f_first_time - r_first_time)

        aligned_rears = list(unpaired_rears)
        aligned_fronts = list(unpaired_fronts)
        skew_desc = f" [Clock Skew Calibrated: Δt={int(estimated_skew)}s]" if abs(estimated_skew) >= 1.0 else ""
        walk_desc = f"Temporal Proximity (Parallel Walk, Δt = {int(gap_parallel)}s{skew_desc})"

        t_pair_count = min(len(aligned_rears), len(aligned_fronts))
        for i in range(t_pair_count):
            r_img = aligned_rears[i]
            f_img = aligned_fronts[i]
            canonical_plate = r_img.detected_plate or f_img.detected_plate
            if not canonical_plate:
                batch_tag = batch.batch_id.split("-")[-1] if batch else "SEQ"
                pair_num = summary.complete_pairs + len(resolved_pairs) + 1
                canonical_plate = f"PAIR-{batch_tag.upper()}-{pair_num:02d}"
            note = f"Auto-paired via {walk_desc} | Walk Step #{i+1}"
            resolved_pairs.append((f_img, r_img, canonical_plate, note))

        surplus_fronts = aligned_fronts[t_pair_count:]
        surplus_rears = aligned_rears[t_pair_count:]
    else:
        surplus_fronts = list(unpaired_fronts)
        surplus_rears = list(unpaired_rears)

    # Commit resolved complete pairs
    matched_image_ids = set()
    locked_statuses = (
        VehicleInstallationPair.VerificationStatus.SUBMITTED,
        VehicleInstallationPair.VerificationStatus.APPROVED,
    )
    locked_img_ids = set()
    for f_id, r_id in VehicleInstallationPair.all_accounts.filter(
        is_deleted=False,
        verification_status__in=locked_statuses,
    ).values_list("front_image_id", "rear_image_id"):
        if f_id:
            locked_img_ids.add(f_id)
        if r_id:
            locked_img_ids.add(r_id)

    for f_img, r_img, canonical_plate, note in resolved_pairs:
        if (f_img and f_img.id in locked_img_ids) or (r_img and r_img.id in locked_img_ids):
            paired_image_ids.add(r_img.id)
            paired_image_ids.add(f_img.id)
            continue
        full_note = f"{label_prefix}{note}" if label_prefix else note
        VehicleInstallationPair.objects.filter(
            Q(front_image=f_img) | Q(rear_image=r_img) | Q(front_image=r_img) | Q(rear_image=f_img)
        ).exclude(verification_status__in=locked_statuses).delete()

        batch_cand = (f_img.batch if f_img and f_img.batch else None) or (r_img.batch if r_img and r_img.batch else None) or batch
        pair_facility, pair_operator, pair_email = _resolve_images_ownership([f_img, r_img], batch=batch_cand)

        pair = VehicleInstallationPair.objects.create(
            registration_number_detected=canonical_plate,
            front_image=f_img,
            rear_image=r_img,
            facility_code=pair_facility,
            operator=pair_operator,
            account_email=pair_email,
            is_complete=True,
            operator_note=full_note,
            verification_status=VehicleInstallationPair.VerificationStatus.CONFLICT,
        )

        r_img.status = EvidenceImage.Status.MATCHED
        f_img.status = EvidenceImage.Status.MATCHED
        matched_image_ids.add(r_img.id)
        matched_image_ids.add(f_img.id)

        match_pair_to_order(pair, active_orders=active_orders, registry=registry, order_map=order_map)

        paired_image_ids.add(r_img.id)
        paired_image_ids.add(f_img.id)
        summary.complete_pairs += 1
        summary.details.append(f"✓ Pair [{canonical_plate}]: {full_note}")

    if matched_image_ids:
        EvidenceImage.objects.filter(id__in=matched_image_ids).update(status=EvidenceImage.Status.MATCHED)

    return surplus_fronts, surplus_rears


def _associate_batch_sequences(
    batch,
    summary: AssociationSummary,
    active_orders: Optional[List[Dict]] = None,
    registry: Optional[List] = None,
    order_map: Optional[Dict[int, "InstallationOrder"]] = None,
) -> set:
    """Associates photos within a batch using camera timestamp sequences.

    Handles:
      1. Clustering batch photos into distinct walk sessions based on timestamp gaps (>30 minutes
         or when previous session has completed both orientations).
      2. Handling unknown orientation fallback when one orientation is deficient.
      3. Multi-tier intra-session association (stems, camera sequence, U-turn, plate OCR, parallel).
      4. Cross-session batch reconciliation to pair complementary surplus photos across sessions.
      5. Accurate reporting of true batch-level discrepancies and incomplete pairs.
    """
    paired_image_ids = set()
    excluded_status = {EvidenceImage.Status.SUBMITTED, EvidenceImage.Status.DUPLICATE_SKIPPED}
    locked_statuses = (
        VehicleInstallationPair.VerificationStatus.SUBMITTED,
        VehicleInstallationPair.VerificationStatus.APPROVED,
    )
    locked_img_ids = set()
    for f_id, r_id in VehicleInstallationPair.all_accounts.filter(
        is_deleted=False,
        verification_status__in=locked_statuses,
    ).values_list("front_image_id", "rear_image_id"):
        if f_id:
            locked_img_ids.add(f_id)
        if r_id:
            locked_img_ids.add(r_id)

    # Fetch all eligible images ordered by composite chronological key (EXIF + Camera Sequential),
    # never touching photos already locked inside SUBMITTED or operator-APPROVED pairs.
    all_imgs = [
        img for img in batch.images.select_related("batch").exclude(status__in=excluded_status)
        if img.id not in locked_img_ids
    ]
    paired_image_ids.update(locked_img_ids)
    if not all_imgs:
        return paired_image_ids

    all_imgs.sort(key=lambda img: extract_chronological_sort_key(
        img.original_source_path or img.vault_file,
        img.captured_at,
        img.ingested_at,
    ))

    # 1. Cluster into walk sessions
    sessions = []
    current_session = []
    for img in all_imgs:
        if not current_session:
            current_session.append(img)
        else:
            prev_time = (current_session[-1].captured_at or current_session[-1].ingested_at).timestamp()
            curr_time = (img.captured_at or img.ingested_at).timestamp()
            dt = abs(curr_time - prev_time)

            has_front = any(i.orientation == EvidenceImage.Orientation.FRONT for i in current_session)
            has_rear = any(i.orientation == EvidenceImage.Orientation.REAR for i in current_session)
            is_complete_cycle = has_front and has_rear

            should_split = False
            if dt > 14400:  # > 4 hours: always split (different work shift)
                should_split = True
            elif dt > 1800 and is_complete_cycle:  # > 30 mins and previous session has both sides
                should_split = True

            if should_split:
                sessions.append(current_session)
                current_session = [img]
            else:
                current_session.append(img)
    if current_session:
        sessions.append(current_session)

    from django.db.models import Q
    from core.matcher.order_matcher import match_pair_to_order

    # 2. Process each session independently
    batch_surplus_fronts = []
    batch_surplus_rears = []

    for session_idx, session in enumerate(sessions, 1):
        rears = [img for img in session if img.orientation == EvidenceImage.Orientation.REAR]
        fronts = [img for img in session if img.orientation == EvidenceImage.Orientation.FRONT]
        unknowns = [img for img in session if img.orientation not in (EvidenceImage.Orientation.REAR, EvidenceImage.Orientation.FRONT)]

        # If unknowns exist and one side has fewer images, assign unknowns to the deficit side
        if unknowns:
            diff = len(rears) - len(fronts)
            if diff > 0:
                take = min(diff, len(unknowns))
                for u_img in unknowns[:take]:
                    u_img.orientation = EvidenceImage.Orientation.FRONT
                    u_img.save(update_fields=["orientation"])
                    fronts.append(u_img)
            elif diff < 0:
                take = min(-diff, len(unknowns))
                for u_img in unknowns[:take]:
                    u_img.orientation = EvidenceImage.Orientation.REAR
                    u_img.save(update_fields=["orientation"])
                    rears.append(u_img)

        # Align and pair within session
        if fronts and rears:
            s_fronts, s_rears = _align_and_pair_candidates(
                fronts, rears, batch, summary, paired_image_ids, label_prefix="",
                active_orders=active_orders, registry=registry, order_map=order_map,
            )
            batch_surplus_fronts.extend(s_fronts)
            batch_surplus_rears.extend(s_rears)
        elif fronts and not rears:
            batch_surplus_fronts.extend(fronts)
        elif rears and not fronts:
            batch_surplus_rears.extend(rears)

    # 3. Cross-Session Batch Reconciliation
    if batch_surplus_fronts and batch_surplus_rears:
        final_surplus_fronts, final_surplus_rears = _align_and_pair_candidates(
            batch_surplus_fronts, batch_surplus_rears, batch, summary, paired_image_ids, label_prefix="Cross-Session ",
            active_orders=active_orders, registry=registry, order_map=order_map,
        )
    else:
        final_surplus_fronts = batch_surplus_fronts
        final_surplus_rears = batch_surplus_rears

    # 4. Handle true batch-level surplus and count discrepancies
    total_batch_fronts = len([img for img in all_imgs if img.orientation == EvidenceImage.Orientation.FRONT])
    total_batch_rears = len([img for img in all_imgs if img.orientation == EvidenceImage.Orientation.REAR])

    if final_surplus_fronts and not final_surplus_rears:
        disc_msg = (
            f"Batch {batch.batch_id}: Count discrepancy — "
            f"{total_batch_fronts} Front photo(s) vs {total_batch_rears} Rear photo(s). "
            f"{len(final_surplus_fronts)} REAR photo(s) MISSING!"
        )
        summary.discrepancies.append(disc_msg)
        summary.details.append(f"⚠️  {disc_msg}")

    elif final_surplus_rears and not final_surplus_fronts:
        disc_msg = (
            f"Batch {batch.batch_id}: Count discrepancy — "
            f"{total_batch_fronts} Front photo(s) vs {total_batch_rears} Rear photo(s). "
            f"{len(final_surplus_rears)} FRONT photo(s) MISSING!"
        )
        summary.discrepancies.append(disc_msg)
        summary.details.append(f"⚠️  {disc_msg}")

    elif final_surplus_fronts and final_surplus_rears:
        disc_msg = (
            f"Batch {batch.batch_id}: Count discrepancy — "
            f"{total_batch_fronts} Front photo(s) vs {total_batch_rears} Rear photo(s). "
            f"{len(final_surplus_fronts)} Front(s) and {len(final_surplus_rears)} Rear(s) could not be aligned."
        )
        summary.discrepancies.append(disc_msg)
        summary.details.append(f"⚠️  {disc_msg}")

    # Guard for Off-Conveyor U-Turn batches:
    # A U-Turn walk requires both directions (Rears outbound, Fronts return).
    # If one full orientation is completely absent (0 fronts or 0 rears), the walk is either
    # still in progress or incomplete. Do NOT create premature incomplete pairs!
    batch_label_lower = (batch.source_label or "").lower() if batch else ""
    is_uturn_walk = (
        "uturn" in batch_label_lower
        or "u-turn" in batch_label_lower
        or any(
            ("uturn" in (img.original_source_path or img.vault_file or "").lower()
             or "u-turn" in (img.original_source_path or img.vault_file or "").lower())
            for img in all_imgs
        )
    )
    if is_uturn_walk and (total_batch_fronts == 0 or total_batch_rears == 0):
        logger.info(
            "U-Turn batch %s has single orientation only (%d fronts, %d rears); skipping incomplete pair generation.",
            batch.batch_id if batch else "UNKNOWN",
            total_batch_fronts,
            total_batch_rears,
        )
        return paired_image_ids

    # Commit incomplete pairs for final surplus photos
    base_idx = summary.complete_pairs
    for s_idx, f_img in enumerate(final_surplus_fronts, base_idx + 1):
        if f_img.id in locked_img_ids:
            continue
        clean_plate = f_img.detected_plate or f"MISSING-REAR-{batch.batch_id.split('-')[-1].upper()}-{s_idx:02d}"
        VehicleInstallationPair.objects.filter(
            Q(front_image=f_img) | Q(rear_image=f_img)
        ).exclude(verification_status__in=locked_statuses).delete()

        surplus_fac, surplus_op, surplus_email = _resolve_images_ownership([f_img], batch=batch)
        pair = VehicleInstallationPair.objects.create(
            registration_number_detected=clean_plate,
            front_image=f_img,
            rear_image=None,
            facility_code=surplus_fac,
            operator=surplus_op,
            account_email=surplus_email,
            is_complete=False,
            verification_status=VehicleInstallationPair.VerificationStatus.INCOMPLETE,
            operator_note=f"Discrepancy: Rear photo missing in batch sequence ({total_batch_fronts} Fronts vs {total_batch_rears} Rears)",
        )
        f_img.status = EvidenceImage.Status.INCOMPLETE
        f_img.save(update_fields=["status"])
        match_pair_to_order(pair, active_orders=active_orders, registry=registry, order_map=order_map)
        paired_image_ids.add(f_img.id)
        summary.incomplete += 1
        fname = os.path.basename(f_img.original_source_path or f_img.vault_file)
        summary.missing_photos.append({
            "image": f_img,
            "orientation": "FRONT",
            "missing": "REAR",
            "filename": fname,
            "batch": batch.batch_id,
        })
        summary.details.append(f"⚠️  Surplus Front: {fname} (ID {f_img.id.hex[:6]}) is MISSING a Rear counterpart!")

    for s_idx, r_img in enumerate(final_surplus_rears, base_idx + 1):
        if r_img.id in locked_img_ids:
            continue
        clean_plate = r_img.detected_plate or f"MISSING-FRONT-{batch.batch_id.split('-')[-1].upper()}-{s_idx:02d}"
        VehicleInstallationPair.objects.filter(
            Q(front_image=r_img) | Q(rear_image=r_img)
        ).exclude(verification_status__in=locked_statuses).delete()

        surplus_fac, surplus_op, surplus_email = _resolve_images_ownership([r_img], batch=batch)
        pair = VehicleInstallationPair.objects.create(
            registration_number_detected=clean_plate,
            front_image=None,
            rear_image=r_img,
            facility_code=surplus_fac,
            operator=surplus_op,
            account_email=surplus_email,
            is_complete=False,
            verification_status=VehicleInstallationPair.VerificationStatus.INCOMPLETE,
            operator_note=f"Discrepancy: Front photo missing in batch sequence ({total_batch_fronts} Fronts vs {total_batch_rears} Rears)",
        )
        r_img.status = EvidenceImage.Status.INCOMPLETE
        r_img.save(update_fields=["status"])
        match_pair_to_order(pair, active_orders=active_orders, registry=registry, order_map=order_map)
        paired_image_ids.add(r_img.id)
        summary.incomplete += 1
        fname = os.path.basename(r_img.original_source_path or r_img.vault_file)
        summary.missing_photos.append({
            "image": r_img,
            "orientation": "REAR",
            "missing": "FRONT",
            "filename": fname,
            "batch": batch.batch_id,
        })
        summary.details.append(f"⚠️  Surplus Rear: {fname} (ID {r_img.id.hex[:6]}) is MISSING a Front counterpart!")

    return paired_image_ids


def get_closest_candidates(target_image: EvidenceImage, top_n: int = 10) -> List[Dict]:
    """Ranks and returns the closest candidate opposite-orientation photos for a given image.

    Used by the operator in the TUI to manually pick or verify matches.
    Ranked by:
      1. Capture timestamp proximity (closest in time)
      2. Camera filename sequential counter proximity (iPhone IMG_0041, WhatsApp WA0001)
      3. Plate text / substring similarity
      4. Same-batch affinity
    """
    if not target_image:
        return []

    target_time = target_image.captured_at or target_image.ingested_at
    target_orient = target_image.orientation
    desired_orient = (
        EvidenceImage.Orientation.FRONT if target_orient == EvidenceImage.Orientation.REAR
        else EvidenceImage.Orientation.REAR
    )

    qs = EvidenceImage.objects.exclude(id=target_image.id).exclude(
        status__in=[EvidenceImage.Status.SUBMITTED, EvidenceImage.Status.DUPLICATE_SKIPPED]
    )

    # Filter to desired orientation or unknown
    orient_candidates = qs.filter(orientation__in=[desired_orient, EvidenceImage.Orientation.UNKNOWN])
    if orient_candidates.exists():
        qs = orient_candidates

    if target_image.batch_id:
        same_batch_qs = qs.filter(batch_id=target_image.batch_id)
        if same_batch_qs.count() >= top_n:
            qs = same_batch_qs
        else:
            qs = qs.order_by("-ingested_at")[:200]
    else:
        qs = qs.order_by("-ingested_at")[:200]

    target_sig = parse_camera_filename(target_image.original_source_path or target_image.vault_file)
    candidates = []
    target_ts = target_time.timestamp() if target_time else 0.0

    for cand in qs:
        cand_time = cand.captured_at or cand.ingested_at
        cand_ts = cand_time.timestamp() if cand_time else 0.0
        time_diff = abs(cand_ts - target_ts) if target_ts and cand_ts else 999999.0

        sim = _plate_similarity(target_image.detected_plate, cand.detected_plate)

        cand_sig = parse_camera_filename(cand.original_source_path or cand.vault_file)

        # Sequence number proximity bonus (if both have sequential counters, e.g. iPhone, WA, DCF)
        seq_bonus = 0.0
        if target_sig.sequence_number is not None and cand_sig.sequence_number is not None:
            seq_diff = abs(cand_sig.sequence_number - target_sig.sequence_number)
            if seq_diff <= 15:
                seq_bonus = max(0.0, 15.0 - (seq_diff * 1.0))

        # Ranking score: higher is better
        # Score components:
        # - Plate similarity: up to 100 pts
        # - Sequential shutter counter proximity: up to 15 pts
        # - Timestamp proximity: 10 pts if within 60s, decaying to 0 at 30 mins
        time_score = 0.0
        if time_diff <= 60:
            time_score = 10.0
        elif time_diff <= 1800:
            time_score = max(0.0, 10.0 * (1.0 - (time_diff / 1800.0)))

        batch_score = 5.0 if cand.batch_id == target_image.batch_id else 0.0

        total_score = (sim * 100.0) + seq_bonus + time_score + batch_score

        # Format human-friendly time delta
        if time_diff < 60:
            diff_str = f"{int(time_diff)}s away"
        elif time_diff < 3600:
            diff_str = f"{int(time_diff // 60)}m {int(time_diff % 60)}s away"
        elif time_diff < 86400:
            diff_str = f"{int(time_diff // 3600)}h away"
        else:
            diff_str = f"{int(time_diff // 86400)}d away"

        fname = os.path.basename(cand.original_source_path or cand.vault_file)

        candidates.append({
            "image": cand,
            "id": str(cand.id),
            "filename": fname,
            "plate": cand.detected_plate or "—",
            "orientation": cand.orientation,
            "camera_tag": cand_sig.display_tag,
            "sequence_number": cand_sig.sequence_number,
            "time_diff_seconds": time_diff,
            "time_diff_display": diff_str,
            "similarity_pct": round(sim * 100, 1),
            "score": round(total_score, 1),
            "sim": round(sim, 3),
            "time_diff_s": int(time_diff),
            "seq_diff": abs(cand_sig.sequence_number - target_sig.sequence_number) if (target_sig.sequence_number is not None and cand_sig.sequence_number is not None) else None,
            "same_batch": cand.batch_id == target_image.batch_id,
        })

    candidates.sort(key=lambda x: x["score"], reverse=True)
    return candidates[:top_n]


def manually_link_pair(
    front_image: EvidenceImage,
    rear_image: EvidenceImage,
    canonical_plate: Optional[str] = None,
    target_pair: Optional[VehicleInstallationPair] = None,
) -> VehicleInstallationPair:
    """Manually links a front photo and a rear photo into a complete pair.

    Updates target_pair if provided, otherwise gets or creates a pair for the canonical plate.
    Cleans up any orphaned incomplete pairs that previously referenced either photo.
    """
    from django.db.models import Q
    from core.models import SubmissionAuditLog
    from core.matcher.order_matcher import match_pair_to_order

    plate = canonical_plate or rear_image.detected_plate or front_image.detected_plate or "MANUAL_LINK"
    pair_facility, pair_operator, pair_email = _resolve_images_ownership([front_image, rear_image])

    if target_pair:
        pair = target_pair
        if canonical_plate:
            pair.registration_number_detected = canonical_plate
    else:
        pair, _ = VehicleInstallationPair.objects.get_or_create(
            registration_number_detected=plate,
            facility_code=pair_facility,
            defaults={
                "verification_status": VehicleInstallationPair.VerificationStatus.CONFLICT,
                "operator": pair_operator,
                "account_email": pair_email,
            },
        )
    if pair_facility and pair.facility_code != pair_facility:
        pair.facility_code = pair_facility
    if pair_operator and not pair.operator_id:
        pair.operator = pair_operator
    if pair_email and not pair.account_email:
        pair.account_email = pair_email

    # Clean up other incomplete pairs that previously held either image
    VehicleInstallationPair.objects.filter(is_complete=False).filter(
        Q(front_image=front_image) | Q(rear_image=rear_image) | Q(front_image=rear_image) | Q(rear_image=front_image)
    ).exclude(id=pair.id).delete()

    pair.front_image = front_image
    pair.rear_image = rear_image
    pair.is_complete = True
    pair.verification_status = VehicleInstallationPair.VerificationStatus.CONFLICT

    # Match order (will transition to PENDING_REVIEW if unassigned order is linked, or remain CONFLICT)
    match_pair_to_order(pair)
    pair.save()

    front_image.status = EvidenceImage.Status.MATCHED
    rear_image.status = EvidenceImage.Status.MATCHED
    front_image.save(update_fields=["status"])
    rear_image.save(update_fields=["status"])

    SubmissionAuditLog.objects.create(
        pair=pair,
        action=SubmissionAuditLog.Action.OPERATOR_OVERRIDE,
        result=SubmissionAuditLog.ResultStatus.SUCCESS,
        message=f"Operator manually linked Front [{front_image.id.hex[:6]}] + Rear [{rear_image.id.hex[:6]}]",
    )

    return pair


link_pair_manually = manually_link_pair


@transaction.atomic
def run_association(batch_id: Optional[str] = None) -> AssociationSummary:
    """Runs full pairwise association:

    1. Batch-level U-Turn & timestamp sequence alignment (for front/rear folders).
    2. Plate-driven grouping for remaining unassociated photos.
    3. Residual unassociated photo sweep to register incomplete pairs for any orphan photos.
    """
    from core.models import IngestionBatch, InstallationOrder
    from core.matcher.order_matcher import _active_registry, match_pair_to_order
    from core.matcher.prior_guided import get_active_orders_cache
    from django.db.models import Q

    summary = AssociationSummary()
    already_paired = set()
    for f_id, r_id in VehicleInstallationPair.all_accounts.filter(
        is_deleted=False,
        verification_status__in=(
            VehicleInstallationPair.VerificationStatus.SUBMITTED,
            VehicleInstallationPair.VerificationStatus.APPROVED,
        ),
    ).values_list("front_image_id", "rear_image_id"):
        if f_id:
            already_paired.add(f_id)
        if r_id:
            already_paired.add(r_id)

    # Cache active orders per (account_email, facility_code) scope so multi-bond batches
    # match against their own facility's pending orders without N+1 queries.
    order_ctx_cache: Dict[Tuple[str, str], Tuple[List[Dict], List, Dict[int, InstallationOrder]]] = {}

    def _get_scoped_order_context(acc_email: str, fac_code: str) -> Tuple[List[Dict], List, Dict[int, InstallationOrder]]:
        key = ((acc_email or "").strip().lower(), (fac_code or "").strip().upper())
        if key not in order_ctx_cache:
            scoped_active = get_active_orders_cache(account_email=key[0] or None, facility_code=key[1] or None)
            scoped_reg = _active_registry(account_email=key[0] or None, facility_code=key[1] or None)
            o_ids = [r[0] for r in scoped_reg] if scoped_reg else []
            scoped_map = {o.id: o for o in InstallationOrder.objects.filter(id__in=o_ids)} if o_ids else {}
            order_ctx_cache[key] = (scoped_active, scoped_reg, scoped_map)
        return order_ctx_cache[key]

    # Pass 1: U-Turn & Sequence Association across batches
    if batch_id:
        batches = list(IngestionBatch.objects.select_related("operator").filter(batch_id=batch_id))
    else:
        batches = list(IngestionBatch.objects.select_related("operator").all())

    for batch in batches:
        b_fac, _, b_acc = _resolve_images_ownership([], batch=batch)
        active_orders, registry, order_map = _get_scoped_order_context(b_acc, b_fac)
        paired_in_batch = _associate_batch_sequences(
            batch, summary, active_orders=active_orders, registry=registry, order_map=order_map
        )
        already_paired.update(paired_in_batch)

    # Pass 2: Plate-driven grouping for remaining photos with detected plates
    excluded_status = {EvidenceImage.Status.SUBMITTED, EvidenceImage.Status.DUPLICATE_SKIPPED}
    qs = (
        EvidenceImage.objects.select_related("batch", "batch__operator")
        .exclude(status__in=excluded_status)
        .exclude(id__in=already_paired)
        .exclude(detected_plate="")
    )
    if batch_id:
        qs = qs.filter(batch__batch_id=batch_id)

    groups: Dict[Tuple[str, str], List[EvidenceImage]] = defaultdict(list)
    for image in qs.order_by("ingested_at"):
        img_fac, _, _ = _resolve_images_ownership([image])
        groups[(image.detected_plate, img_fac)].append(image)

    for (plate, _grp_fac), images in groups.items():
        g_fac, _, g_acc = _resolve_images_ownership(images)
        active_orders, registry, order_map = _get_scoped_order_context(g_acc, g_fac)
        pair = _resolve_group(
            plate, images, active_orders=active_orders, registry=registry, order_map=order_map
        )
        summary.groups_processed += 1
        for img in images:
            already_paired.add(img.id)

        if pair.verification_status == VehicleInstallationPair.VerificationStatus.CONFLICT:
            summary.conflicts += 1
        elif pair.is_complete:
            summary.complete_pairs += 1
        else:
            summary.incomplete += 1
            missing_side = "REAR" if pair.front_image and not pair.rear_image else "FRONT"
            present_img = pair.front_image or pair.rear_image
            fname = os.path.basename(present_img.original_source_path or present_img.vault_file) if present_img else "unknown"
            summary.missing_photos.append({
                "image": present_img,
                "orientation": present_img.orientation if present_img else "UNKNOWN",
                "missing": missing_side,
                "filename": fname,
                "batch": present_img.batch.batch_id if present_img and present_img.batch else "",
            })

        summary.details.append(f"{plate}: {pair.verification_status} (images={len(images)})")

    # Pass 3: Residual unassociated photo sweep (ensures NO photo is left without a pair record)
    residual_qs = (
        EvidenceImage.objects.select_related("batch", "batch__operator")
        .exclude(status__in=excluded_status)
        .exclude(id__in=already_paired)
    )
    if batch_id:
        residual_qs = residual_qs.filter(batch__batch_id=batch_id)

    for res_img in residual_qs:
        existing_pair = VehicleInstallationPair.objects.filter(
            Q(front_image=res_img) | Q(rear_image=res_img)
        ).first()

        if not existing_pair:
            orient_tag = "FRONT" if res_img.orientation == EvidenceImage.Orientation.FRONT else ("REAR" if res_img.orientation == EvidenceImage.Orientation.REAR else "UNKNOWN")
            missing_side = "REAR" if orient_tag == "FRONT" else "FRONT"
            plate_tag = res_img.detected_plate or f"UNPAIRED-{orient_tag}-{res_img.id.hex[:6].upper()}"

            res_fac, res_op, res_email = _resolve_images_ownership([res_img])
            active_orders, registry, order_map = _get_scoped_order_context(res_email, res_fac)

            new_pair = VehicleInstallationPair.objects.create(
                registration_number_detected=plate_tag,
                front_image=res_img if orient_tag == "FRONT" else None,
                rear_image=res_img if orient_tag == "REAR" else None,
                facility_code=res_fac,
                operator=res_op,
                account_email=res_email,
                is_complete=False,
                verification_status=VehicleInstallationPair.VerificationStatus.INCOMPLETE,
                operator_note=f"Unpaired {orient_tag} photo: Missing {missing_side} partner",
            )
            res_img.status = EvidenceImage.Status.INCOMPLETE
            res_img.save(update_fields=["status"])
            match_pair_to_order(new_pair, active_orders=active_orders, registry=registry, order_map=order_map)
            summary.incomplete += 1
            fname = os.path.basename(res_img.original_source_path or res_img.vault_file)
            summary.missing_photos.append({
                "image": res_img,
                "orientation": orient_tag,
                "missing": missing_side,
                "filename": fname,
                "batch": res_img.batch.batch_id if res_img.batch else "",
            })
            summary.details.append(f"⚠️  Residual: {fname} (ID {res_img.id.hex[:6]}) has no opposite partner -> Registered as INCOMPLETE pair.")

    from core.services import app_logging
    app_logging.event(
        "MATCHER",
        "Association pass complete",
        batch=batch_id or "ALL",
        complete=summary.complete_pairs,
        incomplete=summary.incomplete,
        conflicts=summary.conflicts,
        groups=summary.groups_processed,
    )
    return summary
