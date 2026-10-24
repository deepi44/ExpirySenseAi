"""Scan endpoints: image upload+analysis (multipart), confirm/save, history."""
from __future__ import annotations

import hashlib
import io
import logging
import re
import uuid
from datetime import datetime, timezone
from pathlib import Path

import cv2
import numpy as np
from fastapi import APIRouter, File, Form, HTTPException, Query, Request, Response, UploadFile, status
from PIL import Image
from sqlalchemy import func, select
from sqlalchemy.exc import IntegrityError

from ..config import settings
from ..dependencies import CurrentUser, CurrentUserSettings, DbDep
from ..models import ActivityLog, DateCandidate, OcrEvidence, Product, ProductImage, Scan
from ..routers.products import _recompute_status
from ..schemas import AnalyzeOut, ConfirmScanIn, ScanDetailOut, ScanOut
from ..services.evidence_fusion import analyze_images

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

    arr = np.frombuffer(data, dtype=np.uint8)
    decoded = cv2.imdecode(arr, cv2.IMREAD_COLOR)
    if decoded is None:
        raise HTTPException(status_code=422,
                            detail=f"File {index + 1}: OpenCV could not decode the image.")
    return decoded, mime, width, height


def _save_uploads(db, user_id: int, files: list[UploadFile]) -> list[ProductImage]:
    max_files = settings.max_upload_files
    if not files:
        raise HTTPException(status_code=422, detail="Attach at least one image.")
    if len(files) > max_files:
        raise HTTPException(status_code=413,
                            detail=f"At most {max_files} images per product.")

    settings.upload_path.mkdir(parents=True, exist_ok=True)
    saved: list[ProductImage] = []
    for index, f in enumerate(files):
        data = f.file.read()
        _, mime, w, h = _validate_and_decode(f, data, index)
        digest = hashlib.sha256(data).hexdigest()
        ext = ALLOWED_MIME.get(mime, ".jpg")
        # random stored name: unguessable, never derived from user input (path traversal safe)
        stored = uuid.uuid4().hex + ext
        dest = settings.upload_path / stored
        tmp = dest.with_suffix(dest.suffix + ".part")
        tmp.write_bytes(data)
        tmp.replace(dest)
        img_row = ProductImage(
            user_id=user_id, stored_name=stored,
            original_name=SAFE_NAME_RE.sub("_", (f.filename or f"image{index}{ext}")[:200]),
            mime_type=mime, size_bytes=len(data), width=w, height=h, sha256=digest,
        )
        db.add(img_row)
        saved.append(img_row)
    db.commit()
    for row in saved:
        db.refresh(row)
    return saved


