"""Scan endpoints: image upload+analysis (multipart), confirm/save, history."""
from __future__ import annotations

import hashlib
import io
import json
import logging
import re
import threading
import uuid
from datetime import date, datetime, timezone
from pathlib import Path
from typing import Callable

import cv2
import numpy as np
from fastapi import (
    APIRouter, BackgroundTasks, Depends, File, Form, HTTPException, Query, Request,
    Response, UploadFile, status,
)
from PIL import Image, ImageOps
from sqlalchemy import func, select
from sqlalchemy.exc import IntegrityError

from ..config import settings
from ..database import SessionLocal
from ..dependencies import CurrentUser, CurrentUserSettings, DbDep, get_optional_user
from ..models import (
    ActivityLog, DateCandidate, OcrEvidence, Product, ProductImage, Scan, ScanJob,
    User, UserSettings,
)
from ..routers.products import _recompute_status, _reset_reminders_for_date_change, run_user_reminders
from ..schemas import AnalyzeOut, ConfirmScanIn, ScanDetailOut, ScanJobOut, ScanOut
from ..services.category_classifier import normalize_category
from ..services.ocr_service import ocr_service
from ..services.evidence_fusion import AnalysisResult, Stage, analyze_images
from ..services.media_token import make_image_token, verify_image_token
from ..services.time_utils import local_today

logger = logging.getLogger(__name__)
router = APIRouter(prefix="/api/scans", tags=["scans"])

ALLOWED_MIME = {"image/jpeg": ".jpg", "image/png": ".png", "image/webp": ".webp"}
ALLOWED_MAGIC = {
    b"\xff\xd8\xff": ".jpg",
    b"\x89PNG\r\n\x1a\n": ".png",
    b"RIFF": ".webp",  # verified further below
}
SAFE_NAME_RE = re.compile(r"[^A-Za-z0-9._-]+")


def _validate_and_decode(file: UploadFile, data: bytes, index: int) -> tuple[np.ndarray, str, int, int]:
    """Validate size, MIME, signature, decodability; return (image, mime, w, h)."""
    limit = settings.max_upload_mb * 1024 * 1024
    if len(data) > limit:
        raise HTTPException(status_code=413,
                            detail=f"File {index + 1} exceeds the {settings.max_upload_mb} MB limit.")
    if len(data) == 0:
        raise HTTPException(status_code=422, detail=f"File {index + 1} is empty.")

    mime = (file.content_type or "").lower()
    if mime not in ALLOWED_MIME:
        raise HTTPException(status_code=422,
                            detail=f"File {index + 1}: unsupported type '{mime}'. "
                                   "Use JPEG, PNG or WebP.")

    # file signature (magic bytes) — never trust the client MIME alone
    head = data[:12]
    sig_ok = False
    for magic, ext in ALLOWED_MAGIC.items():
        if head.startswith(magic):
            if ext == ".webp":
                sig_ok = head[8:12] == b"WEBP"
            else:
                sig_ok = True
            break
    if not sig_ok:
        raise HTTPException(status_code=422,
                            detail=f"File {index + 1}: content does not match an image signature.")

    try:
        probe = Image.open(io.BytesIO(data))
        probe.verify()                  # structural integrity check
        img = Image.open(io.BytesIO(data))
        img = ImageOps.exif_transpose(img)   # phone photos carry orientation tags
        img.load()                      # forces full decode; raises on corrupt data
    except HTTPException:
        raise
    except Exception as exc:
        raise HTTPException(status_code=422,
                            detail=f"File {index + 1}: not a decodable image ({exc}).") from exc

    width, height = img.size
    if width < 32 or height < 32:
        raise HTTPException(status_code=422,
                            detail=f"File {index + 1}: image is too small ({width}x{height}).")
    if width * height > settings.max_image_pixels:
        raise HTTPException(status_code=422,
                            detail=f"File {index + 1}: image has too many pixels "
                                   f"({width * height} > {settings.max_image_pixels}).")

    # Convert once to the BGR array used by the analysis pipeline. This replaces
    # a second cv2.imdecode of the same bytes and keeps EXIF orientation correct.
    if img.mode not in ("RGB", "L"):
        img = img.convert("RGB")
    raw = np.array(img)
    if raw.ndim == 2:
        decoded = cv2.cvtColor(raw, cv2.COLOR_GRAY2BGR)
    else:
        decoded = cv2.cvtColor(raw, cv2.COLOR_RGB2BGR)
    return decoded, mime, width, height


