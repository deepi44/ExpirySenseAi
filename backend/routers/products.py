"""Products CRUD + dashboard aggregation. Per-user ownership enforced on every query."""
from __future__ import annotations

import hashlib
import logging
from datetime import date, datetime, timezone

from fastapi import APIRouter, HTTPException, Query, status
from sqlalchemy import func, select
from sqlalchemy.orm import selectinload

from ..dependencies import CurrentUser, CurrentUserSettings, DbDep
from ..models import ActivityLog, Notification, Product, ProductImage, ReminderDelivery, Scan
from ..schemas import DashboardOut, ProductCreate, ProductListOut, ProductOut, ProductUpdate
from ..services.category_classifier import (
    CANONICAL_CATEGORIES, LEGACY_CATEGORY_ALIASES, normalize_category,
)
from ..services.expiry_detection import compute_product_status, compute_status
from ..services.media_token import make_image_token
from ..services.reminder_service import process_reminders
from ..services.time_utils import local_today

logger = logging.getLogger(__name__)


def _user_today(settings_row) -> date:
    """Calendar 'today' as seen by this user, not the UTC server date."""
    return local_today(getattr(settings_row, "timezone", None))

router = APIRouter(prefix="/api/products", tags=["products"])

CATEGORIES = list(CANONICAL_CATEGORIES) + [
    name for name in LEGACY_CATEGORY_ALIASES if name not in CANONICAL_CATEGORIES
]


def _log(db, user_id: int, action: str, entity_type: str, entity_id: str, detail: str = "") -> None:
    db.add(ActivityLog(user_id=user_id, action=action, entity_type=entity_type,
                       entity_id=entity_id, detail=detail))


def _get_owned(db, user_id: int, product_id: int) -> Product:
    p = db.get(Product, product_id)
    if p is None or p.user_id != user_id:
        raise HTTPException(status_code=404, detail="Product not found.")
    return p


def _recompute_status(p: Product, soon_days: int, reference_date: date | None = None) -> None:
    ref = reference_date or datetime.now(timezone.utc).date()
    if p.expiry_date is None:
        p.status = "VERIFICATION_REQUIRED"
        return
    p.status = compute_product_status(p, ref, soon_days)


def _sync_product_expiries(db, user_id: int, soon_days: int, reference_date: date | None = None) -> None:
    """Idempotently sync expiry statuses for all non-archived products of this user.

    When a product expires (expiry_date < today), it is marked EXPIRED and an
    in-app notification is generated (if not already recorded).
    """
    today = reference_date or datetime.now(timezone.utc).date()
    products = db.execute(select(Product).where(
        Product.user_id == user_id,
        Product.archived.is_(False),
    )).scalars().all()

    for p in products:
        st = compute_product_status(p, today, soon_days)
        old_st = p.status
        if old_st != st:
            p.status = st
            if st == "EXPIRED" and p.expiry_date:
                dedupe_key = f"expired:{p.id}:{p.expiry_date.isoformat()}"
                exists = db.execute(select(Notification.id).where(
                    Notification.user_id == user_id,
                    Notification.dedupe_key == dedupe_key,
                )).first()
                if not exists:
                    db.add(Notification(
                        user_id=user_id,
                        product_id=p.id,
                        kind="expired",
                        title=f"{p.name} has expired",
                        body=f"'{p.name}' reached its expiry date ({p.expiry_date.isoformat()}) and was moved out of active products.",
                        level="danger",
                        dedupe_key=dedupe_key,
                    ))
    db.commit()


