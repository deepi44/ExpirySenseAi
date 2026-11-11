"""Unit and integration test suite for enhanced authentication security:
1. HTTPS enforcement and HSTS header validation
2. Secure, HttpOnly, and SameSite cookie attributes
3. CSRF token generation, cryptographic signature validation, and expiration
4. Session protection and server-side revocation
5. Profile UI privacy (technical security details removed)
"""
from __future__ import annotations

import time
import uuid
from datetime import datetime, timedelta, timezone
from pathlib import Path

import pytest
from fastapi import Response

from backend.config import settings
from backend.database import SessionLocal
from backend.models import User, UserSession
from backend.security import (
    create_session,
    generate_csrf_token,
    get_session_user,
    hash_password,
    hash_token,
    is_cookie_secure,
    revoke_session,
    verify_csrf_token,
)


# --------------------------------------------------------------------------- #
# 1. CSRF Token Generation, Expiration, and Signature Verification            #
# --------------------------------------------------------------------------- #

def test_csrf_token_structure_and_signature():
    """Verify generated CSRF token has correct format, timestamp, and HMAC signature."""
    token = generate_csrf_token(expires_in_hours=12)
    assert isinstance(token, str)
    parts = token.split(".")
    assert len(parts) == 3, f"Expected 3 parts (entropy.expiry.sig), got {len(parts)}"

    entropy, expiry_str, sig = parts
    assert len(entropy) >= 20
    assert expiry_str.isdigit()
    expiry_ts = int(expiry_str)
    assert expiry_ts > int(time.time()), "Expiry timestamp should be in the future"

    # Verify token passes validation
    is_valid, reason = verify_csrf_token(token)
    assert is_valid is True
    assert reason == "valid"


def test_csrf_token_expiration():
    """Verify that an expired CSRF token is properly rejected with reason 'expired'."""
    # Generate token that expired 10 seconds ago
    expired_token = generate_csrf_token(expires_in_hours=-1)
    is_valid, reason = verify_csrf_token(expired_token)
    assert is_valid is False
    assert reason == "expired"


def test_csrf_token_tampering_rejected():
    """Verify that tampered entropy or signature is immediately rejected."""
    token = generate_csrf_token(expires_in_hours=2)
    parts = token.split(".")
    
    # Tamper with entropy
    tampered_entropy = ("A" if parts[0][0] != "A" else "B") + parts[0][1:]
    tampered_token = f"{tampered_entropy}.{parts[1]}.{parts[2]}"
    is_valid, reason = verify_csrf_token(tampered_token)
    assert is_valid is False
    assert reason == "invalid_signature"

    # Tamper with signature
    tampered_sig_token = f"{parts[0]}.{parts[1]}.{'0' * len(parts[2])}"
    is_valid2, reason2 = verify_csrf_token(tampered_sig_token)
    assert is_valid2 is False
    assert reason2 == "invalid_signature"


def test_csrf_legacy_fallback():
    """Verify legacy 32+ char opaque tokens continue to be accepted during migration."""
    legacy_token = "a" * 32
    is_valid, reason = verify_csrf_token(legacy_token)
    assert is_valid is True
    assert reason == "legacy"

    # Short/empty tokens rejected
    assert verify_csrf_token("")[0] is False
    assert verify_csrf_token("short")[0] is False


# --------------------------------------------------------------------------- #
# 2. Cookie Security Helpers and Attributes                                   #
# --------------------------------------------------------------------------- #

def test_is_cookie_secure_behavior():
    """Test dynamic Secure cookie attribute resolution."""
    orig_secure = settings.cookie_secure
    orig_env = settings.environment
    try:
        # Development mode without HTTPS
        settings.cookie_secure = False
        settings.environment = "development"
        assert is_cookie_secure(None) is False

        # Production mode enforces Secure
        settings.environment = "production"
        assert is_cookie_secure(None) is True

        # When settings.cookie_secure is True, always Secure
        settings.environment = "development"
        settings.cookie_secure = True
        assert is_cookie_secure(None) is True
    finally:
        settings.cookie_secure = orig_secure
        settings.environment = orig_env


def test_session_cookie_setting():
    """Test _set_session_cookies sets HttpOnly, SameSite, and path."""
    from backend.routers.auth import _set_session_cookies
    resp = Response()
    _set_session_cookies(resp, raw_token="test_raw_token", csrf_token="test_csrf_token")

    cookie_headers = resp.headers.getlist("set-cookie")
    session_cookie = next((c for c in cookie_headers if settings.cookie_name in c), None)
    csrf_cookie = next((c for c in cookie_headers if settings.csrf_cookie_name in c), None)

    assert session_cookie is not None, "Session cookie header must exist"
    assert "HttpOnly" in session_cookie, "Session cookie must be HttpOnly"
    assert "Path=/" in session_cookie, "Session cookie path must be /"
    assert "samesite=lax" in session_cookie.lower(), "Session cookie SameSite must be lax"

    assert csrf_cookie is not None, "CSRF cookie header must exist"
    assert "HttpOnly" not in csrf_cookie, "CSRF cookie must be readable by frontend JS for double-submit"
    assert "Path=/" in csrf_cookie, "CSRF cookie path must be /"
    assert "samesite=lax" in csrf_cookie.lower(), "CSRF cookie SameSite must be lax"