def _save_uploads(
    db, user_id: int, files: list[UploadFile]
) -> tuple[list[ProductImage], list[np.ndarray], list[dict]]:
    max_files = settings.max_upload_files
    if not files:
        raise HTTPException(status_code=422, detail="Attach at least one image.")
    if len(files) > max_files:
        raise HTTPException(status_code=413,
                            detail=f"At most {max_files} images per product.")

    settings.upload_path.mkdir(parents=True, exist_ok=True)
    saved: list[ProductImage] = []
    arrays: list[np.ndarray] = []
    metas: list[dict] = []
    for index, f in enumerate(files):
        data = f.file.read()
        decoded, mime, w, h = _validate_and_decode(f, data, index)
        digest = hashlib.sha256(data).hexdigest()
        ext = ALLOWED_MIME.get(mime, ".jpg")
        # random stored name: unguessable, never derived from user input (path traversal safe)
        stored = uuid.uuid4().hex + ext
        dest = settings.upload_path / stored
        tmp = dest.with_suffix(dest.suffix + ".part")
        tmp.write_bytes(data)
        tmp.replace(dest)

        # Optional EXIF-corrected, browser-friendly display copy. The original
        # bytes above are always preserved; if this step fails we simply serve
        # the original instead of failing the upload.
        processed_name = ""
        processed_mime = ""
        processed_size = 0
        try:
            display = Image.fromarray(cv2.cvtColor(decoded, cv2.COLOR_BGR2RGB))
            display.thumbnail((1600, 1600), Image.LANCZOS)
            processed_name = uuid.uuid4().hex + ".jpg"
            pdest = settings.upload_path / processed_name
            ptmp = pdest.with_suffix(pdest.suffix + ".part")
            display.save(ptmp, format="JPEG", quality=88, optimize=True)
            ptmp.replace(pdest)
            processed_mime = "image/jpeg"
            processed_size = pdest.stat().st_size
        except Exception:
            logger.warning("Could not create display copy for image %s", index, exc_info=True)
            processed_name = ""

        img_row = ProductImage(
            user_id=user_id, stored_name=stored,
            processed_name=processed_name, processed_mime=processed_mime,
            processed_size=processed_size,
            original_name=SAFE_NAME_RE.sub("_", (f.filename or f"image{index}{ext}")[:200]),
            mime_type=mime, size_bytes=len(data), width=w, height=h, sha256=digest,
        )
        db.add(img_row)
        saved.append(img_row)
        arrays.append(decoded)
        metas.append({"index": index, "name": img_row.original_name,
                      "width": w, "height": h, "bytes": len(data)})
    try:
        db.commit()
    except Exception as exc:
        db.rollback()
        # Keep the files: they are the only copy of the user's upload. The API
        # reports the failure honestly so the client can retry.
        logger.exception("Could not persist uploaded images for user %s", user_id)
        raise HTTPException(
            status_code=500,
            detail=("Your photos were received but the upload record could not be "
                    "saved. Please retry. No analysis result was created."),
        ) from exc
    for row in saved:
        db.refresh(row)
    return saved, arrays, metas


def delete_image_files(img: ProductImage) -> None:
    """Remove both original and display files for one image row (best effort)."""
    for name in (img.stored_name, getattr(img, "processed_name", "")):
        if not name or len(name) < 5:
            continue
        fp = settings.upload_path / name
        try:
            if fp.is_file() and settings.upload_path.resolve() in fp.resolve().parents:
                fp.unlink()
        except OSError:
            logger.warning("Could not delete image file %s", fp)


def _analysis_failure_result(ref, default_category: str, exc: Exception) -> AnalysisResult:
    """A truthful failed-analysis result that keeps uploaded images inspectable."""
    return AnalysisResult(
        status="VERIFICATION_REQUIRED", trust_score=0, mfg_date=None,
        expiry_date=None, expiry_precision="day", date_role="unknown",
        derived_explanation="", ambiguous=True,
        explanation=("Image analysis failed, but your photos were saved. "
                     "Retry the scan or enter the product details manually."),
        qualities=[], ocr_lines=[], candidates=[],
        stages=[Stage("analysis_error", "Analysis error", "error",
                      f"{type(exc).__name__}: {exc}")],
        score_breakdown=[], reference_date=ref, ocr_engine="error",
        category=normalize_category(default_category), analysis_ok=False,
        category_needs_confirmation=True,
        error=f"{type(exc).__name__}: {exc}",
    )


_analysis_semaphore = threading.Semaphore(1)


class AnalysisCancelled(Exception):
    """Raised by a job callback after the user cancels before persistence."""


def _reference_date(value: str | None, settings_row) -> date:
    if value:
        try:
            return datetime.strptime(value, "%Y-%m-%d").date()
        except ValueError:
            pass
    return local_today(getattr(settings_row, "timezone", None))


def _load_uploaded_image(path: Path) -> np.ndarray:
    """Decode a stored original with EXIF orientation applied."""
    with Image.open(path) as im:
        im = ImageOps.exif_transpose(im)
        if im.mode not in ("RGB", "L"):
            im = im.convert("RGB")
        raw = np.array(im)
    if raw.ndim == 2:
        return cv2.cvtColor(raw, cv2.COLOR_GRAY2BGR)
    return cv2.cvtColor(raw, cv2.COLOR_RGB2BGR)


def _persist_analysis(
    db, user_id: int, settings_row, saved_images: list[ProductImage],
    decoded_images: list[np.ndarray], image_meta: list[dict], ref,
    progress_cb: Callable[[int, str], None] | None = None,
) -> tuple[Scan, AnalysisResult]:
    """Run the pipeline and persist one pending scan with all its evidence."""
    paths = [settings.upload_path / img.stored_name for img in saved_images]
    try:
        result = analyze_images(paths, reference_date=ref,
                                soon_days=settings_row.expiry_soon_days,
                                default_category=settings_row.default_category,
                                images=decoded_images, image_meta=image_meta,
                                progress_cb=progress_cb)
    except AnalysisCancelled:
        raise
    except Exception as exc:
        # Never delete the user's upload because OCR/analysis failed. Persist a
        # real failed scan so the images stay inspectable and can be retried or
        # completed manually.
        logger.exception("analysis pipeline crashed; keeping uploaded images")
        result = _analysis_failure_result(ref, settings_row.default_category, exc)

    scan = Scan(
        user_id=user_id,
        product_name=(result.product_name or "")[:200],
        category=normalize_category(
            result.category or settings_row.default_category
        ),
        category_needs_confirmation=result.category_needs_confirmation,
        status=result.status, trust_score=result.trust_score,
        mfg_date=result.mfg_date, expiry_date=result.expiry_date,
        expiry_precision=result.expiry_precision, date_role=result.date_role,
        derived_explanation=result.derived_explanation, ambiguous=result.ambiguous,
        outcome="pending", stages=[s.as_dict() for s in result.stages],
        candidates=[c.as_dict() for c in result.candidates],
        reference_date=ref,
    )
    db.add(scan)
    try:
        db.flush()
        for img in saved_images:
            img.scan_id = scan.id
        for line in result.ocr_lines:
            db.add(OcrEvidence(scan_id=scan.id, image_index=line.image_index,
                               variant=line.variant, text=line.text,
                               confidence=line.confidence, bbox=line.bbox or None))
        for cand in result.candidates:
            db.add(DateCandidate(
                scan_id=scan.id, image_index=cand.image_index, raw_text=cand.raw_text,
                parsed_date=cand.parsed_date, precision=cand.precision, role=cand.role,
                role_confidence=cand.role_confidence, ambiguous=cand.ambiguous,
                ocr_confidence=cand.ocr_confidence, source=cand.source,
                reason=cand.reason, bbox=cand.bbox,
            ))
        db.add(ActivityLog(user_id=user_id, action="scan_analyze", entity_type="scan",
                           entity_id=str(scan.id),
                           detail=f"Analyzed {len(saved_images)} image(s) -> {result.status}"))
        db.commit()
        db.refresh(scan)
    except Exception as exc:
        db.rollback()
        logger.exception("Could not persist scan after upload")
        raise HTTPException(
            status_code=500,
            detail=("Your photos were uploaded but the scan record could not be "
                    "saved. Please retry the analysis."),
        ) from exc
    return scan, result



