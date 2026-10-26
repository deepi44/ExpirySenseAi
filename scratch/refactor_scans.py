import re
from pathlib import Path

scans_path = Path("backend/routers/scans.py")
content = scans_path.read_text(encoding="utf-8")

# 1. Define constants
constants_code = """MIME_JPEG = "image/jpeg"
EXT_WEBP = ".webp"
SCAN_NOT_FOUND = "Scan not found."
IMAGE_NOT_FOUND = "Image not found."

ALLOWED_MIME = {MIME_JPEG: ".jpg", "image/png": ".png", "image/webp": EXT_WEBP}
ALLOWED_MAGIC = {
    b"\\xff\\xd8\\xff": ".jpg",
    b"\\x89PNG\\r\\n\\x1a\\n": ".png",
    b"RIFF": EXT_WEBP,  # verified further below
}"""

content = re.sub(
    r'ALLOWED_MIME = \{"image/jpeg": "\.jpg", "image/png": "\.png", "image/webp": "\.webp"\}\s*'
    r'ALLOWED_MAGIC = \{\s*'
    r'b"\\xff\\xd8\\xff": "\.jpg",\s*'
    r'b"\\x89PNG\\r\\n\\x1a\\n": "\.png",\s*'
    r'b"RIFF": "\.webp",\s*# verified further below\s*'
    r'\}',
    constants_code,
    content
)

# 2. Refactor _validate_and_decode and extract helpers
old_validate = '''def _validate_and_decode(file: UploadFile, data: bytes, index: int) -> tuple[np.ndarray, str, int, int]:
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
    return decoded, mime, width, height'''

new_validate = '''def _check_image_signature(data: bytes) -> bool:
    """Validate file magic bytes against allowed image formats."""
    head = data[:12]
    for magic, ext in ALLOWED_MAGIC.items():
        if head.startswith(magic):
            return head[8:12] == b"WEBP" if ext == EXT_WEBP else True
    return False


def _decode_image_to_bgr(img: Image.Image) -> np.ndarray:
    """Convert PIL image to BGR numpy array with orientation preserved."""
    if img.mode not in ("RGB", "L"):
        img = img.convert("RGB")
    raw = np.array(img)
    if raw.ndim == 2:
        return cv2.cvtColor(raw, cv2.COLOR_GRAY2BGR)
    return cv2.cvtColor(raw, cv2.COLOR_RGB2BGR)


def _load_and_check_image(data: bytes, index: int) -> Image.Image:
    """Load image from bytes and verify structural integrity."""
    try:
        probe = Image.open(io.BytesIO(data))
        probe.verify()
        img = Image.open(io.BytesIO(data))
        img = ImageOps.exif_transpose(img)
        img.load()
        return img
    except Exception as exc:
        raise HTTPException(
            status_code=422,
            detail=f"File {index + 1}: not a decodable image ({exc}).",
        ) from exc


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

    if not _check_image_signature(data):
        raise HTTPException(status_code=422,
                            detail=f"File {index + 1}: content does not match an image signature.")

    img = _load_and_check_image(data, index)
    width, height = img.size
    if width < 32 or height < 32:
        raise HTTPException(status_code=422,
                            detail=f"File {index + 1}: image is too small ({width}x{height}).")
    if width * height > settings.max_image_pixels:
        raise HTTPException(status_code=422,
                            detail=f"File {index + 1}: image has too many pixels "
                                   f"({width * height} > {settings.max_image_pixels}).")

    decoded = _decode_image_to_bgr(img)
    return decoded, mime, width, height'''

content = content.replace(old_validate.replace("\r\n", "\n"), new_validate)
content = content.replace(old_validate, new_validate)

# 3. Replace processed_mime = "image/jpeg"
content = content.replace('processed_mime = "image/jpeg"', 'processed_mime = MIME_JPEG')

# 4. Refactor _run_scan_job and extract helpers
old_run_scan_job = '''def _run_scan_job(job_id: int) -> None:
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
            db.close()'''

new_run_scan_job = '''def _load_job_images(db, job: ScanJob) -> tuple[list[ProductImage], list[np.ndarray], list[dict]]:
    """Query and decode images for a background scan job."""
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
    return images, decoded, metas


def _ensure_job_user_and_settings(db, user_id: int) -> tuple[User, UserSettings]:
    """Retrieve user and user settings, initializing default settings if missing."""
    user = db.get(User, user_id)
    if user is None:
        raise RuntimeError("Account no longer exists.")
    settings_row = db.get(UserSettings, user_id)
    if settings_row is None:
        settings_row = UserSettings(user_id=user_id)
        db.add(settings_row)
        db.commit()
        db.refresh(settings_row)
    return user, settings_row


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

            _user, settings_row = _ensure_job_user_and_settings(db, job.user_id)
            images, decoded, metas = _load_job_images(db, job)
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
            db.close()'''