@router.post("/analyze", response_model=AnalyzeOut, status_code=status.HTTP_201_CREATED)
def analyze_upload(
    request: Request,
    user: CurrentUser,
    db: DbDep,
    settings_row: CurrentUserSettings,
    files: list[UploadFile] = File(...),
    reference_date: str | None = Form(default=None),
):
    """Accept 1..3 images, run the real OpenCV+EasyOCR pipeline, persist a pending scan."""
    saved_images = _save_uploads(db, user.id, files)

    ref = None
    if reference_date:
        try:
            ref = datetime.strptime(reference_date, "%Y-%m-%d").date()
        except ValueError:
            ref = None
    from datetime import date as _date
    ref = ref or _date.today()

    paths = [settings.upload_path / img.stored_name for img in saved_images]
    try:
        result = analyze_images(paths, reference_date=ref,
                                soon_days=settings_row.expiry_soon_days,
                                default_category=settings_row.default_category)
    except Exception as exc:
        logger.exception("analysis pipeline crashed")
        for img in saved_images:
            (settings.upload_path / img.stored_name).unlink(missing_ok=True)
            db.delete(img)
        db.commit()
        raise HTTPException(status_code=500,
                            detail=f"Image analysis failed: {type(exc).__name__}: {exc}") from exc

    scan = Scan(
        user_id=user.id,
        product_name=(result.product_name or "")[:200],
        category=result.category or settings_row.default_category,
        status=result.status, trust_score=result.trust_score,
        mfg_date=result.mfg_date, expiry_date=result.expiry_date,
        expiry_precision=result.expiry_precision, date_role=result.date_role,
        derived_explanation=result.derived_explanation, ambiguous=result.ambiguous,
        outcome="pending", stages=[s.as_dict() for s in result.stages],
        candidates=[c.as_dict() for c in result.candidates],
        reference_date=ref,
    )
    db.add(scan)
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
    db.add(ActivityLog(user_id=user.id, action="scan_analyze", entity_type="scan",
                       entity_id=str(scan.id),
                       detail=f"Analyzed {len(saved_images)} image(s) -> {result.status}"))
    db.commit()
    db.refresh(scan)

    return AnalyzeOut(
        scan_id=scan.id, product_name=result.product_name, category=result.category,
        category_confidence=result.category_confidence,
        category_source=result.category_source,
        product_name_confidence=result.product_name_confidence,
        batch_number=result.batch_number, extraction_score=result.extraction_score,
        brand=result.brand, brand_confidence=result.brand_confidence,
        field_extraction_breakdown=result.field_extraction_breakdown,
        status=result.status, trust_score=result.trust_score,
        mfg_date=result.mfg_date, expiry_date=result.expiry_date,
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
        reference_date=ref, ocr_engine=result.ocr_engine,
    )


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
            response.status_code = status.HTTP_200_OK
            return {"product_id": saved.id, "scan_id": scan.id, "status": saved.status,
                    "message": "This scan was already saved.", "already_saved": True}

    date_changed = (payload.expiry_date != scan.expiry_date) or (payload.mfg_date != scan.mfg_date)
    if scan.ambiguous and not date_changed and not payload.date_confirmed:
        raise HTTPException(
            status_code=409,
            detail={"message": "The extracted date was ambiguous. Edit the date or confirm it "
                               "explicitly before saving.", "requires_confirmation": True},
        )

    batch = payload.batch_number.strip()
    batch_key = hashlib.sha256(
        f"{payload.name}|{payload.expiry_date}|{payload.category}|{batch}".encode()).hexdigest()[:32]

    def _duplicate(existing: Product, message: str):
        scan.product_id = existing.id
        scan.product_name = payload.name
        scan.category = payload.category
        scan.outcome = "saved"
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
    _recompute_status(product, settings_row.expiry_soon_days)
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
    scan.outcome = "saved"
    if date_changed:
        scan.expiry_date = payload.expiry_date
        scan.mfg_date = payload.mfg_date
    db.add(ActivityLog(user_id=user.id, action="product_save_from_scan", entity_type="product",
                       entity_id=str(product.id), detail=f"Saved '{payload.name}' from scan {scan.id}"))
    db.commit()
    db.refresh(product)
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
    from ..config import settings as cfg
    for img in db.execute(select(ProductImage).where(
            ProductImage.scan_id == scan_id, ProductImage.user_id == user.id)).scalars():
        if img.product_id is not None:
            img.scan_id = None
            continue
        fp = cfg.upload_path / img.stored_name
        if fp.is_file() and len(img.stored_name) == 32 + 4:
            try:
                fp.unlink()
            except OSError:
                pass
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
    from ..config import settings as cfg
    for img in db.execute(select(ProductImage).where(ProductImage.user_id == user.id)).scalars():
        if img.scan_id is None:
            continue
        if img.product_id is not None:
            img.scan_id = None
            continue
        fp = cfg.upload_path / img.stored_name
        if fp.is_file() and len(img.stored_name) == 32 + 4:
            try:
                fp.unlink()
            except OSError:
                pass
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
            {"id": i.id, "url": f"/api/scans/images/{i.id}",
             "width": i.width, "height": i.height, "original_name": i.original_name}
            for i in imgs
        ],
    }


@router.get("/images/{image_id}")
def get_image(image_id: int, user: CurrentUser, db: DbDep):
    """Serve an uploaded image only to its owner (no raw filesystem exposure)."""
    from fastapi.responses import FileResponse

    img = db.get(ProductImage, image_id)
    if img is None or img.user_id != user.id:
        raise HTTPException(status_code=404, detail="Image not found.")
    path = settings.upload_path / img.stored_name
    if not path.is_file():
        raise HTTPException(status_code=404, detail="Image file missing.")
    if settings.upload_path.resolve() not in path.resolve().parents:
        raise HTTPException(status_code=404, detail="Image not found.")
    return FileResponse(path, media_type=img.mime_type,
                        headers={"Cache-Control": "private, max-age=3600",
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
    ref = old.reference_date or datetime.now(timezone.utc).date()
    result = analyze_images(paths, reference_date=ref, soon_days=settings_row.expiry_soon_days,
                            default_category=settings_row.default_category)

    scan = Scan(
        user_id=user.id, product_name=(result.product_name or old.product_name)[:200],
        category=result.category or old.category,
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
        product_name_confidence=result.product_name_confidence,
        batch_number=result.batch_number, extraction_score=result.extraction_score,
        brand=result.brand, brand_confidence=result.brand_confidence,
        field_extraction_breakdown=result.field_extraction_breakdown,
        status=result.status, trust_score=result.trust_score,
        mfg_date=result.mfg_date, expiry_date=result.expiry_date,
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
        reference_date=ref, ocr_engine=result.ocr_engine,
    )