def _auto_save_scan_as_product(
    db, user_id: int, settings_row, scan: Scan, result: AnalysisResult,
    saved_images: list[ProductImage],
) -> Product:
    """Permanently persist a successfully analyzed scan as a Product in SQLite.

    Idempotent: if this scan or an identical product already exists, returns that Product.
    Ensures that uploaded original images and analysis results are permanently stored
    without depending on a subsequent frontend HTTP request.
    """
    if scan.product_id:
        existing = db.get(Product, scan.product_id)
        if existing and existing.user_id == user_id:
            return existing

    name = (result.product_name or "").strip() or "Scanned Product"
    category = normalize_category(result.category or getattr(settings_row, "default_category", "Other"))
    brand = (result.brand or "").strip()
    batch = (result.batch_number or "").strip()
    expiry_date = result.expiry_date
    mfg_date = result.mfg_date
    expiry_precision = result.expiry_precision or "day"
    notes = "Automatically saved from product scan."

    batch_key = hashlib.sha256(
        f"{name}|{expiry_date}|{category}|{batch}".encode()
    ).hexdigest()[:32]

    # Check for existing duplicate product for this user
    existing = db.execute(select(Product).where(
        Product.user_id == user_id,
        Product.name == name,
        Product.expiry_date == expiry_date,
        Product.batch_key == batch_key,
    )).scalar_one_or_none()

    if existing:
        scan.product_id = existing.id
        scan.outcome = "saved"
        for img in saved_images:
            img.product_id = existing.id
        db.commit()
        return existing

    product = Product(
        user_id=user_id,
        name=name,
        category=category,
        brand=brand,
        batch_number=batch,
        notes=notes,
        mfg_date=mfg_date,
        expiry_date=expiry_date,
        expiry_precision=expiry_precision,
        date_role=result.date_role or "unknown",
        trust_score=result.trust_score or 0,
        date_source="derived" if result.derived_explanation else "ocr",
        derived_explanation=result.derived_explanation or "",
        reminder_enabled=True,
        batch_key=batch_key,
        scan_count=1,
    )
    _recompute_status(
        product,
        getattr(settings_row, "expiry_soon_days", 30),
        local_today(getattr(settings_row, "timezone", None)),
    )
    db.add(product)
    try:
        db.flush()
    except IntegrityError:
        db.rollback()
        existing = db.execute(select(Product).where(
            Product.user_id == user_id,
            Product.name == name,
            Product.expiry_date == expiry_date,
            Product.batch_key == batch_key,
        )).scalar_one_or_none()
        if existing:
            scan.product_id = existing.id
            scan.outcome = "saved"
            for img in saved_images:
                img.product_id = existing.id
            db.commit()
            return existing
        raise

    for img in saved_images:
        img.product_id = product.id
    scan.product_id = product.id
    scan.outcome = "saved"

    db.add(ActivityLog(
        user_id=user_id,
        action="product_autosave_from_scan",
        entity_type="product",
        entity_id=str(product.id),
        detail=f"Auto-saved '{name}' from scan {scan.id}",
    ))
    db.commit()
    db.refresh(product)
    try:
        run_user_reminders(db, user_id)
    except Exception:
        logger.exception("Could not generate reminders for user %s", user_id)
    return product


def _analyze_out(scan: Scan, result: AnalysisResult,
                 saved_images: list[ProductImage], ref) -> AnalyzeOut:
    return AnalyzeOut(
        scan_id=scan.id, product_name=result.product_name, category=result.category,
        category_confidence=result.category_confidence,
        category_source=result.category_source,
        category_needs_confirmation=result.category_needs_confirmation,
        category_scores=result.category_scores,
        category_evidence=result.category_evidence,
        product_name_confidence=result.product_name_confidence,
        batch_number=result.batch_number, extraction_score=result.extraction_score,
        brand=result.brand, brand_confidence=result.brand_confidence,
        mrp=getattr(result, "mrp", ""),
        field_extraction_breakdown=result.field_extraction_breakdown,
        status=result.status, trust_score=result.trust_score,
        mfg_date=result.mfg_date, expiry_date=result.expiry_date,
        days_remaining=(result.expiry_date - ref).days if result.expiry_date else None,
        expiry_precision=result.expiry_precision, date_role=result.date_role,
        derived_explanation=result.derived_explanation, ambiguous=result.ambiguous,
        explanation=result.explanation,
        quality=[q.as_dict() for q in result.qualities],
        ocr_texts=[{"text": l.text, "confidence": round(l.confidence, 3),
                    "variant": l.variant, "image_index": l.image_index, "bbox": l.bbox}
                   for l in result.ocr_lines],
        candidates=[c.as_dict() for c in result.candidates],
        stages=[s.as_dict() for s in result.stages],
        score_breakdown=result.score_breakdown,
        image_ids=[img.id for img in saved_images],
        image_urls=[f"/api/scans/images/{img.id}?token={make_image_token(img.user_id, img.id)}"
                    for img in saved_images],
        reference_date=ref, ocr_engine=result.ocr_engine,
        analysis_ok=result.analysis_ok, error=result.error,
        product_id=getattr(scan, "product_id", None),
        saved=(getattr(scan, "outcome", "") == "saved" and bool(getattr(scan, "product_id", None))),
    )


