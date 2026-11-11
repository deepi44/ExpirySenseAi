"""Stage 6/7 — multi-image evidence fusion, conflict resolution, explainable pipeline.

This module orchestrates the complete analysis pipeline:
image -> quality -> preprocessing -> OCR -> date extraction -> role classification
-> cross-image fusion -> validation/conflict resolution -> trust score -> verdict.
Every stage produces a real replay entry with measured values.
"""
from __future__ import annotations

import logging
import time
from dataclasses import dataclass, field
from datetime import date, datetime, timezone
from pathlib import Path
from typing import Callable

import cv2
import numpy as np

from .date_validation import ParsedDate, clamp_expiry, parse_date_from_text
from .expiry_detection import (
    STATUS_SAFE, classify_dates, compute_status, derive_expiry, find_role_keywords,
    parse_shelf_life,
)
from .image_preprocessing import build_variants, resize_for_ocr
from .image_quality import QualityResult, assess_quality
from .ocr_service import OcrLine, ocr_service
from .product_extraction import compute_field_extraction_score, extract_product_fields
from .trust_score import MIN_TRUST_FOR_STATUS, TrustInputs, compute_trust_score

logger = logging.getLogger(__name__)

READABLE_EXTS = {".jpg", ".jpeg", ".png", ".webp"}


@dataclass
class Candidate:
    image_index: int
    raw_text: str
    parsed_date: date | None
    precision: str
    role: str
    role_confidence: float
    ambiguous: bool
    ocr_confidence: float
    source: str = "ocr"
    reason: str = ""
    bbox: list | None = None
    used: bool = False
    parsed: ParsedDate | None = None

    def as_dict(self) -> dict:
        return {
            "image_index": self.image_index,
            "raw_text": self.raw_text,
            "parsed_date": self.parsed_date.isoformat() if self.parsed_date else None,
            "precision": self.precision,
            "role": self.role,
            "role_confidence": round(self.role_confidence, 3),
            "ambiguous": self.ambiguous,
            "ocr_confidence": round(self.ocr_confidence, 3),
            "source": self.source,
            "reason": self.reason,
            "bbox": self.bbox,
            "used": self.used,
        }


@dataclass
class Stage:
    key: str
    title: str
    status: str = "ok"       # ok | warning | error
    summary: str = ""
    data: object = None

    def as_dict(self) -> dict:
        return {"key": self.key, "title": self.title, "status": self.status,
                "summary": self.summary, "data": self.data}


@dataclass
class AnalysisResult:
    status: str
    trust_score: int
    mfg_date: date | None
    expiry_date: date | None
    expiry_precision: str
    date_role: str
    derived_explanation: str
    ambiguous: bool
    explanation: str
    qualities: list[QualityResult]
    ocr_lines: list[OcrLine]
    candidates: list[Candidate]
    stages: list[Stage]
    score_breakdown: list[dict]
    reference_date: date
    ocr_engine: str
    product_name: str = ""
    category: str = "Other"
    category_confidence: float = 0.0
    category_source: str = "default"
    category_needs_confirmation: bool = False
    category_scores: dict[str, float] = field(default_factory=dict)
    category_evidence: list[str] = field(default_factory=list)
    product_name_confidence: float = 0.0
    batch_number: str = ""
    brand: str = ""
    brand_confidence: float = 0.0
    mrp: str = ""
    extraction_score: int = 0
    field_extraction_breakdown: list[dict] = field(default_factory=list)
    variants_per_image: list[list[str]] = field(default_factory=list)
    elapsed_ms: int = 0
    analysis_ok: bool = True
    error: str = ""

    def as_dict(self) -> dict:
        return {
            "status": self.status,
            "trust_score": self.trust_score,
            "product_name": self.product_name,
            "category": self.category,
            "category_confidence": round(self.category_confidence, 3),
            "category_source": self.category_source,
            "category_needs_confirmation": self.category_needs_confirmation,
            "category_scores": {k: round(v, 3) for k, v in self.category_scores.items()},
            "category_evidence": self.category_evidence,
            "product_name_confidence": round(self.product_name_confidence, 3),
            "batch_number": self.batch_number,
            "brand": self.brand,
            "brand_confidence": round(self.brand_confidence, 3),
            "mrp": self.mrp,
            "extraction_score": self.extraction_score,
            "field_extraction_breakdown": self.field_extraction_breakdown,
            "mfg_date": self.mfg_date.isoformat() if self.mfg_date else None,
            "expiry_date": self.expiry_date.isoformat() if self.expiry_date else None,
            "expiry_precision": self.expiry_precision,
            "date_role": self.date_role,
            "derived_explanation": self.derived_explanation,
            "ambiguous": self.ambiguous,
            "explanation": self.explanation,
            "quality": [q.as_dict() for q in self.qualities],
            "ocr_texts": [
                {"text": l.text, "confidence": round(l.confidence, 3), "variant": l.variant,
                 "image_index": l.image_index, "bbox": l.bbox}
                for l in self.ocr_lines
            ],
            "candidates": [c.as_dict() for c in self.candidates],
            "stages": [s.as_dict() for s in self.stages],
            "score_breakdown": self.score_breakdown,
            "reference_date": self.reference_date.isoformat(),
            "ocr_engine": self.ocr_engine,
            "elapsed_ms": self.elapsed_ms,
            "analysis_ok": self.analysis_ok,
            "error": self.error,
        }


