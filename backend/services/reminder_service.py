"""APScheduler-backed reminder engine with duplicate-safe delivery records."""
from __future__ import annotations

import logging
from datetime import date, datetime, timedelta, timezone

from sqlalchemy import select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from ..config import settings
from ..database import db_session
from ..models import Notification, Product, ReminderDelivery, User, UserSettings
from . import email_service
from .expiry_detection import compute_product_status
from .time_utils import local_today

logger = logging.getLogger(__name__)

scheduler_state = {
    "enabled": False,
    "running": False,
    "last_run": None,
    "last_run_ok": None,
    "last_error": "",
    "runs": 0,
    "created_notifications": 0,
    "skipped_duplicates": 0,
}


def _reminder_offsets(user: UserSettings | None) -> list[int]:
    base: list[int] | None = None
    if user and user.reminder_days.strip():
        out = []
        for p in user.reminder_days.split(","):
            p = p.strip()
            if p.isdigit():
                out.append(int(p))
        if out:
            base = out
    if base is None:
        base = settings.reminder_offsets
    # Offset 0 is the "expires today" alert. Always include it so an
    # expiry-day notification is emitted exactly once (deduped per product/date).
    return sorted(set(base + [0]), reverse=True)


def process_reminders(db: Session, today: date | None = None,
                      user_id: int | None = None) -> dict:
    """Create in-app reminders for products approaching expiry.

    Duplicate prevention is DB-level: reminder_deliveries has a unique constraint on
    (user, product, offset, expiry_date, channel) and notifications a unique dedupe_key.
    When a product's expiry date CHANGES, the (offset, expiry_date) tuple changes, so the
    reminder is re-earned instead of being suppressed forever.
    """
    explicit_today = today is not None
    fallback_today = today or datetime.now(timezone.utc).date()
    created = skipped = failed = 0

    stmt = select(Product).where(
        Product.archived.is_(False),
        Product.reminder_enabled.is_(True),
        Product.expiry_date.is_not(None),
    )
    if user_id is not None:
        stmt = stmt.where(Product.user_id == user_id)
    products = db.execute(stmt).scalars().all()

    for product in products:
        settings_row = db.get(UserSettings, product.user_id)
        # A reminder is due on the user's local calendar day, not the UTC date.
        run_today = fallback_today if explicit_today else local_today(
            getattr(settings_row, "timezone", None) if settings_row else None
        )
        offsets = _reminder_offsets(settings_row)
        inapp_enabled = True if settings_row is None else bool(settings_row.inapp_notifications)
        email_enabled = bool(settings_row and settings_row.email_reminders_enabled)
        soon_days = settings_row.expiry_soon_days if settings_row else 30

        # Missing/ambiguous/low-confidence dates stay VERIFICATION_REQUIRED and
        # must never produce an expiry alert until the user confirms a date.
        if compute_product_status(product, run_today, soon_days) == "VERIFICATION_REQUIRED":
            continue
        days_left = (product.expiry_date - run_today).days

        # Case 1: Product has already expired (days_left < 0)
        if days_left < 0:
            # 1a. In-app / Browser notification for expired item
            if inapp_enabled:
                dedupe_key = f"expired:{product.id}:{product.expiry_date.isoformat()}"
                exists = db.execute(select(Notification.id).where(
                    Notification.user_id == product.user_id,
                    Notification.dedupe_key == dedupe_key,
                )).first()
                if not exists:
                    notif = Notification(
                        user_id=product.user_id, product_id=product.id, kind="expired",
                        title=f"{product.name} has expired",
                        body=(f"Expiry date {product.expiry_date.isoformat()} passed "
                              f"{-days_left} day(s) ago. Category: {product.category}."),
                        level="danger", dedupe_key=dedupe_key,
                    )
                    try:
                        with db.begin_nested():
                            db.add(notif)
                            db.flush()
                        db.add(ReminderDelivery(
                            user_id=product.user_id, product_id=product.id,
                            notification_id=notif.id, offset_days=-1,
                            expiry_date=product.expiry_date, channel="inapp", status="sent",
                        ))
                        created += 1
                        db.commit()
                    except IntegrityError:
                        skipped += 1
                else:
                    skipped += 1

            # 1b. Direct email alert for expired item
            if email_enabled and email_service.email_configured():
                exists_email = db.execute(
                    select(ReminderDelivery.id).where(
                        ReminderDelivery.user_id == product.user_id,
                        ReminderDelivery.product_id == product.id,
                        ReminderDelivery.offset_days == -1,
                        ReminderDelivery.expiry_date == product.expiry_date,
                        ReminderDelivery.channel == "email",
                    )
                ).first()
                if not exists_email:
                    user = db.get(User, product.user_id)
                    delivery = ReminderDelivery(
                        user_id=product.user_id, product_id=product.id, offset_days=-1,
                        expiry_date=product.expiry_date, channel="email", status="pending",
                    )
                    try:
                        with db.begin_nested():
                            db.add(delivery)
                            db.flush()
                        ok, detail = email_service.send_reminder_email(user, product, days_left, offset=-1)
                        delivery.status = "sent" if ok else "failed"
                        delivery.detail = detail[:2000]
                        created += 1 if ok else 0
                        failed += 0 if ok else 1
                        db.commit()
                    except IntegrityError:
                        skipped += 1
                else:
                    skipped += 1
            continue

        # Case 2: Approaching expiry (days_left >= 0)
        # Find all configured offsets that have been reached
        due_offsets = [o for o in offsets if days_left <= o]
        if not due_offsets:
            continue

        # The current active reminder interval is the tightest offset reached
        due_offset = min(due_offsets)

        # 2a. In-App / Browser notification check
        if inapp_enabled:
            exists = db.execute(
                select(ReminderDelivery.id).where(
                    ReminderDelivery.user_id == product.user_id,
                    ReminderDelivery.product_id == product.id,
                    ReminderDelivery.offset_days == due_offset,
                    ReminderDelivery.expiry_date == product.expiry_date,
                    ReminderDelivery.channel == "inapp",
                )
            ).first()
            if exists:
                skipped += 1
            else:
                level = "danger" if days_left <= 1 else ("warning" if days_left <= 7 else "info")
                if days_left == 0:
                    title = f"{product.name} expires today"
                else:
                    title = f"{product.name} expires in {days_left} day(s)"
                body = (f"Expiry date {product.expiry_date.isoformat()} "
                        f"({days_left} day(s) remaining). Category: {product.category}.")
                dedupe_key = f"reminder:{product.id}:{due_offset}:{product.expiry_date.isoformat()}"
                notif = Notification(
                    user_id=product.user_id, product_id=product.id, kind="reminder",
                    title=title, body=body, level=level, dedupe_key=dedupe_key,
                )
                try:
                    with db.begin_nested():
                        db.add(notif)
                        db.flush()
                    db.add(ReminderDelivery(
                        user_id=product.user_id, product_id=product.id,
                        notification_id=notif.id, offset_days=due_offset,
                        expiry_date=product.expiry_date, channel="inapp", status="sent",
                    ))
                    created += 1
                    db.commit()
                except IntegrityError:
                    skipped += 1

        # 2b. Direct Email alert check
        if email_enabled and email_service.email_configured():
            exists_email = db.execute(
                select(ReminderDelivery.id).where(
                    ReminderDelivery.user_id == product.user_id,
                    ReminderDelivery.product_id == product.id,
                    ReminderDelivery.offset_days == due_offset,
                    ReminderDelivery.expiry_date == product.expiry_date,
                    ReminderDelivery.channel == "email",
                )
            ).first()
            if exists_email:
                skipped += 1
            else:
                user = db.get(User, product.user_id)
                delivery = ReminderDelivery(
                    user_id=product.user_id, product_id=product.id, offset_days=due_offset,
                    expiry_date=product.expiry_date, channel="email", status="pending",
                )
                try:
                    with db.begin_nested():
                        db.add(delivery)
                        db.flush()
                    ok, detail = email_service.send_reminder_email(user, product, days_left, due_offset)
                    delivery.status = "sent" if ok else "failed"
                    delivery.detail = detail[:2000]
                    created += 1 if ok else 0
                    failed += 0 if ok else 1
                    db.commit()
                except IntegrityError:
                    skipped += 1

    scheduler_state["created_notifications"] += created
    scheduler_state["skipped_duplicates"] += skipped
    return {"created": created, "skipped": skipped, "failed": failed, "today": fallback_today.isoformat()}


