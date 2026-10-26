"""User settings (reminders, theme, accessibility, cleanup) + data export + system status."""
from __future__ import annotations

import json
from datetime import datetime, timezone

from fastapi import APIRouter, Response
from sqlalchemy import func, select, text

from ..config import settings
from ..dependencies import CurrentUser, CurrentUserSettings, DbDep
from ..models import Notification, Product, Scan, UserSettings
from ..schemas import SettingsOut, SettingsUpdate, SystemStatusOut
from ..services.email_service import email_status, send_test_email
from ..services.ocr_service import ocr_service
from ..services.reminder_service import scheduler_state
from ..services.sms_service import sms_status

router = APIRouter(prefix="/api/settings", tags=["settings"])


def _to_out(s: UserSettings) -> SettingsOut:
    return SettingsOut(
        expiry_soon_days=s.expiry_soon_days,
        reminder_days=[int(d) for d in s.reminder_days.split(",") if d.strip().isdigit()],
        email_reminders_enabled=s.email_reminders_enabled,
        browser_notifications=s.browser_notifications,
        inapp_notifications=s.inapp_notifications,
        sms_reminders_enabled=getattr(s, "sms_reminders_enabled", False),
        sms_expiry_alert=getattr(s, "sms_expiry_alert", True),
        sms_warning_scans=getattr(s, "sms_warning_scans", False),
        default_category=s.default_category,
        timezone=getattr(s, "timezone", "UTC") or "UTC",
        theme=s.theme, simple_mode=s.simple_mode, high_contrast=s.high_contrast,
        large_text=s.large_text, reduce_motion=s.reduce_motion,
        archive_policy_days=s.archive_policy_days, updated_at=s.updated_at,
    )


@router.get("", response_model=SettingsOut)
def get_settings(user: CurrentUser, settings_row: CurrentUserSettings):
    return _to_out(settings_row)


@router.patch("", response_model=SettingsOut)
def update_settings(payload: SettingsUpdate, user: CurrentUser,
                    settings_row: CurrentUserSettings, db: DbDep):
    data = payload.model_dump(exclude_unset=True)
    if "reminder_days" in data and data["reminder_days"] is not None:
        data["reminder_days"] = ",".join(str(d) for d in data["reminder_days"])
    for key, value in data.items():
        setattr(settings_row, key, value)
    db.commit()
    db.refresh(settings_row)
    return _to_out(settings_row)


@router.get("/notification-channels")
def notification_channels(user: CurrentUser, settings_row: CurrentUserSettings):
    """Honest channel readiness for the UI. Never returns passwords or API keys."""
    email = email_status()
    sms = sms_status()
    phone = getattr(user, "phone", "") or ""
    masked_phone = (phone[:3] + "*" * max(0, len(phone) - 5) + phone[-2:]) if len(phone) > 5 else ""
    return {
        "email": {
            "configured": email["configured"],
            "status": email["status"],
            "enabled_for_reminders": bool(settings_row.email_reminders_enabled),
            "recipient": user.email,
            "recipient_set": bool(user.email),
            "from_email_set": email["from_email_set"],
            "hint": email["hint"],
            "last_test": email.get("last_test", {}),
        },
        "sms": {
            **sms,
            "enabled_for_reminders": bool(getattr(settings_row, "sms_reminders_enabled", False)),
            "recipient": masked_phone,
            "verified": bool(getattr(user, "phone_verified", False)),
            "hint": (
                "SMS alerts need SMS_PROVIDER plus provider credentials, and a verified "
                "phone number on this account. Without them the app only records in-app "
                "notifications and does not claim SMS delivery."
            ),
        },
    }


@router.post("/appearance/reset", response_model=SettingsOut)
def reset_appearance(user: CurrentUser, settings_row: CurrentUserSettings, db: DbDep):
    """Reset APPEARANCE ONLY (theme/simple-mode/accessibility).
    Products, reminders and every other setting remain untouched."""
    settings_row.theme = "light"
    settings_row.simple_mode = False
    settings_row.high_contrast = False
    settings_row.large_text = False
    settings_row.reduce_motion = False
    db.commit()
    db.refresh(settings_row)
    return _to_out(settings_row)


@router.post("/notifications/browser")
def enable_browser_notifications(user: CurrentUser, settings_row: CurrentUserSettings, db: DbDep):
    """Server-side half of browser notification opt-in (permission is requested by JS)."""
    settings_row.browser_notifications = True
    db.commit()
    return {"browser_notifications": True,
            "note": "Also grant permission in the browser prompt."}


@router.get("/export")
def export_data(user: CurrentUser, db: DbDep):
    """Full JSON export of this user's own data."""
    products = db.execute(select(Product).where(Product.user_id == user.id)).scalars().all()
    scans = db.execute(select(Scan).where(Scan.user_id == user.id)).scalars().all()
    notifs = db.execute(select(Notification).where(Notification.user_id == user.id)).scalars().all()
    settings_row = db.get(UserSettings, user.id)
    payload = {
        "exported_at": datetime.now(timezone.utc).isoformat(),
        "user": {"email": user.email, "full_name": user.full_name,
                 "created_at": user.created_at.isoformat()},
        "settings": _to_out(settings_row).model_dump(mode="json") if settings_row else None,
        "products": [{
            "id": p.id, "name": p.name, "category": p.category, "brand": p.brand,
            "notes": p.notes, "mfg_date": p.mfg_date.isoformat() if p.mfg_date else None,
            "expiry_date": p.expiry_date.isoformat() if p.expiry_date else None,
            "status": p.status, "trust_score": p.trust_score, "archived": p.archived,
            "created_at": p.created_at.isoformat(),
        } for p in products],
        "scans": [{
            "id": s.id, "product_name": s.product_name, "status": s.status,
            "trust_score": s.trust_score, "outcome": s.outcome,
            "created_at": s.created_at.isoformat(),
        } for s in scans],
        "notifications": [{
            "title": n.title, "body": n.body, "is_read": n.is_read,
            "created_at": n.created_at.isoformat(),
        } for n in notifs],
    }
    return Response(
        content=json.dumps(payload, indent=2, default=str),
        media_type="application/json",
        headers={"Content-Disposition": 'attachment; filename="expirysense-export.json"'},
    )


@router.get("/system-status", response_model=SystemStatusOut)
def system_status(user: CurrentUser, db: DbDep):
    """Real diagnostics for the Advanced section. Never exposes secrets."""
    try:
        db.execute(text("SELECT 1"))
        db_health = "ok"
        product_count = db.execute(
            select(func.count()).select_from(Product)
            .where(Product.user_id == user.id)).scalar_one()
    except Exception as exc:
        db_health = f"error: {type(exc).__name__}: {exc}"
        product_count = -1

    return SystemStatusOut(
        app_name=settings.app_name,
        version=settings.app_version,
        api_base="/api",
        health="ok" if db_health == "ok" else "degraded",
        database={"kind": settings.database_url.split("://")[0], "state": db_health},
        scheduler={"enabled": settings.scheduler_enabled,
                   "interval_minutes": settings.scheduler_interval_minutes,
                   **scheduler_state},
        ocr=ocr_service.status(),
        email=email_status(),
        sms=sms_status(),
        product_count=product_count,
        server_time=datetime.now(timezone.utc),
    )


