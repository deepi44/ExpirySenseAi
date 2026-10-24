"""Backwards-compatibility shims for the legacy cookie session system.

These are used only for safe cleanup (revoke & clear) during logout.
No new authentication logic should be added here.
"""
from __future__ import annotations

from fastapi import Request
from sqlalchemy.orm import Session

from .config import settings


def revoke_legacy_session(request: Request, db: Session) -> None:
    """Revoke any active legacy SQLite session token from the request cookies.

    Safe to call even when no session cookie exists.
    """
    from .security import revoke_session
    raw = request.cookies.get(settings.cookie_name, "")
    if raw:
        try:
            revoke_session(db, raw)
        except Exception:
            pass  # session may already be expired/removed — not an error
