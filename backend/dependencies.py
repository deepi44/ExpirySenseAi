"""FastAPI dependencies: DB session, current user, CSRF protection."""
from __future__ import annotations

from typing import Annotated

import hmac
from fastapi import Cookie, Depends, Header, HTTPException, Request, status
from sqlalchemy import select
from sqlalchemy.orm import Session

from .config import settings
from .database import get_db
from .models import User, UserSettings
from .security import csrf_exception, csrf_expired_exception, get_session_user, verify_csrf_token
from .supabase_auth import verify_supabase_token

DbDep = Annotated[Session, Depends(get_db)]


def get_current_user(
    request: Request,
    db: DbDep,
    authorization: Annotated[str | None, Header(alias="Authorization")] = None,
    session_token: Annotated[str | None, Cookie(alias="expirysense_session")] = None,
) -> User:
    """Resolve authenticated user from Supabase Bearer JWT or session cookie.
    Enforces active account and mandatory email verification for protected resources.
    """
    user: User | None = None

    # 1. Supabase Bearer JWT check
    if authorization and authorization.lower().startswith("bearer "):
        sb_user = verify_supabase_token(authorization)
        if sb_user:
            user = db.execute(select(User).where(User.email == sb_user.email)).scalar_one_or_none()
            if user is None:
                # Mirror Supabase user locally for foreign key integrity
                user = User(
                    email=sb_user.email,
                    full_name=sb_user.full_name or sb_user.email.split("@")[0],
                    password_hash="supabase_auth_managed",
                    is_admin=sb_user.is_admin,
                    is_active=True,
                    email_verified=True,
                )
                db.add(user)
                db.flush()
                db.add(UserSettings(user_id=user.id))
                db.commit()
        else:
            raise HTTPException(
                status_code=status.HTTP_401_UNAUTHORIZED,
                detail="Invalid or expired Supabase authentication token.",
            )

    # 2. Session cookie fallback
    if user is None:
        user, _ = get_session_user(db, session_token or "")

    if user is None:
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="Not authenticated. Please log in.",
        )

    if not user.is_active:
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail="Your account is disabled. Please contact support.",
        )

    # Mandatory Email Verification check
    # Allow unverified users ONLY on auth verification / self-management routes
    allowed_unverified_paths = (
        "/api/auth/me",
        "/api/auth/logout",
        "/api/auth/email/send-otp",
        "/api/auth/email/resend-otp",
        "/api/auth/email/verify-otp",
    )
    req_path = request.url.path.rstrip("/")
    if not user.email_verified and req_path not in allowed_unverified_paths:
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail="Email verification required. Please verify your email to access this resource.",
        )

    return user


CurrentUser = Annotated[User, Depends(get_current_user)]


def get_optional_user(
    db: DbDep,
    authorization: Annotated[str | None, Header(alias="Authorization")] = None,
    session_token: Annotated[str | None, Cookie(alias="expirysense_session")] = None,
) -> User | None:
    if authorization and authorization.lower().startswith("bearer "):
        sb_user = verify_supabase_token(authorization)
        if sb_user:
            return db.execute(select(User).where(User.email == sb_user.email)).scalar_one_or_none()
        return None
    if not session_token:
        return None
    user, _ = get_session_user(db, session_token)
    return user


def get_user_settings(db: DbDep, user: CurrentUser) -> UserSettings:
    s = db.get(UserSettings, user.id)
    if s is None:
        s = UserSettings(user_id=user.id)
        db.add(s)
        db.commit()
        db.refresh(s)
    return s


CurrentUserSettings = Annotated[UserSettings, Depends(get_user_settings)]


def verify_csrf(
    request: Request,
    csrf_token: Annotated[str | None, Header(alias="X-CSRF-Token")] = None,
) -> None:
    """Double-submit CSRF check for state-changing requests.

    The CSRF token is issued at login in a readable (non-HttpOnly) cookie and must
    be echoed back in the X-CSRF-Token header on POST/PUT/PATCH/DELETE requests.
    """
    if request.method in ("GET", "HEAD", "OPTIONS"):
        return
    auth_header = request.headers.get("authorization", "")
    if auth_header.lower().startswith("bearer "):
        return  # Bearer tokens in headers are immune to CSRF
    session_token = request.cookies.get(settings.cookie_name, "")
    if not session_token:
        return  # unauthenticated request; the auth layer will reject it
    cookie_csrf = request.cookies.get(settings.csrf_cookie_name, "")
    header_csrf = csrf_token or ""
    if not header_csrf or not cookie_csrf or not secrets_compare(header_csrf, cookie_csrf):
        raise csrf_exception()

    # Validate cryptographic signature and expiration of the CSRF token
    valid, reason = verify_csrf_token(cookie_csrf)
    if not valid:
        if reason == "expired":
            raise csrf_expired_exception()
        raise csrf_exception()


def secrets_compare(a: str, b: str) -> bool:
    return hmac.compare_digest(a, b)


CsrfDep = Annotated[None, Depends(verify_csrf)]