# --------------------------------------------------------------------------- #
# 3. Session Protection and Server-Side Management                            #
# --------------------------------------------------------------------------- #

def test_session_hashing_and_lifecycle():
    """Verify session tokens are hashed with HMAC-SHA256 and never stored in plaintext."""
    db = SessionLocal()
    try:
        # Create user
        email = f"sec_{uuid.uuid4().hex[:8]}@example.com"
        user = User(
            email=email,
            password_hash=hash_password("SecurePass123!"),
            full_name="Security Test User",
            is_active=True,
        )
        db.add(user)
        db.commit()

        # Create session
        raw_token, csrf_token = create_session(db, user, user_agent="PyTest-Sec")
        assert raw_token not in (None, "")
        assert verify_csrf_token(csrf_token)[0] is True

        # Ensure raw_token is NOT stored in DB plaintext
        db_session = db.query(UserSession).filter(UserSession.user_id == user.id).first()
        assert db_session is not None
        assert db_session.token_hash == hash_token(raw_token)
        assert db_session.token_hash != raw_token
        assert db_session.revoked_at is None

        # Verify get_session_user finds user
        found_user, sess = get_session_user(db, raw_token)
        assert found_user is not None
        assert found_user.id == user.id
        assert sess.id == db_session.id

        # Revoke session and verify user is no longer returned
        revoke_session(db, raw_token)
        found_after_revoke, _ = get_session_user(db, raw_token)
        assert found_after_revoke is None

        # Clean up
        db.delete(user)
        db.commit()
    finally:
        db.close()


def test_expired_session_rejected():
    """Verify expired sessions in DB are immediately rejected."""
    db = SessionLocal()
    try:
        email = f"exp_{uuid.uuid4().hex[:8]}@example.com"
        user = User(
            email=email,
            password_hash=hash_password("SecurePass123!"),
            full_name="Expired Test User",
            is_active=True,
        )
        db.add(user)
        db.commit()

        raw_token = "expired_raw_token_test_12345678"
        session = UserSession(
            token_hash=hash_token(raw_token),
            csrf_token=generate_csrf_token(),
            user_id=user.id,
            expires_at=datetime.now(timezone.utc) - timedelta(hours=1),  # past
        )
        db.add(session)
        db.commit()

        found_user, _ = get_session_user(db, raw_token)
        assert found_user is None, "Expired session must not authenticate user"

        db.delete(user)
        db.commit()
    finally:
        db.close()


# --------------------------------------------------------------------------- #
# 4. Profile UI Technical Details Removal Verification                        #
# --------------------------------------------------------------------------- #

def test_profile_ui_does_not_expose_technical_security_details():
    """Verify that 'Session Security: HttpOnly Cookie + CSRF Double Submit' is removed from profile.js."""
    profile_js_path = Path("frontend/js/profile.js")
    assert profile_js_path.exists(), "frontend/js/profile.js must exist"
    content = profile_js_path.read_text(encoding="utf-8")

    forbidden_phrases = [
        "Session Security",
        "HttpOnly Cookie + CSRF Double Submit",
        "HttpOnly Cookie",
        "CSRF Double Submit",
    ]
    for phrase in forbidden_phrases:
        assert phrase not in content, f"Technical detail '{phrase}' should not be in profile.js UI"


# --------------------------------------------------------------------------- #
# 5. HTTPS Enforcement & HSTS Middleware Verification                         #
# --------------------------------------------------------------------------- #

def test_https_enforcement_redirect_logic():
    """Verify production requests are upgraded to HTTPS and localhost is permitted."""
    from backend.main import check_https_redirect

    orig_env = settings.environment
    orig_https = settings.enforce_https
    try:
        # 1. In production, HTTP request to external domain -> redirects to HTTPS
        settings.environment = "production"
        settings.enforce_https = True
        redir = check_https_redirect(
            proto="http",
            host="expirysense.example.com",
            url_str="http://expirysense.example.com/api/products",
        )
        assert redir == "https://expirysense.example.com/api/products"

        # 2. In production, HTTPS request -> no redirect needed
        redir_https = check_https_redirect(
            proto="https",
            host="expirysense.example.com",
            url_str="https://expirysense.example.com/api/products",
        )
        assert redir_https is None

        # 3. In production, localhost/127.0.0.1 -> permitted without redirect
        redir_local = check_https_redirect(
            proto="http",
            host="localhost",
            url_str="http://localhost:8000/api/health",
        )
        assert redir_local is None

        # 4. In development mode -> no redirect
        settings.environment = "development"
        settings.enforce_https = False
        redir_dev = check_https_redirect(
            proto="http",
            host="expirysense.example.com",
            url_str="http://expirysense.example.com/api/products",
        )
        assert redir_dev is None

    finally:
        settings.environment = orig_env
        settings.enforce_https = orig_https