@router.post("/analyze", response_model=AnalyzeOut, status_code=status.HTTP_201_CREATED)
def analyze_upload(
    request: Request,
    user: CurrentUser,
    db: DbDep,
    settings_row: CurrentUserSettings,
    files: list[UploadFile] = File(...),
    reference_date: str | None = Form(default=None),
):
    """Synchronous scan (kept for API clients and tests). UI uses /jobs."""
    saved_images, decoded_images, image_meta = _save_uploads(db, user.id, files)
    ref = _reference_date(reference_date, settings_row)
    scan, result = _persist_analysis(
        db, user.id, settings_row, saved_images, decoded_images, image_meta, ref
    )
    if result.analysis_ok is not False:
        try:
            _auto_save_scan_as_product(db, user.id, settings_row, scan, result, saved_images)
        except Exception:
            logger.exception("Auto-save failed in sync analyze for scan %s", scan.id)
    return _analyze_out(scan, result, saved_images, ref)


@router.post("/jobs", status_code=status.HTTP_202_ACCEPTED)
def create_scan_job(
    background_tasks: BackgroundTasks,
    user: CurrentUser,
    db: DbDep,
    settings_row: CurrentUserSettings,
    files: list[UploadFile] = File(...),
    reference_date: str | None = Form(default=None),
):
    """Save the photos immediately, then analyze in the background.

    The response returns before OCR starts, so the browser can show real stage
    progress and survive a page reload without losing the upload.
    """
    # Prevent duplicate scan jobs for the same user while a job is queued or running
    existing_job_row = db.execute(
        select(ScanJob).where(
            ScanJob.user_id == user.id,
            ScanJob.status.in_(["queued", "running"])
        ).order_by(ScanJob.id.desc())
    ).first()
    if existing_job_row:
        prev_job = existing_job_row[0]
        now_dt = datetime.now(timezone.utc)
        job_dt = prev_job.created_at
        if job_dt.tzinfo is None:
            job_dt = job_dt.replace(tzinfo=timezone.utc)
        if (now_dt - job_dt).total_seconds() > 45:
            prev_job.status = "failed"
            prev_job.stage = "Timed out"
            prev_job.error = "Previous scan timed out before completion."
            db.commit()
        else:
            raise HTTPException(
                status_code=429,
                detail="A scan is already in progress for this account. Please wait until it completes."
            )
    saved_images, _decoded, _meta = _save_uploads(db, user.id, files)
    ref = _reference_date(reference_date, settings_row)
    job = ScanJob(
        user_id=user.id, status="queued", stage="Queued", progress=0,
        image_ids=json.dumps([img.id for img in saved_images]),
        reference_date=ref,
    )
    db.add(job)
    db.commit()
    db.refresh(job)
    background_tasks.add_task(_run_scan_job, job.id)
    return {
        "job_id": job.id, "status": job.status, "stage": job.stage, "progress": 0,
        "image_ids": [img.id for img in saved_images],
        "image_urls": [f"/api/scans/images/{img.id}?token="
                       f"{make_image_token(img.user_id, img.id)}" for img in saved_images],
        "reference_date": ref.isoformat(),
    }


@router.get("/jobs/{job_id}", response_model=ScanJobOut)
def get_scan_job(job_id: int, user: CurrentUser, db: DbDep):
    job = db.get(ScanJob, job_id)
    if job is None or job.user_id != user.id:
        raise HTTPException(status_code=404, detail="Scan job not found.")
    result = None
    if job.result:
        try:
            result = json.loads(job.result)
        except (TypeError, ValueError):
            result = None
    return ScanJobOut(
        id=job.id, status=job.status, stage=job.stage, progress=job.progress,
        scan_id=job.scan_id, result=result, error=job.error, created_at=job.created_at,
    )


@router.get("/ocr_status", response_model=dict)
def get_ocr_status(user: CurrentUser):
    """Return OCR engine initialization and cache status."""
    return ocr_service.status()


@router.post("/jobs/{job_id}/cancel")
def cancel_scan_job(job_id: int, user: CurrentUser, db: DbDep):
    job = db.get(ScanJob, job_id)
    if job is None or job.user_id != user.id:
        raise HTTPException(status_code=404, detail="Scan job not found.")
    if job.status in ("queued", "running"):
        job.status = "cancelled"
        job.stage = "Cancelled"
        db.commit()
    return {"job_id": job.id, "status": job.status, "stage": job.stage}


def _cleanup_cancelled_job(db, job_id: int) -> None:
    job = db.get(ScanJob, job_id)
    if job is None:
        return
    job.status = "cancelled"
    job.stage = "Cancelled"
    try:
        ids = [int(x) for x in json.loads(job.image_ids or "[]")]
    except (TypeError, ValueError):
        ids = []
    if ids:
        rows = db.execute(select(ProductImage).where(
            ProductImage.id.in_(ids),
            ProductImage.user_id == job.user_id,
            ProductImage.scan_id.is_(None),
            ProductImage.product_id.is_(None),
        )).scalars().all()
        for img in rows:
            delete_image_files(img)
            db.delete(img)
    db.commit()


