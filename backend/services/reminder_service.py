"""APScheduler-backed reminder engine with duplicate-safe delivery records."""
from __future__ import annotations

import logging
from datetime import date, datetime, timedelta, timezone

from sqlalchemy import select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from ..config import settings
from ..database import db_session
from ..models import Notification, Product, ReminderDelivery, SmsDelivery, User, UserSettings
from .email_service import email_configured, send_reminder_email
from .expiry_detection import compute_product_status
from .time_utils import local_today
from . import sms_service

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
        inapp_enabled = True if settings_row is None else settings_row.inapp_notifications
        email_enabled = bool(settings_row and settings_row.email_reminders_enabled)
        sms_enabled = bool(
            settings_row
            and getattr(settings_row, "sms_reminders_enabled", False)
        )
        soon_days = settings_row.expiry_soon_days if settings_row else 30
        # Missing/ambiguous/low-confidence dates stay VERIFICATION_REQUIRED and
        # must never produce an expiry alert until the user confirms a date.
        if compute_product_status(product, run_today, soon_days) == "VERIFICATION_REQUIRED":
            continue
        days_left = (product.expiry_date - run_today).days

        if days_left < 0:
            # Already expired: emit one overdue alert per product/expiry date.
            # The dedupe_key matches products._sync_product_expiries so the two
            # code paths can never create duplicate "expired" notifications.
            if not inapp_enabled:
                continue
            dedupe_key = f"expired:{product.id}:{product.expiry_date.isoformat()}"
            exists = db.execute(select(Notification.id).where(
                Notification.user_id == product.user_id,
                Notification.dedupe_key == dedupe_key,
            )).first()
            if exists:
                skipped += 1
                continue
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
            except IntegrityError:
                skipped += 1
            db.commit()
            continue

        # Fire exactly one reminder offset per product per job run: the tightest
        # offset that is still due. This avoids dumping every crossed threshold
        # at once after downtime while still catching up on the nearest one.
        # Offset 0 handles the "expires today" case.
        due_offsets = [o for o in offsets if days_left <= o]
        if not due_offsets:
            continue
        due_offset = min(due_offsets)

        for offset in [due_offset]:
            channels = ["inapp"]
            if email_enabled and email_configured():
                channels.append("email")
            # Test mode is for OTP development only. Reminder rows must never
            # report an SMS as sent when no provider accepted it.
            if sms_enabled and sms_service.sms_configured():
                channels.append("sms")

            for channel in channels:
                if channel == "inapp" and not inapp_enabled:
                    continue
                exists = db.execute(
                    select(ReminderDelivery.id).where(
                        ReminderDelivery.user_id == product.user_id,
                        ReminderDelivery.product_id == product.id,
                        ReminderDelivery.offset_days == offset,
                        ReminderDelivery.expiry_date == product.expiry_date,
                        ReminderDelivery.channel == channel,
                    )
                ).first()
                if exists:
                    skipped += 1
                    continue

                if channel == "inapp":
                    level = "danger" if days_left <= 1 else ("warning" if days_left <= 7 else "info")
                    if days_left == 0:
                        title = f"{product.name} expires today"
                    else:
                        title = f"{product.name} expires in {days_left} day(s)"
                    body = (f"Expiry date {product.expiry_date.isoformat()} "
                            f"({days_left} day(s) remaining). Category: {product.category}.")
                    dedupe_key = f"reminder:{product.id}:{offset}:{product.expiry_date.isoformat()}"
                    notif = Notification(
                        user_id=product.user_id, product_id=product.id, kind="reminder",
                        title=title, body=body, level=level, dedupe_key=dedupe_key,
                    )
                    try:
                        with db.begin_nested():  # SAVEPOINT: losing this row never rolls back the rest
                            db.add(notif)
                            db.flush()
                        db.add(ReminderDelivery(
                            user_id=product.user_id, product_id=product.id,
                            notification_id=notif.id, offset_days=offset,
                            expiry_date=product.expiry_date, channel="inapp", status="sent",
                        ))
                        created += 1
                    except IntegrityError:
                        skipped += 1  # duplicate dedupe_key -> already notified
                        continue

                elif channel == "email":
                    user = db.get(User, product.user_id)
                    # Claim the delivery row BEFORE sending. The unique constraint
                    # makes this safe across scheduler restarts and concurrent workers.
                    delivery = ReminderDelivery(
                        user_id=product.user_id, product_id=product.id, offset_days=offset,
                        expiry_date=product.expiry_date, channel="email", status="pending",
                    )
                    try:
                        with db.begin_nested():
                            db.add(delivery)
                            db.flush()
                    except IntegrityError:
                        skipped += 1
                        continue
                    ok, detail = send_reminder_email(user, product, days_left, offset)
                    delivery.status = "sent" if ok else "failed"
                    delivery.detail = detail[:2000]
                    created += 1 if ok else 0
                    failed += 0 if ok else 1

                elif channel == "sms":
                    user = db.get(User, product.user_id)
                    phone = getattr(user, "phone", None) if user else None
                    phone_verified = getattr(user, "phone_verified", False) if user else False

                    # Hard guard: never send to an unverified or missing phone.
                    if not phone or not phone_verified:
                        skipped += 1
                        continue

                    dedupe_key = f"sms:reminder:{product.user_id}:{product.id}:{offset}:{product.expiry_date.isoformat()}"

                    delivery = ReminderDelivery(
                        user_id=product.user_id, product_id=product.id, offset_days=offset,
                        expiry_date=product.expiry_date, channel="sms", status="pending",
                    )
                    sms_row = SmsDelivery(
                        user_id=product.user_id,
                        product_id=product.id,
                        dedupe_key=dedupe_key,
                        phone_e164=phone,
                        message_body="",
                        status="pending",
                        provider=settings.sms_provider or "",
                    )
                    try:
                        with db.begin_nested():
                            db.add(delivery)
                            db.add(sms_row)
                            db.flush()
                    except IntegrityError:
                        skipped += 1
                        continue

                    msg = (
                        f"ExpirySense: {product.name[:30]} expires in {days_left} day(s) "
                        f"({product.expiry_date.isoformat()}). Please verify before use."
                        if days_left >= 0 else
                        f"ExpirySense: {product.name[:30]} EXPIRED {-days_left} day(s) ago ({product.expiry_date.isoformat()})."
                    )
                    sms_row.message_body = msg
                    ok, provider_id, detail = sms_service.send_sms(phone, msg)
                    sms_row.status = "sent" if ok else "failed"
                    sms_row.provider_message_id = provider_id or ""
                    sms_row.failure_reason = "" if ok else detail[:500]
                    delivery.status = "sent" if ok else "failed"
                    delivery.detail = detail[:200]
                    created += 1 if ok else 0
                    failed += 0 if ok else 1

        db.commit()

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

