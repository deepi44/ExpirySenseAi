"""Notifications: list, unread count, mark read/all read, preferences, email test."""
from __future__ import annotations

from fastapi import APIRouter, HTTPException, Query, status
from sqlalchemy import func, select

from ..config import settings
from ..dependencies import CurrentUser, CurrentUserSettings, DbDep
from ..models import Notification, Product
from ..schemas import EmailTestIn, EmailTestOut, NotificationListOut, NotificationOut
from ..services.email_service import email_status, send_test_email
from ..services.reminder_service import process_reminders, scheduler_state

router = APIRouter(prefix="/api/notifications", tags=["notifications"])


@router.get("", response_model=NotificationListOut)
def list_notifications(
    user: CurrentUser, db: DbDep,
    unread_only: bool = False,
    page: int = Query(default=1, ge=1),
    page_size: int = Query(default=30, ge=1, le=100),
):
    stmt = select(Notification).where(Notification.user_id == user.id)
    if unread_only:
        stmt = stmt.where(Notification.is_read.is_(False))
    total = db.execute(select(func.count()).select_from(stmt.subquery())).scalar_one()
    rows = db.execute(
        stmt.order_by(Notification.created_at.desc())
        .offset((page - 1) * page_size).limit(page_size)
    ).scalars().all()
    unread = db.execute(select(func.count()).select_from(
        select(Notification).where(Notification.user_id == user.id,
                                   Notification.is_read.is_(False)).subquery()
    )).scalar_one()
    return NotificationListOut(items=[NotificationOut.model_validate(n) for n in rows],
                               unread=unread, total=total)


@router.get("/unread-count")
def unread_count(user: CurrentUser, db: DbDep):
    count = db.execute(select(func.count()).select_from(
        select(Notification).where(Notification.user_id == user.id,
                                   Notification.is_read.is_(False)).subquery()
    )).scalar_one()
    return {"unread": count}


@router.post("/{notification_id}/read", response_model=NotificationOut)
def mark_read(notification_id: int, user: CurrentUser, db: DbDep):
    n = db.get(Notification, notification_id)
    if n is None or n.user_id != user.id:
        raise HTTPException(status_code=404, detail="Notification not found.")
    if not n.is_read:
        n.is_read = True
        db.commit()
        db.refresh(n)
    return NotificationOut.model_validate(n)


@router.post("/read-all")
def mark_all_read(user: CurrentUser, db: DbDep):
    db.query(Notification).filter(
        Notification.user_id == user.id, Notification.is_read.is_(False)
    ).update({"is_read": True}, synchronize_session=False)
    db.commit()
    return {"message": "All notifications marked as read."}


@router.get("/reminders/status")
def reminder_status(user: CurrentUser, db: DbDep, settings_row: CurrentUserSettings):
    """Honest scheduler + delivery state (never claims success without evidence)."""
    from ..models import ReminderDelivery
    deliveries = db.execute(
        select(func.count(), ReminderDelivery.status)
        .where(ReminderDelivery.user_id == user.id)
        .group_by(ReminderDelivery.status)
    ).all()
    return {
        "scheduler": dict(scheduler_state),
        "user_reminder_days": [int(d) for d in settings_row.reminder_days.split(",") if d.strip().isdigit()],
        "deliveries_by_status": {status_: c for status_, c in deliveries},
        "email": email_status(),
    }


@router.post("/reminders/run")
def run_reminders_now(user: CurrentUser, db: DbDep, settings_row: CurrentUserSettings):
    """Manually trigger reminder processing (also exercised by tests)."""
    if not user.is_admin:
        # Any user may trigger; processing is scoped by DB contents and dedupe keys.
        pass
    result = process_reminders(db)
    return {"result": result, "scheduler": dict(scheduler_state)}


@router.post("/email/test", response_model=EmailTestOut)
def test_email(user: CurrentUser, db: DbDep, payload: EmailTestIn | None = None):
    st = email_status()
    requested = ((payload.recipient if payload and payload.recipient else user.email) or "")
    requested = requested.strip().lower()
    allowed = {(user.email or "").strip().lower(),
               (settings.notification_email or "").strip().lower()}
    if requested and requested not in allowed:
        raise HTTPException(
            status_code=403,
            detail="Test emails can only be sent to your own account email or the "
                   "configured notification address.",
        )
    if not st["configured"]:
        raise HTTPException(status_code=409,
                            detail={"message": "Email not configured.",
                                    "missing": st["missing"], "hint": st["hint"]})
    sent, configured, message = send_test_email(requested or None)
    if sent:
        import time as _time
        n = Notification(user_id=user.id, kind="email_test",
                         title="Test email sent", body=message, level="info",
                         dedupe_key=f"email_test:{user.id}:{int(_time.time())}")
        db.add(n)
        db.commit()
    return EmailTestOut(sent=sent, configured=configured, message=message)