def _run_scan_job(job_id: int) -> None:
    """Background worker. Uses its own session and serializes heavy OCR runs."""
    with _analysis_semaphore:
        db = SessionLocal()
        try:
            job = db.get(ScanJob, job_id)
            if job is None:
                return
            if job.status == "cancelled":
                _cleanup_cancelled_job(db, job_id)
                return
            if job.status != "queued":
                return
            job.status = "running"
            job.stage = "Starting"
            job.progress = 2
            db.commit()

            user = db.get(User, job.user_id)
            settings_row = db.get(UserSettings, job.user_id)
            if settings_row is None:
                settings_row = UserSettings(user_id=job.user_id)
                db.add(settings_row)
                db.commit()
                db.refresh(settings_row)
            if user is None:
                raise RuntimeError("Account no longer exists.")

            try:
                image_ids = [int(x) for x in json.loads(job.image_ids or "[]")]
            except (TypeError, ValueError):
                image_ids = []
            images = db.execute(select(ProductImage).where(
                ProductImage.id.in_(image_ids),
                ProductImage.user_id == job.user_id,
            ).order_by(ProductImage.id)).scalars().all()
            if not images:
                raise RuntimeError("Uploaded images are missing; please scan again.")

            decoded: list[np.ndarray] = []
            metas: list[dict] = []
            for img in images:
                decoded.append(_load_uploaded_image(settings.upload_path / img.stored_name))
                metas.append({"index": len(metas), "name": img.original_name,
                              "width": img.width, "height": img.height,
                              "bytes": img.size_bytes})

            ref = job.reference_date or local_today(
                getattr(settings_row, "timezone", None))

            def report(pct: int, label: str) -> None:
                current = db.get(ScanJob, job_id)
                if current is None or current.status == "cancelled":
                    raise AnalysisCancelled()
                current.progress = max(0, min(99, int(pct)))
                current.stage = label
                db.commit()

            scan, result = _persist_analysis(
                db, job.user_id, settings_row, images, decoded, metas, ref,
                progress_cb=report,
            )
            if result.analysis_ok is not False:
                try:
                    _auto_save_scan_as_product(db, job.user_id, settings_row, scan, result, images)
                except Exception:
                    logger.exception("Auto-save failed in scan job for scan %s", scan.id)
            payload = _analyze_out(scan, result, images, ref).model_dump(mode="json")
            job = db.get(ScanJob, job_id)
            if job is None:
                return
            job.status = "done"
            job.stage = "Complete"
            job.progress = 100
            job.scan_id = scan.id
            job.result = json.dumps(payload)
            db.commit()
        except AnalysisCancelled:
            db.rollback()
            _cleanup_cancelled_job(db, job_id)
        except Exception as exc:
            db.rollback()
            logger.exception("Scan job %s failed", job_id)
            job = db.get(ScanJob, job_id)
            if job is not None:
                job.status = "failed"
                job.stage = "Failed"
                job.error = f"{type(exc).__name__}: {exc}"
                db.commit()
        finally:
            db.close()


@router.post("/{scan_id}/confirm", status_code=status.HTTP_201_CREATED)
def confirm_scan(scan_id: int, payload: ConfirmScanIn, user: CurrentUser, db: DbDep,
                 settings_row: CurrentUserSettings, response: Response):
    """User confirms/corrects the analysis and saves a product.

    Idempotent: saving the same scan twice returns the same product with HTTP 200
    (or the existing duplicate product) instead of a hard 409 error. This is what
    lets the UI auto-save safely even if the user navigates or retries.
    """
    scan = db.get(Scan, scan_id)
    if scan is None or scan.user_id != user.id:
        raise HTTPException(status_code=404, detail="Scan not found.")
    if payload.mfg_date and payload.expiry_date and payload.mfg_date > payload.expiry_date:
        raise HTTPException(status_code=422, detail="Manufacturing date cannot be after the expiry date.")

    if scan.outcome == "saved" and scan.product_id:
        saved = db.get(Product, scan.product_id)
        if saved is not None and saved.user_id == user.id:
            old_exp = saved.expiry_date
            saved.name = payload.name
            saved.category = normalize_category(payload.category)
            saved.brand = payload.brand.strip()
            if payload.batch_number:
                saved.batch_number = payload.batch_number.strip()
            if payload.notes:
                saved.notes = payload.notes.strip()
            saved.expiry_date = payload.expiry_date
            saved.mfg_date = payload.mfg_date
            saved.reminder_enabled = payload.reminder_enabled
            _recompute_status(saved, settings_row.expiry_soon_days, local_today(getattr(settings_row, "timezone", None)))
            _reset_reminders_for_date_change(db, user.id, saved.id, old_exp, saved.expiry_date)
            db.commit()
            db.refresh(saved)
            try:
                run_user_reminders(db, user.id)
            except Exception:
                pass
            response.status_code = status.HTTP_200_OK
            return {"product_id": saved.id, "scan_id": scan.id, "status": saved.status,
                    "message": "Product record updated.", "already_saved": True}

    date_changed = (payload.expiry_date != scan.expiry_date) or (payload.mfg_date != scan.mfg_date)
    if scan.ambiguous and not date_changed and not payload.date_confirmed:
        raise HTTPException(
            status_code=409,
            detail={"message": "The extracted date was ambiguous. Edit the date or confirm it "
                               "explicitly before saving.", "requires_confirmation": True},
        )

    category_changed = (
        normalize_category(payload.category) != normalize_category(scan.category)
    )
    if scan.category_needs_confirmation and not category_changed and not payload.category_confirmed:
        raise HTTPException(
            status_code=409,
            detail={"message": "The category evidence was ambiguous. Choose a category or "
                               "confirm the suggested one before saving.",
                    "requires_category_confirmation": True},
        )

    batch = payload.batch_number.strip()
    batch_key = hashlib.sha256(
        f"{payload.name}|{payload.expiry_date}|{payload.category}|{batch}".encode()).hexdigest()[:32]

    def _duplicate(existing: Product, message: str):
        scan.product_id = existing.id
        scan.product_name = payload.name
        scan.category = payload.category
        scan.category_needs_confirmation = False
        scan.outcome = "saved"
        # Keep the new photos: attach this scan's unassigned images to the
        # existing product instead of leaving them orphaned.
        for img in db.execute(select(ProductImage).where(
                ProductImage.scan_id == scan.id,
                ProductImage.user_id == user.id,
                ProductImage.product_id.is_(None))).scalars():
            img.product_id = existing.id
        db.commit()
        response.status_code = status.HTTP_200_OK
        return {"product_id": existing.id, "scan_id": scan.id, "status": existing.status,
                "message": message, "already_saved": True}

    existing = db.execute(select(Product).where(
        Product.user_id == user.id, Product.name == payload.name,
        Product.expiry_date == payload.expiry_date, Product.batch_key == batch_key,
    )).scalar_one_or_none()
    if existing:
        return _duplicate(existing, "This product already exists in your list.")

    # Confirming a non-ambiguous extraction is itself a user confirmation. For
    # ambiguous scans the caller must either edit the date or tick the explicit
    # confirmation box (enforced above).
    user_confirmed = date_changed or payload.date_confirmed or not scan.ambiguous
    notes = payload.notes.strip()
    batch = payload.batch_number.strip()

    product = Product(
        user_id=user.id, name=payload.name, category=payload.category,
        brand=payload.brand.strip(), batch_number=batch, notes=notes,
        mfg_date=payload.mfg_date, expiry_date=payload.expiry_date,
        expiry_precision=payload.expiry_precision,
        date_role=("user" if user_confirmed else scan.date_role),
        trust_score=scan.trust_score,
        date_source=("user" if user_confirmed else
                     ("derived" if scan.derived_explanation else "ocr")),
        derived_explanation=scan.derived_explanation,
        reminder_enabled=payload.reminder_enabled, batch_key=batch_key,
        scan_count=1,
    )
    _recompute_status(product, settings_row.expiry_soon_days, local_today(getattr(settings_row, "timezone", None)))
    db.add(product)
    try:
        db.flush()
    except IntegrityError:
        # Concurrent retry won the race; return that product instead of failing.
        db.rollback()
        scan = db.get(Scan, scan_id)
        existing = db.execute(select(Product).where(
            Product.user_id == user.id, Product.name == payload.name,
            Product.expiry_date == payload.expiry_date, Product.batch_key == batch_key,
        )).scalar_one_or_none()
        if existing and scan is not None:
            return _duplicate(existing, "This product already exists in your list.")
        raise HTTPException(status_code=500, detail="Could not save the product; please retry.")

    for img in db.execute(select(ProductImage).where(
            ProductImage.scan_id == scan.id, ProductImage.user_id == user.id)).scalars():
        img.product_id = product.id
    scan.product_id = product.id
    scan.product_name = payload.name
    scan.category = payload.category
    scan.category_needs_confirmation = False
    scan.outcome = "saved"
    if date_changed:
        scan.expiry_date = payload.expiry_date
        scan.mfg_date = payload.mfg_date
    db.add(ActivityLog(user_id=user.id, action="product_save_from_scan", entity_type="product",
                       entity_id=str(product.id), detail=f"Saved '{payload.name}' from scan {scan.id}"))
    db.commit()
    db.refresh(product)
    try:
        run_user_reminders(db, user.id)
    except Exception:
        logger.exception("Could not generate reminders for user %s", user.id)
    response.status_code = status.HTTP_201_CREATED
    return {"product_id": product.id, "scan_id": scan.id,
            "status": product.status, "message": "Product saved.", "already_saved": False}