# ----------------------------- OCR line dedup -----------------------------

def _norm(text: str) -> str:
    return " ".join(text.lower().split())


def deduplicate_lines(lines: list[OcrLine]) -> list[OcrLine]:
    """Merge identical text found by multiple preprocessing variants in the same image.

    Keeps the highest-confidence instance; duplicates cannot inflate later scoring.
    """
    merged: dict[tuple[int, str], OcrLine] = {}
    for ln in lines:
        key = (ln.image_index, _norm(ln.text))
        existing = merged.get(key)
        if existing is None:
            merged[key] = ln
        elif ln.confidence > existing.confidence:
            # keep best-confidence bbox, remember variant
            merged[key] = OcrLine(text=existing.text, confidence=ln.confidence,
                                  variant=ln.variant, image_index=ln.image_index, bbox=ln.bbox or existing.bbox)
    return list(merged.values())


def _bbox_center(bbox: list | None) -> tuple[float, float] | None:
    if not bbox:
        return None
    xs = [p[0] for p in bbox]
    ys = [p[1] for p in bbox]
    return (sum(xs) / len(xs), sum(ys) / len(ys))


def _spatial_role_lookup(line: OcrLine, all_lines: list[OcrLine], image_lines: list[OcrLine]) -> tuple[str, float, str] | None:
    """For a date fragment without a nearby keyword in its own OCR text, find the
    nearest keyword-bearing line in the SAME image by bounding-box center distance."""
    center = _bbox_center(line.bbox)
    if center is None:
        return None
    best: tuple[str, float, str] | None = None
    best_dist = 1e18
    for other in image_lines:
        if other is line or other.image_index != line.image_index:
            continue
        hits = find_role_keywords(other.text)
        if not hits:
            continue
        oc = _bbox_center(other.bbox)
        if oc is None:
            continue
        d = ((center[0] - oc[0]) ** 2 + (center[1] - oc[1]) ** 2) ** 0.5
        if d < best_dist:
            best_dist = d
            # strongest keyword on that line
            top = max(hits, key=lambda h: h.weight)
            best = (top.role, top.weight, top.keyword)
    if best is None:
        return None
    # proximity: within 120px counts as adjacent, decays to 0 at 600px
    prox = max(0.0, 1.0 - best_dist / 600.0)
    if prox <= 0.05:
        return None
    role, weight, keyword = best
    return role, weight * prox, f"Nearest keyword '{keyword}' at {best_dist:.0f}px in the same image (proximity {prox:.2f})."


# ----------------------------- main pipeline -----------------------------

