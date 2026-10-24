"""Liveness/readiness: health, OCR readiness, scheduler state."""
from __future__ import annotations

from datetime import datetime, timezone

from fastapi import APIRouter, Response, status
from sqlalchemy import text

from ..config import settings
from ..database import engine
from ..services.ocr_service import ocr_service
from ..services.reminder_service import scheduler_state

router = APIRouter(prefix="/api/health", tags=["health"])


@router.get("")
def health(response: Response):
    """Real application state: DB ping, OCR readiness, scheduler counters."""
    db_state = "ok"
    try:
        with engine.connect() as conn:
            conn.execute(text("SELECT 1"))
    except Exception as exc:
        db_state = f"error: {type(exc).__name__}: {exc}"
        response.status_code = status.HTTP_503_SERVICE_UNAVAILABLE

    ocr = ocr_service.status()
    return {
        "status": "ok" if db_state == "ok" else "degraded",
        "app": settings.app_name,
        "version": settings.app_version,
        "time": datetime.now(timezone.utc).isoformat(),
        "database": db_state,
        "ocr": ocr,
        "scheduler": dict(scheduler_state),
    }


@router.get("/ready")
def ready():
    """Readiness detail used by the frontend before showing OCR-dependent UI."""
    ocr = ocr_service.status()
    return {
        "api": True,
        "database": True,
        "ocr_ready": bool(ocr["ready"]),
        "ocr": ocr,
        "scheduler_enabled": settings.scheduler_enabled,
    }