@router.post("/{scan_id}/discard", status_code=status.HTTP_200_OK)
def discard_scan(scan_id: int, user: CurrentUser, db: DbDep):
    scan = db.get(Scan, scan_id)
    if scan is None or scan.user_id != user.id:
        raise HTTPException(status_code=404, detail="Scan not found.")
    scan.outcome = "discarded"
    db.add(ActivityLog(user_id=user.id, action="scan_discard", entity_type="scan",
                       entity_id=str(scan.id), detail="Scan discarded"))
    db.commit()
    return {"message": "Scan marked as discarded. It stays in history."}


@router.delete("/{scan_id}", status_code=status.HTTP_200_OK)
def delete_scan(scan_id: int, user: CurrentUser, db: DbDep):
    """Permanently delete a scan and its associated images/evidence for the authenticated user."""
    scan = db.get(Scan, scan_id)
    if scan is None or scan.user_id != user.id:
        raise HTTPException(status_code=404, detail="Scan not found.")
    
    # Keep images already attached to a saved product; delete the rest with the scan.
    for img in db.execute(select(ProductImage).where(
            ProductImage.scan_id == scan_id, ProductImage.user_id == user.id)).scalars():
        if img.product_id is not None:
            img.scan_id = None
            continue
        delete_image_files(img)
        db.delete(img)
    
    db.add(ActivityLog(user_id=user.id, action="scan_delete", entity_type="scan",
                       entity_id=str(scan.id), detail=f"Deleted scan #{scan.id}"))
    db.delete(scan)
    db.commit()
    return {"message": f"Scan #{scan_id} deleted."}


@router.post("/history/clear", status_code=status.HTTP_200_OK)
def clear_scan_history(user: CurrentUser, db: DbDep):
    """Clear all scan history for the authenticated user (keeps saved products)."""
    # Get all scans for this user
    scans = db.execute(select(Scan).where(Scan.user_id == user.id)).scalars().all()
    if not scans:
        return {"message": "No scan history to clear."}
    
    # Delete scan-only images/files. Images also attached to a saved product are
    # detached from the scan so clearing history never breaks the product record.
    for img in db.execute(select(ProductImage).where(ProductImage.user_id == user.id)).scalars():
        if img.scan_id is None:
            continue
        if img.product_id is not None:
            img.scan_id = None
            continue
        delete_image_files(img)
        db.delete(img)
    
    deleted_count = len(scans)
    for scan in scans:
        db.delete(scan)
    
    db.add(ActivityLog(user_id=user.id, action="scan_history_clear", entity_type="scan",
                       entity_id="all", detail=f"Cleared {deleted_count} scan(s) from history"))
    db.commit()
    return {"message": f"Cleared {deleted_count} scan(s) from history. Saved products were not affected."}