def _reset_reminders_for_date_change(db, user_id: int, product_id: int,
                                     old_expiry: date | None, new_expiry: date | None) -> None:
    """Drop stale reminder records when a product's expiry date is corrected.

    Dedupe keys include the expiry date, so clearing the old deliveries lets the
    new date earn its own alerts. Stale in-app reminder/expired notifications for
    the previous date are removed so the feed reflects the corrected date.
    """
    if old_expiry == new_expiry:
        return
    db.query(ReminderDelivery).filter(
        ReminderDelivery.user_id == user_id,
        ReminderDelivery.product_id == product_id,
    ).delete(synchronize_session=False)
    if old_expiry is not None:
        db.query(Notification).filter(
            Notification.user_id == user_id,
            Notification.product_id == product_id,
            Notification.kind.in_(("reminder", "expired")),
            Notification.dedupe_key.like(f"%:{old_expiry.isoformat()}"),
        ).delete(synchronize_session=False)


def run_user_reminders(db, user_id: int) -> dict:
    """Generate this user's due reminders immediately after a save.

    Reminder failures must never fail the product save that already succeeded.
    """
    try:
        return process_reminders(db, user_id=user_id)
    except Exception:
        db.rollback()
        logger.exception("Immediate reminder generation failed for user %s", user_id)
        return {"created": 0, "skipped": 0, "failed": 0, "error": "reminder generation failed"}


@router.get("", response_model=ProductListOut)
def list_products(
    user: CurrentUser, db: DbDep, settings_row: CurrentUserSettings,
    q: str | None = Query(default=None, max_length=200),
    category: str | None = None,
    status_filter: str | None = Query(default=None, alias="status"),
    sort: str = Query(default="expiry_asc",
                      pattern="^(expiry_asc|expiry_desc|name_asc|name_desc|category_asc|recent)$"),
    include_archived: bool = False,
    include_expired: bool = True,
    page: int = Query(default=1, ge=1),
    page_size: int = Query(default=50, ge=1, le=200),
):
    # Enforce database/backend level expiry status alignment
    _sync_product_expiries(db, user.id, settings_row.expiry_soon_days, _user_today(settings_row))

    stmt = select(Product).options(selectinload(Product.images)).where(Product.user_id == user.id)
    if not include_archived:
        stmt = stmt.where(Product.archived.is_(False))

    # By default, expired products are automatically removed from the active products list
    if not include_expired and status_filter != "EXPIRED":
        stmt = stmt.where(Product.status != "EXPIRED")

    if q:
        like = f"%{q.strip()}%"
        stmt = stmt.where(Product.name.ilike(like) | Product.brand.ilike(like) | Product.notes.ilike(like))
    if category:
        canonical = normalize_category(category)
        stored_names = [
            name for name, target in LEGACY_CATEGORY_ALIASES.items()
            if target == canonical
        ]
        stmt = stmt.where(Product.category.in_(stored_names))
    if status_filter:
        if status_filter not in ("SAFE", "EXPIRING_SOON", "EXPIRED", "VERIFICATION_REQUIRED"):
            raise HTTPException(status_code=422, detail="Invalid status filter.")
        stmt = stmt.where(Product.status == status_filter)

    total = db.execute(select(func.count()).select_from(stmt.subquery())).scalar_one()
    sort_map = {
        "expiry_asc": (Product.expiry_date.is_(None), Product.expiry_date.asc(), Product.id.asc()),
        "expiry_desc": (Product.expiry_date.is_(None), Product.expiry_date.desc(), Product.id.asc()),
        "name_asc": (Product.name.asc(),),
        "name_desc": (Product.name.desc(),),
        "category_asc": (Product.category.asc(), Product.expiry_date.asc()),
        "recent": (Product.created_at.desc(),),
    }
    stmt = stmt.order_by(*sort_map[sort]).offset((page - 1) * page_size).limit(page_size)
    rows = db.execute(stmt).scalars().all()
    return ProductListOut(items=[ProductOut.model_validate(p) for p in rows], total=total)


