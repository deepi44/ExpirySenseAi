"""Password hashing (Argon2), session token issuance and CSRF helpers."""
from __future__ import annotations

import hashlib
import hmac
import secrets
from datetime import datetime, timedelta, timezone

from argon2 import PasswordHasher
from argon2.exceptions import VerifyMismatchError, VerificationError, InvalidHashError
from fastapi import HTTPException, Request, status
from sqlalchemy import select
from sqlalchemy.orm import Session

from .config import settings
from .models import User, UserSession

# Argon2id — maintained, memory-hard password hashing.
_hasher = PasswordHasher(time_cost=2, memory_cost=64 * 1024, parallelism=2, hash_len=32, salt_len=16)


def is_cookie_secure(request: Request | None = None) -> bool:
    """Determine whether cookies must have the Secure attribute."""
    if settings.cookie_secure or settings.is_production:
        return True
    if request is not None:
        proto = request.headers.get("x-forwarded-proto", request.url.scheme).lower()
        if proto == "https":
            return True
    return False


def generate_csrf_token(expires_in_hours: int | None = None) -> str:
    """Generate a cryptographically signed CSRF token with an embedded expiration timestamp.

    Format: {random_entropy}.{expiry_timestamp}.{signature} (length = 60 chars)
    """
    import time
    ttl = (expires_in_hours if expires_in_hours is not None else settings.csrf_token_ttl_hours) * 3600
    expiry_ts = int(time.time()) + ttl
    entropy = secrets.token_urlsafe(18)  # 24 chars
    payload = f"{entropy}.{expiry_ts}"
    sig = hmac.new(settings.secret_key.encode("utf-8"), payload.encode("utf-8"), hashlib.sha256).hexdigest()[:24]
    return f"{payload}.{sig}"


def verify_csrf_token(token: str) -> tuple[bool, str]:
    """Validate token signature and expiration.

    Returns:
        (True, "valid") if signed and unexpired.
        (True, "legacy") if valid legacy format (un-timestamped >= 32 chars).
        (False, "expired") if expiration timestamp is in the past.
        (False, "invalid_signature" | "malformed") otherwise.
    """
    import time
    if not token or not isinstance(token, str):
        return False, "missing"
    parts = token.strip().split(".")
    if len(parts) != 3:
        if len(token.strip()) >= 32:
            return True, "legacy"
        return False, "malformed"
    entropy, expiry_str, sig = parts
    try:
        expiry_ts = int(expiry_str)
    except ValueError:
        return False, "invalid_timestamp"

    if int(time.time()) > expiry_ts:
        return False, "expired"

    payload = f"{entropy}.{expiry_str}"
    expected_sig = hmac.new(settings.secret_key.encode("utf-8"), payload.encode("utf-8"), hashlib.sha256).hexdigest()[:24]
    if not hmac.compare_digest(sig, expected_sig):
        return False, "invalid_signature"

    return True, "valid"


def hash_password(password: str) -> str:
    return _hasher.hash(password)


def verify_password(password_hash: str, password: str) -> bool:
    try:
        return _hasher.verify(password_hash, password)
    except (VerifyMismatchError, VerificationError, InvalidHashError):
        return False
    except Exception:
        return False


def needs_rehash(password_hash: str) -> bool:
    try:
        return _hasher.check_needs_rehash(password_hash)
    except Exception:
        return False


def hash_token(token: str) -> str:
    return hmac.new(settings.secret_key.encode("utf-8"), token.encode("utf-8"), hashlib.sha256).hexdigest()


def create_session(db: Session, user: User, user_agent: str = "") -> tuple[str, str]:
    """Create a DB-backed session with signed, expiring CSRF token. Returns (raw_session_token, csrf_token)."""
    raw_token = secrets.token_urlsafe(32)
    csrf_token = generate_csrf_token(settings.session_hours)
    session = UserSession(
        token_hash=hash_token(raw_token),
        csrf_token=csrf_token,
        user_id=user.id,
        user_agent=user_agent[:255],
        expires_at=datetime.now(timezone.utc) + timedelta(hours=settings.session_hours),
    )
    db.add(session)
    db.commit()
    return raw_token, csrf_token