content = content.replace(old_run_scan_job.replace("\r\n", "\n"), new_run_scan_job)
content = content.replace(old_run_scan_job, new_run_scan_job)

# 5. Refactor confirm_scan
old_confirm_scan = '''@router.post("/{scan_id}/confirm", status_code=status.HTTP_201_CREATED)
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
            db.commit()
            db.refresh(saved)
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
            "status": product.status, "message": "Product saved.", "already_saved": False}'''

new_confirm_scan = '''def _update_saved_scan_product(
    db, scan: Scan, payload: ConfirmScanIn, settings_row: CurrentUserSettings, response: Response
) -> dict | None:
    if scan.outcome != "saved" or not scan.product_id:
        return None
    saved = db.get(Product, scan.product_id)
    if saved is None or saved.user_id != scan.user_id:
        return None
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
    db.commit()
    db.refresh(saved)
    response.status_code = status.HTTP_200_OK
    return {"product_id": saved.id, "scan_id": scan.id, "status": saved.status,
            "message": "This scan was already saved.", "already_saved": True}


def _verify_confirm_ambiguities(scan: Scan, payload: ConfirmScanIn, date_changed: bool) -> None:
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


def _link_scan_duplicate(
    db, scan: Scan, existing: Product, payload: ConfirmScanIn,
    user_id: int, message: str, response: Response,
) -> dict:
    scan.product_id = existing.id
    scan.product_name = payload.name
    scan.category = payload.category
    scan.category_needs_confirmation = False
    scan.outcome = "saved"
    for img in db.execute(select(ProductImage).where(
            ProductImage.scan_id == scan.id,
            ProductImage.user_id == user_id,
            ProductImage.product_id.is_(None))).scalars():
        img.product_id = existing.id
    db.commit()
    response.status_code = status.HTTP_200_OK
    return {"product_id": existing.id, "scan_id": scan.id, "status": existing.status,
            "message": message, "already_saved": True}


@router.post(
    "/{scan_id}/confirm",
    status_code=status.HTTP_201_CREATED,
    responses={
        404: {"description": "Scan not found"},
        409: {"description": "Confirmation required or duplicate conflict"},
        422: {"description": "Invalid date range"},
        500: {"description": "Internal Server Error"},
    },
)
def confirm_scan(scan_id: int, payload: ConfirmScanIn, user: CurrentUser, db: DbDep,
                 settings_row: CurrentUserSettings, response: Response):
    """User confirms/corrects the analysis and saves a product.

    Idempotent: saving the same scan twice returns the same product with HTTP 200
    (or the existing duplicate product) instead of a hard 409 error. This is what
    lets the UI auto-save safely even if the user navigates or retries.
    """
    scan = db.get(Scan, scan_id)
    if scan is None or scan.user_id != user.id:
        raise HTTPException(status_code=404, detail=SCAN_NOT_FOUND)
    if payload.mfg_date and payload.expiry_date and payload.mfg_date > payload.expiry_date:
        raise HTTPException(status_code=422, detail="Manufacturing date cannot be after the expiry date.")

    already_saved_res = _update_saved_scan_product(db, scan, payload, settings_row, response)
    if already_saved_res is not None:
        return already_saved_res

    date_changed = (payload.expiry_date != scan.expiry_date) or (payload.mfg_date != scan.mfg_date)
    _verify_confirm_ambiguities(scan, payload, date_changed)

    batch = payload.batch_number.strip()
    batch_key = hashlib.sha256(
        f"{payload.name}|{payload.expiry_date}|{payload.category}|{batch}".encode()).hexdigest()[:32]

    existing = db.execute(select(Product).where(
        Product.user_id == user.id, Product.name == payload.name,
        Product.expiry_date == payload.expiry_date, Product.batch_key == batch_key,
    )).scalar_one_or_none()
    if existing:
        return _link_scan_duplicate(db, scan, existing, payload, user.id, "This product already exists in your list.", response)

    user_confirmed = date_changed or payload.date_confirmed or not scan.ambiguous
    if user_confirmed:
        date_source = "user"
    elif scan.derived_explanation:
        date_source = "derived"
    else:
        date_source = "ocr"

    product = Product(
        user_id=user.id, name=payload.name, category=payload.category,
        brand=payload.brand.strip(), batch_number=batch, notes=payload.notes.strip(),
        mfg_date=payload.mfg_date, expiry_date=payload.expiry_date,
        expiry_precision=payload.expiry_precision,
        date_role=("user" if user_confirmed else scan.date_role),
        trust_score=scan.trust_score,
        date_source=date_source,
        derived_explanation=scan.derived_explanation,
        reminder_enabled=payload.reminder_enabled, batch_key=batch_key,
        scan_count=1,
    )
    _recompute_status(product, settings_row.expiry_soon_days, local_today(getattr(settings_row, "timezone", None)))
    db.add(product)
    try:
        db.flush()
    except IntegrityError:
        db.rollback()
        scan = db.get(Scan, scan_id)
        existing = db.execute(select(Product).where(
            Product.user_id == user.id, Product.name == payload.name,
            Product.expiry_date == payload.expiry_date, Product.batch_key == batch_key,
        )).scalar_one_or_none()
        if existing and scan is not None:
            return _link_scan_duplicate(db, scan, existing, payload, user.id, "This product already exists in your list.", response)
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
            "status": product.status, "message": "Product saved.", "already_saved": False}'''