@router.post("", response_model=ProductOut, status_code=status.HTTP_201_CREATED)
def create_product(payload: ProductCreate, user: CurrentUser, db: DbDep,
                   settings_row: CurrentUserSettings):
    if payload.category not in CATEGORIES:
        raise HTTPException(status_code=422, detail="Invalid category.")
    if payload.mfg_date and payload.expiry_date and payload.mfg_date > payload.expiry_date:
        raise HTTPException(status_code=422, detail="Manufacturing date cannot be after the expiry date.")

    # Idempotency: repeated identical submissions surface as 409 with the existing id.
    # Must match confirm_scan's key exactly or the same product can be saved twice.
    batch_key = hashlib.sha256(
        f"{payload.name}|{payload.expiry_date}|{payload.category}|{payload.batch_number.strip()}".encode()
    ).hexdigest()[:32]
    existing = db.execute(select(Product).where(
        Product.user_id == user.id, Product.name == payload.name,
        Product.expiry_date == payload.expiry_date, Product.batch_key == batch_key,
    )).scalar_one_or_none()
    if existing:
        raise HTTPException(status_code=409,
                            detail={"message": "This product was already saved.",
                                    "product_id": existing.id})

    p = Product(
        user_id=user.id, name=payload.name, category=payload.category,
        brand=payload.brand.strip(), batch_number=payload.batch_number.strip(),
        notes=payload.notes,
        mfg_date=payload.mfg_date, expiry_date=payload.expiry_date,
        expiry_precision=payload.expiry_precision, date_role=payload.date_role,
        date_source=payload.date_source, derived_explanation=payload.derived_explanation,
        reminder_enabled=payload.reminder_enabled, batch_key=batch_key,
        trust_score=payload.trust_score if payload.trust_score is not None else 0,
    )
    _recompute_status(p, settings_row.expiry_soon_days, _user_today(settings_row))
    db.add(p)
    db.flush()

    if payload.image_ids:
        for img in db.execute(select(ProductImage).where(
                ProductImage.id.in_(payload.image_ids),
                ProductImage.user_id == user.id,
                ProductImage.product_id.is_(None))).scalars().all():
            img.product_id = p.id
    if payload.scan_id:
        scan = db.get(Scan, payload.scan_id)
        if scan and scan.user_id == user.id:
            scan.product_id = p.id
            scan.outcome = "saved"
    _log(db, user.id, "product_create", "product", str(p.id), f"Saved '{p.name}'")
    db.commit()
    db.refresh(p)
    run_user_reminders(db, user.id)
    return ProductOut.model_validate(p)


@router.get("/{product_id}", response_model=ProductOut)
def get_product(product_id: int, user: CurrentUser, db: DbDep):
    return ProductOut.model_validate(_get_owned(db, user.id, product_id))


@router.patch("/{product_id}", response_model=ProductOut)
def update_product(product_id: int, payload: ProductUpdate, user: CurrentUser, db: DbDep,
                   settings_row: CurrentUserSettings):
    p = _get_owned(db, user.id, product_id)
    old_expiry = p.expiry_date
    data = payload.model_dump(exclude_unset=True)
    clear = data.pop("clear_dates", False)
    clear_mfg = data.pop("clear_mfg_date", False)
    clear_expiry = data.pop("clear_expiry_date", False)
    date_touched = clear or clear_mfg or clear_expiry or "mfg_date" in data or "expiry_date" in data
    if clear or clear_mfg:
        p.mfg_date = None
    if clear or clear_expiry:
        p.expiry_date = None
    for key, value in data.items():
        if key in ("mfg_date", "expiry_date") and value is None and not clear:
            continue  # explicit null without clear_dates: keep existing
        setattr(p, key, value)
    if date_touched:
        # A date entered or cleared by the user is user-owned data and must not
        # remain gated by OCR confidence.
        p.date_source = "user"
        p.date_role = "user"
    if p.mfg_date and p.expiry_date and p.mfg_date > p.expiry_date:
        db.rollback()
        raise HTTPException(status_code=422, detail="Manufacturing date cannot be after the expiry date.")
    _recompute_status(p, settings_row.expiry_soon_days, _user_today(settings_row))
    _reset_reminders_for_date_change(db, user.id, p.id, old_expiry, p.expiry_date)
    _log(db, user.id, "product_update", "product", str(p.id), f"Updated '{p.name}'")
    db.commit()
    db.refresh(p)
    run_user_reminders(db, user.id)
    return ProductOut.model_validate(p)