def get_session_user(db: Session, raw_token: str) -> tuple[User | None, UserSession | None]:
    """Validate raw token, return (user, session) or (None, None)."""
    if not raw_token:
        return None, None
    token_hash = hash_token(raw_token)
    sess = db.execute(
        select(UserSession).where(
            UserSession.token_hash == token_hash,
            UserSession.revoked_at.is_(None),
        )
    ).scalar_one_or_none()
    if sess is None:
        return None, None
    expires = sess.expires_at
    if expires.tzinfo is None:
        expires = expires.replace(tzinfo=timezone.utc)
    if expires < datetime.now(timezone.utc):
        return None, None
    user = db.get(User, sess.user_id)
    if user is None or not user.is_active:
        return None, None
    return user, sess


def revoke_session(db: Session, raw_token: str) -> None:
    if not raw_token:
        return
    sess = db.execute(
        select(UserSession).where(UserSession.token_hash == hash_token(raw_token))
    ).scalar_one_or_none()
    if sess and sess.revoked_at is None:
        sess.revoked_at = datetime.now(timezone.utc)
        db.commit()


def revoke_all_sessions(db: Session, user_id: int) -> None:
    now = datetime.now(timezone.utc)
    db.query(UserSession).filter(
        UserSession.user_id == user_id, UserSession.revoked_at.is_(None)
    ).update({"revoked_at": now}, synchronize_session=False)
    db.commit()


def validate_password(password: str) -> list[str]:
    """Return a list of problems with the proposed password (empty = valid)."""
    problems: list[str] = []
    if len(password) < 8:
        problems.append("Password must be at least 8 characters long.")
    if len(password) > 128:
        problems.append("Password must be at most 128 characters long.")
    if password.lower() == password and not any(c.isdigit() for c in password):
        problems.append("Password must contain at least one number or uppercase letter.")
    if password.isspace() or not password.strip():
        problems.append("Password cannot be only whitespace.")
    return problems


def csrf_exception() -> HTTPException:
    return HTTPException(
        status_code=status.HTTP_403_FORBIDDEN,
        detail="CSRF validation failed. Refresh the page and try again.",
    )


def csrf_expired_exception() -> HTTPException:
    return HTTPException(
        status_code=status.HTTP_403_FORBIDDEN,
        detail="CSRF token has expired. Please refresh the page and try again.",
    )


def generate_password_reset_token(email: str, expires_in_minutes: int = 15) -> str:
    """Generate a cryptographically signed password reset token containing email, expiry timestamp and HMAC."""
    import base64
    import time

    expiry_ts = int(time.time()) + expires_in_minutes * 60
    payload = f"{email.lower().strip()}:{expiry_ts}"
    sig = hmac.new(settings.secret_key.encode("utf-8"), payload.encode("utf-8"), hashlib.sha256).hexdigest()
    raw = f"{payload}:{sig}"
    return base64.urlsafe_b64encode(raw.encode("utf-8")).decode("utf-8")


def verify_password_reset_token(token: str) -> str | None:
    """Verify reset token signature and expiration. Returns email if valid, None if invalid or expired."""
    import base64
    import time

    if not token or not token.strip():
        return None
    try:
        decoded = base64.urlsafe_b64decode(token.strip().encode("utf-8")).decode("utf-8")
        parts = decoded.rsplit(":", 2)
        if len(parts) != 3:
            return None
        email, expiry_str, sig = parts
        expiry_ts = int(expiry_str)

        # Check expiration
        if int(time.time()) > expiry_ts:
            return None  # expired

        # Verify signature
        payload = f"{email}:{expiry_str}"
        expected_sig = hmac.new(settings.secret_key.encode("utf-8"), payload.encode("utf-8"), hashlib.sha256).hexdigest()
        if not hmac.compare_digest(sig, expected_sig):
            return None

        return email.lower().strip()
    except Exception:
        return None