def analyze_images(
    paths: list[Path],
    reference_date: date,
    soon_days: int = 30,
    load_fn=None,
    default_category: str = "Other",
    images: list[np.ndarray] | None = None,
    image_meta: list[dict] | None = None,
    progress_cb: Callable[[int, str], None] | None = None,
) -> AnalysisResult:
    """Run the full verification pipeline over 1..3 images of one product.

    ``images`` may carry already-decoded, EXIF-corrected arrays from the upload
    endpoint so the same bytes are never decoded twice. ``load_fn(path)`` remains
    available for tests and re-analysis from disk. Never fabricates: any engine
    failure is recorded as a real error stage.
    """
    started = time.time()
    stages: list[Stage] = []

    def _report(pct: int, label: str) -> None:
        if progress_cb is not None:
            progress_cb(pct, label)

    _report(3, 'Loading images')
    qualities: list[QualityResult] = []
    variants_per_image: list[dict[str, np.ndarray]] = []
    scales: list[tuple[float, float]] = []
    all_lines: list[OcrLine] = []
    candidates: list[Candidate] = []
    ocr_engine = "not_run"
    ocr_error: str | None = None
    ambiguous_any = False
    derived_explanation = ""

    # --- Stage 1: image received ---
    loaded: list[np.ndarray] = []
    load_errors: list[str] = []
    file_meta = list(image_meta or [])
    if images is not None:
        loaded = list(images)
        if not file_meta:
            file_meta = [
                {"index": i, "name": p.name, "width": int(img.shape[1]),
                 "height": int(img.shape[0]), "bytes": p.stat().st_size if p.exists() else 0}
                for i, (p, img) in enumerate(zip(paths, loaded))
            ]
    else:
        for i, p in enumerate(paths):
            try:
                img = (load_fn or _default_load)(p)
                loaded.append(img)
                file_meta.append({"index": i, "name": p.name, "width": int(img.shape[1]),
                                  "height": int(img.shape[0]), "bytes": p.stat().st_size})
            except Exception as exc:
                load_errors.append(f"{p.name}: {exc}")
    stage_img = Stage("image_received", "Image received",
                      "ok" if not load_errors else ("error" if not loaded else "warning"),
                      f"{len(loaded)} image(s) decoded successfully." if not load_errors
                      else "Some images failed to decode: " + "; ".join(load_errors),
                      {"files": file_meta, "errors": load_errors})
    _report(8, 'Images decoded')
    stages.append(stage_img)
    if not loaded:
        empty = _fallback_result(stages, qualities, candidates, reference_date, started, "No decodable image.")
        return empty

    # --- Stage 2: quality ---
    for img in loaded:
        try:
            qualities.append(assess_quality(img))
        except Exception as exc:
            load_errors.append(f"quality: {exc}")
    issues = [i for q in qualities for i in q.issues]
    stages.append(Stage(
        "quality_assessment", "Quality assessment", "ok" if not issues else "warning",
        "Measured quality OK." if not issues else "Measured issues: " + ", ".join(sorted(set(issues))),
        {"images": [q.as_dict() for q in qualities]},
    ))

    _report(15, 'Measured image quality')

    # --- Stage 3: preprocessing ---
    variant_names: list[list[str]] = []
    for img, q in zip(loaded, qualities):
        variants = build_variants(img, q)
        variants_per_image.append(variants)
        variant_names.append(list(variants.keys()))
        h, w = img.shape[:2]
        bh, bw = next(iter(variants.values())).shape[:2]
        scales.append((w / bw, h / bh))  # map variant coords -> original coords
    stages.append(Stage("preprocessing", "Preprocessing", "ok",
                        "Variants selected from measured quality: "
                        + "; ".join(f"image{i}: {','.join(v)}" for i, v in enumerate(variant_names)),
                        {"variants": variant_names}))

    _report(25, 'Prepared OCR variants')

    # --- Stage 4: OCR ---
    _report(30, 'Reading label text (OCR)')
    ocr_started = time.time()
    try:
        cache_before = ocr_service.cache_stats()
        all_lines, ocr_engine = ocr_service.run(variants_per_image, scales)
        cache_after = ocr_service.cache_stats()
        cache_hits = cache_after["hits"] - cache_before["hits"]
        stages.append(Stage(
            "ocr", "OCR", "ok",
            f"{ocr_engine} recognized {len(all_lines)} text regions in "
            f"{time.time() - ocr_started:.1f}s (engine loaded once and reused)."
            + (f" {cache_hits} cached pass(es) reused." if cache_hits else ""),
            {"engine": ocr_engine, "lines": len(all_lines),
             "init_seconds": ocr_service.init_seconds,
             "cache_hits": cache_hits,
             "mean_confidence": round(
                 sum(l.confidence for l in all_lines) / len(all_lines), 3) if all_lines else 0.0},
        ))
    except Exception as exc:
        ocr_error = str(exc)
        ocr_engine = "unavailable"
        stages.append(Stage("ocr", "OCR", "error",
                            f"OCR failed: {ocr_error}", {"engine": "unavailable", "error": ocr_error}))

    _report(65, 'Text recognized')

    deduped = deduplicate_lines(all_lines)

    _report(72, 'Extracting printed dates')

    # --- Stage 5: date extraction ---
    for line in deduped:
        parsed_list = parse_date_from_text(line.text)
        for pd in parsed_list:
            if pd.value is None:
                continue
            candidates.append(Candidate(
                image_index=line.image_index, raw_text=line.text, parsed_date=pd.value,
                precision=pd.precision, role="unknown", role_confidence=0.0,
                ambiguous=pd.ambiguous, ocr_confidence=line.confidence,
                reason=pd.note or f"Matched pattern {pd.pattern}.", bbox=line.bbox,
                parsed=pd,
            ))
            if pd.ambiguous:
                ambiguous_any = True
    stages.append(Stage(
        "date_extraction", "Date extraction",
        "ok" if candidates else ("error" if ocr_error else "warning"),
        f"{len(candidates)} date candidate(s) extracted."
        if candidates else ("No date text could be extracted"
                            + (" because OCR failed." if ocr_error else " from the recognized text.")),
        {"patterns_seen": sorted({c.raw_text for c in candidates})},
    ))

    _report(78, 'Classifying date roles')

    # --- Stage 6: date-role classification (text proximity + bbox proximity) ---
    lines_by_index: dict[int, list[OcrLine]] = {}
    for ln in deduped:
        lines_by_index.setdefault(ln.image_index, []).append(ln)
    for cand in candidates:
        own_lines = [l for l in lines_by_index.get(cand.image_index, []) if _norm(l.text) == _norm(cand.raw_text)]
        best_role: tuple[str, float, str] | None = None
        for line in own_lines:
            classified = classify_dates(line.text, parse_date_from_text(line.text), line.confidence)
            for cd in classified:
                if cd.parsed.value == cand.parsed_date and cd.role != "unknown":
                    if best_role is None or cd.role_confidence > best_role[1]:
                        best_role = (cd.role, cd.role_confidence, cd.reason)
        if best_role is None:
            # spatial fallback: nearest keyword line in same image
            for line in own_lines:
                spatial = _spatial_role_lookup(line, deduped, lines_by_index.get(cand.image_index, []))
                if spatial and (best_role is None or spatial[1] > best_role[1]):
                    best_role = (spatial[0], min(1.0, spatial[1] * line.confidence), spatial[2])
        if best_role:
            cand.role, cand.role_confidence, cand.reason = best_role[0], best_role[1], best_role[2]
        else:
            cand.role = "unknown"
            cand.role_confidence = round(0.15 * max(cand.ocr_confidence, 0.3), 3)
            cand.reason = "No manufacturing/expiry keyword found near this date (text or geometry)."
    role_counts: dict[str, int] = {}
    for c in candidates:
        role_counts[c.role] = role_counts.get(c.role, 0) + 1
    stages.append(Stage(
        "role_classification", "Date-role classification", "ok" if role_counts else "warning",
        "Roles assigned: " + (", ".join(f"{k}={v}" for k, v in sorted(role_counts.items())) or "none"),
        {"role_counts": role_counts,
         "assignments": [{"date": c.parsed_date.isoformat() if c.parsed_date else None,
                          "role": c.role, "confidence": round(c.role_confidence, 3),
                          "keyword_reason": c.reason} for c in candidates]},
    ))

    # --- shelf-life evidence (same text stream) ---
    shelf_hits: list[tuple[int, tuple[int, str, str], str]] = []
    for ln in deduped:
        sh = parse_shelf_life(ln.text)
        if sh:
            shelf_hits.append((ln.image_index, sh, ln.text))

    # --- choose mfg / expiry candidates ---
    mfg_cands = [c for c in candidates if c.role == "mfg" and c.parsed_date]
    exp_cands = [c for c in candidates if c.role in ("expiry", "best_before") and c.parsed_date]

    def _rank(c: Candidate) -> float:
        return 0.6 * c.role_confidence + 0.4 * c.ocr_confidence

    chosen_mfg = max(mfg_cands, key=_rank) if mfg_cands else None
    chosen_exp = max(exp_cands, key=_rank) if exp_cands else None
    role_gate = chosen_exp is not None  # explicit expiry/best-before keyword required for a gated verdict

    # fallback: only unknown-role dates exist -> record best guess but gate the verdict
    fallback_exp: Candidate | None = None
    if chosen_exp is None:
        unknown = [c for c in candidates if c.role == "unknown" and c.parsed_date]
        if unknown:
            fallback_exp = max(unknown, key=lambda c: c.ocr_confidence)

    expiry_date: date | None = None
    expiry_precision = "day"
    date_role = "unknown"
    conflict_units = 0.0
    conflict_notes: list[str] = []
    strong_conflict = False
    used_cand: Candidate | None = None
    convention_note = ""

    if chosen_exp:
        used_cand = chosen_exp
        expiry_date, convention_note = clamp_expiry(chosen_exp.parsed, chosen_exp.role)
        expiry_precision = chosen_exp.parsed.precision
        date_role = chosen_exp.role
        chosen_exp.used = True
    elif fallback_exp:
        used_cand = fallback_exp
        expiry_date, convention_note = clamp_expiry(fallback_exp.parsed, "expiry")
        expiry_precision = fallback_exp.parsed.precision
        date_role = "unknown"
        fallback_exp.used = True
        conflict_notes.append(
            "A date was found but no expiry keyword could be linked to it; "
            "the result requires user verification.")

    mfg_date: date | None = None
    if chosen_mfg:
        mfg_date, note_mfg = clamp_expiry(chosen_mfg.parsed, "mfg")
        chosen_mfg.used = True
        if note_mfg:
            convention_note = (convention_note + " " + note_mfg).strip()

    _report(84, 'Fusing evidence across photos')

    # --- Stage 7: cross-image fusion ---
    images_with_expiry = {c.image_index for c in exp_cands}
    agree_images: set[int] = set()
    if used_cand and used_cand.role in ("expiry", "best_before"):
        for c in exp_cands:
            clamped_c, _ = clamp_expiry(c.parsed, c.role)
            if clamped_c == expiry_date:
                agree_images.add(c.image_index)
    num_distinct = max(1, len(images_with_expiry))
    agreement = (len(agree_images) / len(images_with_expiry)) if images_with_expiry else 0.5
    if len(images_with_expiry) < 2:
        agreement = 0.5  # neutral when only one photo carries expiry evidence

    # deduplicated OCR evidence for scoring: date/keyword-bearing lines only
    key_lines = [l for l in deduped
                 if parse_date_from_text(l.text) or find_role_keywords(l.text)]
    score_ocr_conf = (sum(l.confidence for l in key_lines) / len(key_lines)) if key_lines else 0.0

    stages.append(Stage(
        "cross_image_fusion", "Cross-image fusion",
        "ok" if num_distinct > 1 or len(paths) == 1 else "warning",
        (f"Expiry evidence found in {len(images_with_expiry)} of {len(paths)} image(s); "
         f"agreement {agreement:.2f} on "
         f"{expiry_date.isoformat() if expiry_date else 'no date'}. "
         "Duplicate OCR text from repeated preprocessing is merged before comparison."),
        {"images_with_expiry_evidence": sorted(images_with_expiry),
         "agreeing_images": sorted(agree_images),
         "agreement": round(agreement, 3),
         "deduplicated_lines": len(deduped),
         "raw_lines": len(all_lines)},
    ))

    # --- conflict detection among independent expiry-role candidates ---
    distinct_dates: dict[date, float] = {}
    for c in exp_cands:
        if c.parsed_date is None:
            continue
        clamped, _ = clamp_expiry(c.parsed, c.role)
        if clamped is None:
            continue
        r = _rank(c)
        distinct_dates[clamped] = max(distinct_dates.get(clamped, 0.0), r)
    if len(distinct_dates) > 1:
        ranked = sorted(distinct_dates.items(), key=lambda kv: -kv[1])
        best_score = ranked[0][1]
        runner = ranked[1][1]
        if runner >= 0.85 * best_score and runner >= 0.5:
            strong_conflict = True
            conflict_units = 1.0
            conflict_notes.append(
                f"Strong conflicting expiry evidence: {[d.isoformat() for d, _ in ranked[:3]]} "
                "all well-supported. Human verification required.")
        else:
            conflict_units = 0.4
            conflict_notes.append(
                f"Weaker secondary date {[d.isoformat() for d, _ in ranked[1:3]]} noted but outranked "
                "by higher-confidence evidence.")

    # mfg/exp sanity: mfg must precede expiry; a later 'mfg' is likely misclassified
    if mfg_date and expiry_date and mfg_date > expiry_date:
        conflict_units = max(conflict_units, 0.5)
        conflict_notes.append(
            f"Manufacturing date {mfg_date.isoformat()} is AFTER expiry {expiry_date.isoformat()} — "
            "roles may be swapped; verification required.")
        strong_conflict = True

    # --- Stage 8: derived expiry (only with explicit evidence) ---
    derived = None
    if expiry_date is None and mfg_date and shelf_hits:
        _, shelf, shelf_text = shelf_hits[0]
        derived, derived_explanation = derive_expiry(mfg_date, shelf)
        expiry_date = derived
        expiry_precision = "day"
        date_role = "derived_expiry"
        convention_note = shelf_text
        if used_cand is None:
            pass
    elif expiry_date and mfg_date and shelf_hits and chosen_exp:
        # cross-check derived vs printed expiry (informational)
        _, shelf, _ = shelf_hits[0]
        predicted, _ = derive_expiry(mfg_date, shelf)
        if abs((predicted - expiry_date).days) > 60:
            conflict_units = max(conflict_units, 0.25)
            conflict_notes.append(
                f"Printed expiry {expiry_date.isoformat()} differs from MFG+shelf-life prediction "
                f"{predicted.isoformat()} by more than 60 days.")
    # --- Stage 8: validation & conflict resolution ---
    chosen_ambiguous = bool(used_cand.ambiguous) if used_cand else bool(expiry_date is None)
    validation_issues = list(conflict_notes)
    if chosen_ambiguous:
        validation_issues.append("The chosen date reading is ambiguous (DD/MM vs MM/DD); confirmation required.")
    if used_cand is None and expiry_date is None:
        validation_issues.append("No date evidence found on the label.")
    stages.append(Stage(
        "validation_conflict", "Validation & conflict resolution",
        "ok" if not validation_issues else "warning",
        "All checks passed: expiry follows manufacturing date; no strong conflicts."
        if not validation_issues else " ".join(validation_issues),
        {"mfg_date": mfg_date.isoformat() if mfg_date else None,
         "expiry_date": expiry_date.isoformat() if expiry_date else None,
         "mfg_before_expiry": (not (mfg_date and expiry_date)) or mfg_date <= expiry_date,
         "strong_conflict": strong_conflict,
         "conflict_units": round(conflict_units, 2),
         "notes": conflict_notes},
    ))

    _report(90, 'Extracting product name and category')

    # --- Stage 9: product field extraction (name/category/batch) ---
    fields = extract_product_fields(deduped, default_category=default_category)
    field_score, field_breakdown = compute_field_extraction_score(
        fields,
        has_mfg=chosen_mfg is not None,
        has_expiry=expiry_date is not None,
        expiry_valid=expiry_date is not None and not chosen_ambiguous,
    )
    stages.append(Stage(
        "field_extraction", "Product field extraction",
        "ok" if fields.product_name else "warning",
        (f"Product name {'recognized' if fields.product_name else 'not recognized'}; "
         f"category {'identified from label keywords' if fields.category_source == 'ocr_keyword' and not fields.category_needs_confirmation else ('not reliably identified (manual selection needed)' if fields.category_source == 'default' else 'ambiguous, confirmation required')}; "
         f"batch {'found' if fields.batch_number else 'not found'}. "
         f"Field extraction score {field_score}/100 (extraction confidence only, not safety)."),
        {"fields": fields.as_dict(), "score": field_score, "breakdown": field_breakdown},
    ))

    _report(94, 'Computing trust score')

    # --- Stage 10: trust score (date evidence + field extraction) ---
    quality_score = (sum(q.score for q in qualities) / len(qualities)) if qualities else 0.0
    if derived:
        role_conf = (chosen_mfg.role_confidence * 0.9) if chosen_mfg else 0.5
        has_expiry_kw = bool(shelf_hits)
        has_mfg_kw = chosen_mfg is not None
    elif used_cand:
        role_conf = used_cand.role_confidence
        has_expiry_kw = used_cand.role in ("expiry", "best_before")
        has_mfg_kw = chosen_mfg is not None
    else:
        role_conf, has_expiry_kw, has_mfg_kw = 0.0, False, chosen_mfg is not None

    t_in = TrustInputs(
        quality_score=quality_score,
        ocr_confidence=score_ocr_conf,
        role_confidence=role_conf,
        has_expiry_keyword=has_expiry_kw,
        has_mfg_keyword=has_mfg_kw,
        date_valid=expiry_date is not None,
        date_reasonable=bool(expiry_date and 1990 <= expiry_date.year <= reference_date.year + 30),
        distinct_image_agreement=agreement,
        num_distinct_images=num_distinct,
        conflict_penalty_units=conflict_units,
        derived=derived is not None,
        derived_supported=bool(derived and chosen_mfg and shelf_hits),
        ambiguous=chosen_ambiguous,
    )
    trust = compute_trust_score(t_in)
    combined_trust = max(0, min(100, int(round(0.70 * trust.score + 0.30 * field_score))))
    stages.append(Stage(
        "trust_score", "Trust score", "ok" if combined_trust >= MIN_TRUST_FOR_STATUS else "warning",
        f"Trust score {combined_trust}/100 (date evidence {trust.score}/100, "
        f"field extraction {field_score}/100). "
        f"{'Meets' if combined_trust >= MIN_TRUST_FOR_STATUS else 'Below'} the "
        f"{MIN_TRUST_FOR_STATUS}-point verification threshold. "
        "Score = extraction/verification confidence, NOT product safety.",
        {"score": combined_trust, "date_evidence_score": trust.score,
         "field_extraction_score": field_score, "breakdown": trust.breakdown,
         "field_breakdown": field_breakdown, "threshold": MIN_TRUST_FOR_STATUS},
    ))

    _report(97, 'Finalizing verdict')

    # --- Stage 11: final verdict ---
    gate_ok = role_gate or derived is not None
    status = compute_status(
        expiry_date, reference_date, soon_days,
        ambiguous=chosen_ambiguous or not gate_ok or strong_conflict,
        trust_score=combined_trust, min_trust=MIN_TRUST_FOR_STATUS,
    )
    if expiry_date is None:
        status = "VERIFICATION_REQUIRED"

    explanation = _build_explanation(
        status, expiry_date, mfg_date, combined_trust, chosen_ambiguous or not gate_ok,
        conflict_notes, convention_note, derived_explanation, ocr_error, used_cand,
    )
    stages.append(Stage(
        "final_verdict", "Final verdict", "ok" if status != "VERIFICATION_REQUIRED" else "warning",
        f"{status} (reference date {reference_date.isoformat()}, "
        f"expiring-soon threshold {soon_days} days).",
        {"status": status, "trust_score": combined_trust, "reference_date": reference_date.isoformat(),
         "expiry_date": expiry_date.isoformat() if expiry_date else None,
         "disclaimer": "Status derives from label evidence and extraction confidence only; "
                       "it is not a guarantee of product safety."},
    ))

    return AnalysisResult(
        status=status, trust_score=combined_trust, mfg_date=mfg_date, expiry_date=expiry_date,
        expiry_precision=expiry_precision, date_role=date_role,
        derived_explanation=derived_explanation,
        ambiguous=chosen_ambiguous, explanation=explanation,
        qualities=qualities, ocr_lines=deduped, candidates=candidates, stages=stages,
        score_breakdown=trust.breakdown, reference_date=reference_date,
        ocr_engine=ocr_engine, product_name=fields.product_name,
        category=fields.category, category_confidence=fields.category_confidence,
        category_source=fields.category_source,
        category_needs_confirmation=fields.category_needs_confirmation,
        category_scores=fields.category_scores,
        category_evidence=fields.category_evidence,
        product_name_confidence=fields.name_confidence,
        batch_number=fields.batch_number,
        brand=fields.brand, brand_confidence=fields.brand_confidence,
        mrp=fields.mrp,
        extraction_score=field_score,
        field_extraction_breakdown=field_breakdown,
        variants_per_image=variant_names,
        elapsed_ms=int((time.time() - started) * 1000),
    )