@router.post("/{product_id}/archive", response_model=ProductOut)
def archive_product(product_id: int, user: CurrentUser, db: DbDep):
    p = _get_owned(db, user.id, product_id)
    if not p.archived:
        p.archived = True
        p.archived_at = datetime.now(timezone.utc)
        _log(db, user.id, "product_archive", "product", str(p.id), f"Archived '{p.name}'")
        db.commit()
        db.refresh(p)
    return ProductOut.model_validate(p)


@router.post("/{product_id}/restore", response_model=ProductOut)
def restore_product(product_id: int, user: CurrentUser, db: DbDep,
                    settings_row: CurrentUserSettings):
    p = _get_owned(db, user.id, product_id)
    if p.archived:
        p.archived = False
        p.archived_at = None
        _recompute_status(p, settings_row.expiry_soon_days, _user_today(settings_row))
        _log(db, user.id, "product_restore", "product", str(p.id), f"Restored '{p.name}'")
        db.commit()
        db.refresh(p)
        run_user_reminders(db, user.id)
    return ProductOut.model_validate(p)


@router.delete("/{product_id}", status_code=status.HTTP_200_OK)
def delete_product(product_id: int, user: CurrentUser, db: DbDep):
    p = _get_owned(db, user.id, product_id)
    name = p.name
    # Delete stored image files with the row (owned by this user only).
    from ..config import settings as cfg
    upload_root = cfg.upload_path.resolve()
    for img in list(p.images):
        for filename in {img.stored_name, getattr(img, "processed_name", "") or ""}:
            if not filename:
                continue
            fp = (cfg.upload_path / filename).resolve()
            if fp.parent != upload_root or not fp.is_file():
                continue
            try:
                fp.unlink()
            except OSError:
                logger.warning("Could not delete product image file %s", fp)
    _log(db, user.id, "product_delete", "product", str(p.id), f"Deleted '{name}'")
    db.delete(p)
    db.commit()
    return {"message": f"Product '{name}' deleted."}


@router.get("/{product_id}/scans")
def product_scans(product_id: int, user: CurrentUser, db: DbDep):
    _get_owned(db, user.id, product_id)
    rows = db.execute(
        select(Scan).where(Scan.product_id == product_id, Scan.user_id == user.id)
        .order_by(Scan.created_at.desc())
    ).scalars().all()
    return [{"id": s.id, "created_at": s.created_at, "status": s.status,
             "trust_score": s.trust_score, "outcome": s.outcome,
             "expiry_date": s.expiry_date, "mfg_date": s.mfg_date} for s in rows]


# --------------------------------- dashboard ---------------------------------