def run_reminder_job() -> None:
    """Scheduler entry point. Never raises into the scheduler loop."""
    scheduler_state["last_run"] = datetime.now(timezone.utc).isoformat()
    scheduler_state["runs"] += 1
    try:
        with db_session() as db:
            result = process_reminders(db)
        scheduler_state["last_run_ok"] = True
        scheduler_state["last_error"] = ""
        logger.info("Reminder job: %s", result)
    except Exception as exc:
        scheduler_state["last_run_ok"] = False
        scheduler_state["last_error"] = f"{type(exc).__name__}: {exc}"
        logger.exception("Reminder job failed")


def run_archive_job() -> dict:
    """Archive products whose expiry passed more than the configured policy days ago.

    Policy is per-user (user_settings.archive_policy_days in {7,15,30}); 0/never
    disables it. Archiving is reversible — nothing is deleted by this job.
    """
    today = datetime.now(timezone.utc).date()
    archived = 0
    with db_session() as db:
        rows = db.execute(
            select(Product, UserSettings.archive_policy_days)
            .join(UserSettings, UserSettings.user_id == Product.user_id)
            .where(Product.archived.is_(False),
                   Product.expiry_date.is_not(None),
                   UserSettings.archive_policy_days.in_((7, 15, 30)))
        ).all()
        now = datetime.now(timezone.utc)
        for product, policy_days in rows:
            cutoff = today - timedelta(days=policy_days)
            if product.expiry_date < cutoff:
                product.archived = True
                product.archived_at = now
                archived += 1
    scheduler_state["archived_total"] = scheduler_state.get("archived_total", 0) + archived
    return {"archived": archived}