def _default_load(path: Path) -> np.ndarray:
    img = cv2.imread(str(path), cv2.IMREAD_COLOR)
    if img is None:
        raise ValueError("OpenCV could not decode the file")
    return img


def _fallback_result(stages, qualities, candidates, reference_date, started, msg) -> AnalysisResult:
    return AnalysisResult(
        status="VERIFICATION_REQUIRED", trust_score=0, mfg_date=None, expiry_date=None,
        expiry_precision="day", date_role="unknown", derived_explanation="",
        ambiguous=True, explanation=msg, qualities=qualities, ocr_lines=[],
        candidates=candidates, stages=stages, score_breakdown=[],
        reference_date=reference_date, ocr_engine="not_run",
        elapsed_ms=int((time.time() - started) * 1000),
    )


def _build_explanation(status, expiry_date, mfg_date, score, needs_verification,
                       conflict_notes, convention_note, derived_explanation,
                       ocr_error, used_cand) -> str:
    parts: list[str] = []
    if ocr_error:
        parts.append(f"OCR could not run ({ocr_error}); no text was extracted, "
                     "so the result needs manual entry.")
    if expiry_date:
        src = "derived from MFG + shelf life" if derived_explanation else "read from the label"
        role_info = (f" (role: {used_cand.role}, OCR confidence {used_cand.ocr_confidence:.2f})"
                     if used_cand and used_cand.role != "unknown" else " (role not confirmed by keyword)")
        parts.append(f"Expiry {expiry_date.isoformat()} {src}{role_info}")
    else:
        parts.append("No expiry date could be determined from the label.")
    if mfg_date:
        parts.append(f"Manufacturing date {mfg_date.isoformat()}.")
    if convention_note:
        parts.append(convention_note)
    if derived_explanation:
        parts.append(derived_explanation)
    for n in conflict_notes:
        parts.append(n)
    parts.append(f"Trust score {score}/100.")
    if status == "VERIFICATION_REQUIRED":
        parts.append("Please confirm or correct the detected dates before saving.")
    elif status == "EXPIRED":
        parts.append("The reference date is past the detected expiry date.")
    elif status == "EXPIRING_SOON":
        parts.append("Expiry falls within the configured expiring-soon threshold.")
    else:
        parts.append("Expiry is beyond the expiring-soon threshold at the reference date.")
    return " ".join(p for p in parts if p)