@router.get("/stats/dashboard", response_model=DashboardOut)
def dashboard(user: CurrentUser, db: DbDep, settings_row: CurrentUserSettings):
    """Every number is aggregated from this user's rows at request time."""
    now = datetime.now(timezone.utc)
    today = _user_today(settings_row)
    soon = settings_row.expiry_soon_days

    # Enforce database/backend level expiry status alignment
    _sync_product_expiries(db, user.id, soon, today)

    all_products = db.execute(select(Product).options(selectinload(Product.images)).where(
        Product.user_id == user.id, Product.archived.is_(False))).scalars().all()
    all_saved = db.execute(select(Product).where(
        Product.user_id == user.id)).scalars().all()

    counts = {"SAFE": 0, "EXPIRING_SOON": 0, "EXPIRED": 0, "VERIFICATION_REQUIRED": 0}
    trend: dict[str, int] = {}
    active: list[Product] = []
    overdue: list[Product] = []

    for p in all_products:
        st = compute_product_status(p, today, soon)
        counts[st] += 1
        if st == "EXPIRED":
            overdue.append(p)
        else:
            active.append(p)
        if p.expiry_date:
            key = p.expiry_date.strftime("%Y-%m")
            trend[key] = trend.get(key, 0) + 1

    active.sort(key=lambda p: (p.expiry_date is None, p.expiry_date or date.max, p.name.lower()))
    overdue.sort(key=lambda p: (p.expiry_date or date.min, p.id), reverse=True)

    archived = db.execute(select(func.count()).select_from(
        select(Product).where(Product.user_id == user.id, Product.archived.is_(True)).subquery()
    )).scalar_one()

    unread = db.execute(select(func.count()).select_from(
        select(Notification).where(Notification.user_id == user.id,
                                   Notification.is_read.is_(False)).subquery()
    )).scalar_one()

    # Upcoming = confirmed date within the next 30 days (today included).
    # Missing or unconfirmed dates are deliberately excluded from reminders.
    upcoming = [
        p for p in active
        if p.expiry_date is not None
        and 0 <= (p.expiry_date - today).days <= 30
        and compute_product_status(p, today, soon) != "VERIFICATION_REQUIRED"
    ]
    upcoming.sort(key=lambda p: (p.expiry_date, p.name.lower()))
    upcoming_reminders = [
        {
            "product_id": p.id,
            "name": p.name,
            "expiry_date": p.expiry_date.isoformat(),
            "days_left": (p.expiry_date - today).days,
            "category": p.category,
            "status": compute_product_status(p, today, soon),
            "trust_score": p.trust_score,
            "reminder_enabled": p.reminder_enabled,
            "image_id": p.images[0].id if p.images else None,
            "image_url": (
                f"/api/scans/images/{p.images[0].id}?token="
                f"{make_image_token(p.images[0].user_id, p.images[0].id)}"
                if p.images else None
            ),
        }
        for p in upcoming
    ]

    # Category breakdown over ALL saved (non-deleted) records, normalised into
    # the four canonical categories. Each product is counted once regardless of
    # how many images are attached. Stored legacy names are read-mapped, never
    # rewritten without the user's action.
    primary_categories = list(CANONICAL_CATEGORIES)
    cat_counts = {c: 0 for c in primary_categories}
    for p in all_saved:
        cat = normalize_category(p.category)
        cat_counts[cat] += 1
    saved_total = sum(cat_counts.values())
    category_breakdown = [
        {
            "category": cat,
            "count": cat_counts[cat],
            "percentage": round(cat_counts[cat] * 100.0 / saved_total, 1) if saved_total else 0.0,
        }
        for cat in primary_categories
    ] if saved_total else []

    valid_scores = [p.trust_score for p in all_products if p.trust_score is not None]
    avg_trust = round(sum(valid_scores) / len(valid_scores), 1) if valid_scores else None

    # The dashboard intentionally shows aggregates and actionable inventory only.
    # Recent-scans / activity feed queries are not run; the legacy fields stay in
    # the response as empty lists so older clients keep working.
    return DashboardOut(
        total=len(all_products), safe=counts["SAFE"], expiring_soon=counts["EXPIRING_SOON"],
        expired=counts["EXPIRED"], verification_required=counts["VERIFICATION_REQUIRED"],
        archived=archived, unread_notifications=unread, avg_trust_score=avg_trust,
        upcoming_reminders=upcoming_reminders,
        active_products=[ProductOut.model_validate(p) for p in active],
        overdue_products=[ProductOut.model_validate(p) for p in overdue],
        recent_products=[],
        recent_scans=[],
        recent_activity=[],
        category_breakdown=category_breakdown,
        expiry_trends=[{"month": k, "count": v} for k, v in sorted(trend.items())],
        reference_date=today,
    )