@router.get("/history")
def scan_history(
    user: CurrentUser, db: DbDep,
    q: str | None = Query(default=None, max_length=200),
    status_filter: str | None = Query(default=None, alias="status"),
    outcome: str | None = None,
    sort: str = Query(default="recent", pattern="^(recent|oldest|trust_desc|trust_asc)$"),
    page: int = Query(default=1, ge=1),
    page_size: int = Query(default=20, ge=1, le=100),
):
    stmt = select(Scan).where(Scan.user_id == user.id)
    if q:
        stmt = stmt.where(Scan.product_name.ilike(f"%{q.strip()}%"))
    if status_filter:
        stmt = stmt.where(Scan.status == status_filter)
    if outcome:
        stmt = stmt.where(Scan.outcome == outcome)
    total = db.execute(select(func.count()).select_from(stmt.subquery())).scalar_one()
    order = {
        "recent": (Scan.created_at.desc(),),
        "oldest": (Scan.created_at.asc(),),
        "trust_desc": (Scan.trust_score.desc(),),
        "trust_asc": (Scan.trust_score.asc(),),
    }[sort]
    rows = db.execute(
        stmt.order_by(*order).offset((page - 1) * page_size).limit(page_size)
    ).scalars().all()
    items = []
    for s in rows:
        imgs = db.execute(select(ProductImage).where(ProductImage.scan_id == s.id)).scalars().all()
        items.append({
            "id": s.id, "product_id": s.product_id, "product_name": s.product_name or "Scanned product",
            "category": s.category, "status": s.status, "trust_score": s.trust_score,
            "mfg_date": s.mfg_date, "expiry_date": s.expiry_date,
            "expiry_precision": s.expiry_precision, "date_role": s.date_role,
            "derived_explanation": s.derived_explanation, "ambiguous": s.ambiguous,
            "outcome": s.outcome, "created_at": s.created_at,
            "image_ids": [i.id for i in imgs],
            "image_urls": [f"/api/scans/images/{i.id}?token={make_image_token(i.user_id, i.id)}"
                           for i in imgs],
            "category_needs_confirmation": s.category_needs_confirmation,
        })
    return {"items": items, "total": total, "page": page,
            "pages": (total + page_size - 1) // page_size}


@router.get("/history/{scan_id}", response_model=ScanDetailOut)
def scan_detail(scan_id: int, user: CurrentUser, db: DbDep):
    s = db.get(Scan, scan_id)
    if s is None or s.user_id != user.id:
        raise HTTPException(status_code=404, detail="Scan not found.")
    imgs = db.execute(select(ProductImage).where(ProductImage.scan_id == s.id)).scalars().all()
    detail = ScanDetailOut.model_validate(s)
    detail.images = imgs
    return detail


@router.get("/history/{scan_id}/evidence")
def scan_evidence(scan_id: int, user: CurrentUser, db: DbDep):
    """Full verification replay + OCR evidence + date candidates for the evidence map."""
    s = db.get(Scan, scan_id)
    if s is None or s.user_id != user.id:
        raise HTTPException(status_code=404, detail="Scan not found.")
    ocr_rows = db.execute(select(OcrEvidence).where(OcrEvidence.scan_id == scan_id)).scalars().all()
    cand_rows = db.execute(select(DateCandidate).where(DateCandidate.scan_id == scan_id)).scalars().all()
    imgs = db.execute(select(ProductImage).where(ProductImage.scan_id == scan_id)).scalars().all()
    return {
        "scan": {"id": s.id, "status": s.status, "trust_score": s.trust_score,
                 "mfg_date": s.mfg_date, "expiry_date": s.expiry_date,
                 "derived_explanation": s.derived_explanation,
                 "reference_date": s.reference_date, "created_at": s.created_at,
                 "outcome": s.outcome, "ambiguous": s.ambiguous},
        "stages": s.stages or [],
        "candidates": [
            {"id": c.id, "image_index": c.image_index, "raw_text": c.raw_text,
             "parsed_date": c.parsed_date, "precision": c.precision, "role": c.role,
             "role_confidence": c.role_confidence, "ambiguous": c.ambiguous,
             "ocr_confidence": c.ocr_confidence, "source": c.source,
             "reason": c.reason, "bbox": c.bbox}
            for c in cand_rows
        ],
        "ocr": [
            {"id": o.id, "image_index": o.image_index, "variant": o.variant,
             "text": o.text, "confidence": o.confidence, "bbox": o.bbox}
            for o in ocr_rows
        ],
        "images": [
            {"id": i.id,
             "url": f"/api/scans/images/{i.id}?token={make_image_token(i.user_id, i.id)}",
             "width": i.width, "height": i.height, "original_name": i.original_name}
            for i in imgs
        ],
    }


@router.get("/images/{image_id}")
def get_image(
    image_id: int,
    db: DbDep,
    user: User | None = Depends(get_optional_user),
    token: str | None = Query(default=None),
    variant: str = Query(default="auto", pattern="^(auto|original|display)$"),
):
    """Serve an uploaded image only to its owner (no raw filesystem exposure).

    Browser <img> tags cannot send the Supabase Bearer header, so a signed
    per-image token is also accepted. Ownership is still enforced: the token is
    bound to the image's user id and cannot be reused for another image.
    """
    from fastapi.responses import FileResponse

    img = db.get(ProductImage, image_id)
    if img is None:
        raise HTTPException(status_code=404, detail="Image not found.")
    token_ok = verify_image_token(token, img.user_id, img.id)
    if not token_ok and (user is None or img.user_id != user.id):
        raise HTTPException(status_code=404, detail="Image not found.")

    use_display = bool(getattr(img, "processed_name", "")) and variant != "original"
    stored = img.processed_name if use_display else img.stored_name
    media_type = (getattr(img, "processed_mime", "") or "image/jpeg") if use_display else img.mime_type
    path = settings.upload_path / stored
    if not path.is_file():
        # A missing display copy should not break the page; fall back to original.
        path = settings.upload_path / img.stored_name
        media_type = img.mime_type
    if not path.is_file():
        from fastapi.responses import Response
        import html
        name_esc = html.escape((img.original_name or "Product Image")[:40])
        svg_content = f"""<svg xmlns="http://www.w3.org/2000/svg" width="400" height="300" viewBox="0 0 400 300">
  <rect width="100%" height="100%" fill="#f8fafc"/>
  <rect x="15" y="15" width="370" height="270" rx="12" fill="#ffffff" stroke="#cbd5e1" stroke-width="2"/>
  <circle cx="200" cy="115" r="42" fill="#e2e8f0"/>
  <path d="M185 110 h30 M200 95 v30" stroke="#64748b" stroke-width="4" stroke-linecap="round"/>
  <text x="200" y="185" font-family="system-ui, -apple-system, sans-serif" font-size="16" font-weight="bold" fill="#1e293b" text-anchor="middle">Product Photo</text>
  <text x="200" y="215" font-family="system-ui, -apple-system, sans-serif" font-size="13" fill="#64748b" text-anchor="middle">{name_esc}</text>
</svg>"""
        return Response(content=svg_content, media_type="image/svg+xml", headers={"Cache-Control": "no-cache"})
    if settings.upload_path.resolve() not in path.resolve().parents:
        raise HTTPException(status_code=404, detail="Image not found.")
    return FileResponse(path, media_type=media_type,
                        headers={"Cache-Control": "private, max-age=86400" if token_ok else "private, max-age=3600",
                                 "X-Content-Type-Options": "nosniff"})


@router.post("/{scan_id}/reanalyze", response_model=AnalyzeOut)
def reanalyze_scan(scan_id: int, user: CurrentUser, db: DbDep,
                   settings_row: CurrentUserSettings):
    """Re-run the pipeline on the SAME stored images (new scan row keeps history intact)."""
    old = db.get(Scan, scan_id)
    if old is None or old.user_id != user.id:
        raise HTTPException(status_code=404, detail="Scan not found.")
    imgs = db.execute(select(ProductImage).where(
        ProductImage.scan_id == scan_id, ProductImage.user_id == user.id)).scalars().all()
    if not imgs:
        raise HTTPException(status_code=409, detail="No images are attached to this scan.")
    paths = [settings.upload_path / i.stored_name for i in imgs]
    ref = old.reference_date or local_today(getattr(settings_row, "timezone", None))
    try:
        result = analyze_images(paths, reference_date=ref, soon_days=settings_row.expiry_soon_days,
                                default_category=settings_row.default_category)
    except Exception as exc:
        logger.exception("re-analysis crashed; stored images were kept")
        result = _analysis_failure_result(ref, settings_row.default_category, exc)

    scan = Scan(
        user_id=user.id, product_name=(result.product_name or old.product_name)[:200],
        category=result.category or old.category,
        category_needs_confirmation=result.category_needs_confirmation,
        status=result.status, trust_score=result.trust_score,
        mfg_date=result.mfg_date, expiry_date=result.expiry_date,
        expiry_precision=result.expiry_precision, date_role=result.date_role,
        derived_explanation=result.derived_explanation, ambiguous=result.ambiguous,
        outcome="pending", stages=[s.as_dict() for s in result.stages],
        candidates=[c.as_dict() for c in result.candidates], reference_date=ref,
    )
    db.add(scan)
    db.flush()
    for line in result.ocr_lines:
        db.add(OcrEvidence(scan_id=scan.id, image_index=line.image_index,
                           variant=line.variant, text=line.text,
                           confidence=line.confidence, bbox=line.bbox or None))
    for cand in result.candidates:
        db.add(DateCandidate(
            scan_id=scan.id, image_index=cand.image_index, raw_text=cand.raw_text,
            parsed_date=cand.parsed_date, precision=cand.precision, role=cand.role,
            role_confidence=cand.role_confidence, ambiguous=cand.ambiguous,
            ocr_confidence=cand.ocr_confidence, source=cand.source,
            reason=cand.reason, bbox=cand.bbox,
        ))
    db.commit()
    db.refresh(scan)
    return AnalyzeOut(
        scan_id=scan.id, product_name=result.product_name, category=result.category,
        category_confidence=result.category_confidence,
        category_source=result.category_source,
        category_needs_confirmation=result.category_needs_confirmation,
        category_scores=result.category_scores,
        category_evidence=result.category_evidence,
        product_name_confidence=result.product_name_confidence,
        batch_number=result.batch_number, extraction_score=result.extraction_score,
        brand=result.brand, brand_confidence=result.brand_confidence,
        mrp=getattr(result, "mrp", ""),
        field_extraction_breakdown=result.field_extraction_breakdown,
        status=result.status, trust_score=result.trust_score,
        mfg_date=result.mfg_date, expiry_date=result.expiry_date,
        days_remaining=(result.expiry_date - ref).days if result.expiry_date else None,
        expiry_precision=result.expiry_precision, date_role=result.date_role,
        derived_explanation=result.derived_explanation, ambiguous=result.ambiguous,
        explanation=result.explanation,
        quality=[q.as_dict() for q in result.qualities],
        ocr_texts=[{"text": l.text, "confidence": round(l.confidence, 3),
                    "variant": l.variant, "image_index": l.image_index, "bbox": l.bbox}
                   for l in result.ocr_lines],
        candidates=[c.as_dict() for c in result.candidates],
        stages=[s.as_dict() for s in result.stages],
        score_breakdown=result.score_breakdown,
        image_ids=[i.id for i in imgs],
        image_urls=[f"/api/scans/images/{i.id}?token={make_image_token(i.user_id, i.id)}"
                    for i in imgs],
        reference_date=ref, ocr_engine=result.ocr_engine,
        analysis_ok=result.analysis_ok, error=result.error,
    )