content = content.replace(old_confirm_scan.replace("\r\n", "\n"), new_confirm_scan)
content = content.replace(old_confirm_scan, new_confirm_scan)

# 6. Replace duplicated literals across rest of file
content = content.replace('raise HTTPException(status_code=404, detail="Scan not found.")', 'raise HTTPException(status_code=404, detail=SCAN_NOT_FOUND)')
content = content.replace('raise HTTPException(status_code=404, detail="Image not found.")', 'raise HTTPException(status_code=404, detail=IMAGE_NOT_FOUND)')
content = content.replace('media_type = (getattr(img, "processed_mime", "") or "image/jpeg")', 'media_type = (getattr(img, "processed_mime", "") or MIME_JPEG)')

# 7. Document responses on route decorators
content = content.replace(
    '@router.post("/analyze", response_model=AnalyzeOut, status_code=status.HTTP_201_CREATED)',
    '@router.post("/analyze", response_model=AnalyzeOut, status_code=status.HTTP_201_CREATED, responses={413: {"description": "Payload Too Large"}, 422: {"description": "Validation Error"}, 500: {"description": "Internal Server Error"}})'
)

content = content.replace(
    '@router.post("/jobs", status_code=status.HTTP_202_ACCEPTED)',
    '@router.post("/jobs", status_code=status.HTTP_202_ACCEPTED, responses={413: {"description": "Payload Too Large"}, 422: {"description": "Validation Error"}, 429: {"description": "Too Many Requests"}})'
)

content = content.replace(
    '@router.get("/jobs/{job_id}", response_model=ScanJobOut)',
    '@router.get("/jobs/{job_id}", response_model=ScanJobOut, responses={404: {"description": "Scan job not found"}})'
)

content = content.replace(
    '@router.post("/jobs/{job_id}/cancel")',
    '@router.post("/jobs/{job_id}/cancel", responses={404: {"description": "Scan job not found"}})'
)

content = content.replace(
    '@router.post("/{scan_id}/discard", status_code=status.HTTP_200_OK)',
    '@router.post("/{scan_id}/discard", status_code=status.HTTP_200_OK, responses={404: {"description": "Scan not found"}})'
)

content = content.replace(
    '@router.delete("/{scan_id}", status_code=status.HTTP_200_OK)',
    '@router.delete("/{scan_id}", status_code=status.HTTP_200_OK, responses={404: {"description": "Scan not found"}})'
)

content = content.replace(
    '@router.get("/history/{scan_id}", response_model=ScanDetailOut)',
    '@router.get("/history/{scan_id}", response_model=ScanDetailOut, responses={404: {"description": "Scan not found"}})'
)

content = content.replace(
    '@router.get("/history/{scan_id}/evidence")',
    '@router.get("/history/{scan_id}/evidence", responses={404: {"description": "Scan not found"}})'
)

content = content.replace(
    '@router.get("/images/{image_id}")',
    '@router.get("/images/{image_id}", responses={404: {"description": "Image not found"}})'
)

content = content.replace(
    '@router.post("/{scan_id}/reanalyze", response_model=AnalyzeOut)',
    '@router.post("/{scan_id}/reanalyze", response_model=AnalyzeOut, responses={404: {"description": "Scan not found"}, 409: {"description": "Conflict - no images attached"}})'
)

scans_path.write_text(content, encoding="utf-8")
print("Refactoring complete.")
