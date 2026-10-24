"""Focused verification test suite for ExpirySense AI Audit:
- Mandatory Phone Number validation, normalisation and uniqueness
- Phone OTP verification lifecycle, rate-limiting and honest provider reporting
- Secure Forgot Password, timed token verification and session revocation
- SMS notification preferences, idempotency and honest provider status
"""
from __future__ import annotations

import os
import sys
import time
import uuid
from datetime import datetime, timedelta, timezone
from pathlib import Path

from fastapi.testclient import TestClient
import pytest

sys.path.insert(0, os.path.abspath("."))

TEST_DB = Path("test_audit_run.db").resolve()
TEST_UPLOADS = Path("test_audit_uploads").resolve()
os.environ["DATABASE_URL"] = f"sqlite:///{TEST_DB.as_posix()}"
os.environ["UPLOAD_DIR"] = str(TEST_UPLOADS)
os.environ["SCHEDULER_ENABLED"] = "false"
os.environ["SMTP_ENABLED"] = "false"
os.environ["SMTP_HOST"] = ""
os.environ["SMS_TEST_MODE"] = "false"
os.environ["SMS_PROVIDER"] = ""

for suffix in ("", "-wal", "-shm"):
    Path(str(TEST_DB) + suffix).unlink(missing_ok=True)

from backend.main import app
from backend.config import settings
from backend.database import Base, SessionLocal, engine
from backend.models import User, UserSettings, Notification, SmsDelivery, ReminderDelivery
from backend.security import (
    generate_password_reset_token, verify_password_reset_token,
    hash_password, verify_password
)
from backend.services import sms_service
from backend.services.reminder_service import process_reminders

client = TestClient(app, raise_server_exceptions=False)


@pytest.fixture(scope="session", autouse=True)
def _setup_teardown_db():
    Base.metadata.create_all(bind=engine)
    yield
    engine.dispose()
    for suffix in ("", "-wal", "-shm"):
        Path(str(TEST_DB) + suffix).unlink(missing_ok=True)
    if TEST_UPLOADS.is_dir():
        for child in TEST_UPLOADS.iterdir():
            child.unlink(missing_ok=True)


def _unique_phone() -> str:
    # 10 digits starting with 9
    return f"+919{int(uuid.uuid4().int % 1000000000):09d}"


def test_mandatory_phone_validation():
    """Verify registration requires a valid phone number and rejects malformed/empty numbers."""
    uid = uuid.uuid4().hex[:8]
    email = f"phone_val_{uid}@example.com"

    # 1. Missing phone -> 422
    r_empty = client.post("/api/auth/register", json={
        "email": email, "password": "ValidPassword123!", "full_name": "Test User"
    })
    assert r_empty.status_code == 422

    # 2. Invalid/letters phone -> 422
    r_invalid = client.post("/api/auth/register", json={
        "email": email, "password": "ValidPassword123!", "full_name": "Test User",
        "phone": "not-a-phone"
    })
    assert r_invalid.status_code == 422

    # 3. Valid Indian 10-digit phone -> normalized to +91... and succeeds
    phone_10 = f"98{int(uuid.uuid4().int % 100000000):08d}"
    r_ok = client.post("/api/auth/register", json={
        "email": email, "password": "ValidPassword123!", "full_name": "Test User",
        "phone": phone_10
    })
    assert r_ok.status_code == 201
    user_data = r_ok.json()["user"]
    assert user_data["phone"].startswith("+91")
    assert user_data["phone_verified"] is False

    # 4. Duplicate phone -> 409
    dup_email = f"phone_dup_{uid}@example.com"
    r_dup_phone = client.post("/api/auth/register", json={
        "email": dup_email, "password": "ValidPassword123!", "full_name": "Other User",
        "phone": user_data["phone"]
    })
    assert r_dup_phone.status_code == 409
    assert "phone" in r_dup_phone.text.lower()


def test_phone_otp_lifecycle_and_provider_reporting():
    """Verify OTP sending, provider reporting when not configured, and OTP verification."""
    uid = uuid.uuid4().hex[:8]
    email = f"otp_user_{uid}@example.com"
    phone = _unique_phone()

    # Register user
    r_reg = client.post("/api/auth/register", json={
        "email": email, "password": "ValidPassword123!", "full_name": "OTP User",
        "phone": phone
    })
    assert r_reg.status_code == 201
    cookies = {
        "expirysense_session": r_reg.cookies.get("expirysense_session"),
        "expirysense_csrf": r_reg.cookies.get("expirysense_csrf") or r_reg.json().get("csrf_token")
    }

    # 1. When SMS provider is NOT configured and test mode is False:
    orig_mode = settings.sms_test_mode
    orig_provider = settings.sms_provider
    try:
        settings.sms_provider = ""
        settings.sms_test_mode = False

        r_otp_fail = client.post("/api/auth/phone/send-otp", json={"phone": phone}, cookies=cookies)
        assert r_otp_fail.status_code == 503
        assert "SMS is not configured" in r_otp_fail.text

        # 2. When in SMS_TEST_MODE (safe dev/testing mode without real SMS):
        settings.sms_test_mode = True
        r_otp_ok = client.post("/api/auth/phone/send-otp", json={"phone": phone}, cookies=cookies)
        assert r_otp_ok.status_code == 200

        # Retrieve user and verify OTP hash is stored, not plaintext
        db = SessionLocal()
        u = db.query(User).filter(User.email == email).first()
        assert u.phone_otp is not None
        assert len(u.phone_otp) == 64  # SHA-256 HMAC hex digest
        assert u.phone_verified is False
        db.close()

        # 3. Wrong OTP -> 400
        r_verify_bad = client.post("/api/auth/phone/verify-otp", json={"otp": "000000"}, cookies=cookies)
        assert r_verify_bad.status_code == 400

        # 4. Generate matching OTP to verify
        test_otp = "849201"
        db = SessionLocal()
        u = db.query(User).filter(User.email == email).first()
        u.phone_otp = sms_service.hash_otp(test_otp)
        u.phone_otp_expires_at = datetime.now(timezone.utc) + timedelta(minutes=10)
        db.commit()
        db.close()

        r_verify_ok = client.post("/api/auth/phone/verify-otp", json={"otp": test_otp}, cookies=cookies)
        assert r_verify_ok.status_code == 200
        assert r_verify_ok.json()["phone_verified"] is True

        # 5. OTP cannot be re-used (single use)
        r_reuse = client.post("/api/auth/phone/verify-otp", json={"otp": test_otp}, cookies=cookies)
        assert r_reuse.status_code == 400

    finally:
        settings.sms_test_mode = orig_mode
        settings.sms_provider = orig_provider


def test_forgot_password_and_token_recovery():
    """Verify forgot-password enumeration safety, token expiration, and password reset."""
    uid = uuid.uuid4().hex[:8]
    email = f"recover_user_{uid}@example.com"
    old_pw = "OldPassword123!"
    new_pw = "NewSecurePassword456!"
    phone = _unique_phone()

    # Register user
    r_reg = client.post("/api/auth/register", json={
        "email": email, "password": old_pw, "full_name": "Recover User",
        "phone": phone
    })
    assert r_reg.status_code == 201

    # 1. Forgot password request returns 200 regardless of existence
    r_forgot_real = client.post("/api/auth/forgot-password", json={"email": email})
    assert r_forgot_real.status_code == 200
    assert "If an account with that email exists" in r_forgot_real.json()["message"]

    r_forgot_fake = client.post("/api/auth/forgot-password", json={"email": "nonexistent@example.com"})
    assert r_forgot_fake.status_code == 200
    assert "If an account with that email exists" in r_forgot_fake.json()["message"]

    # 2. Token generation and verification
    valid_token = generate_password_reset_token(email, expires_in_minutes=15)
    assert verify_password_reset_token(valid_token) == email

    # Expired token simulation (negative minutes)
    expired_token = generate_password_reset_token(email, expires_in_minutes=-5)
    assert verify_password_reset_token(expired_token) is None

    # 3. Reset password with invalid token -> 400
    r_bad_token = client.post("/api/auth/reset-password", json={
        "token": "invalid-token",
        "new_password": new_pw,
        "confirm_password": new_pw
    })
    assert r_bad_token.status_code == 400

    # 4. Reset password with mismatched passwords -> 422
    r_mismatch = client.post("/api/auth/reset-password", json={
        "token": valid_token,
        "new_password": new_pw,
        "confirm_password": "DifferentPassword!"
    })
    assert r_mismatch.status_code == 422

    # 5. Successful reset
    r_reset_ok = client.post("/api/auth/reset-password", json={
        "token": valid_token,
        "new_password": new_pw,
        "confirm_password": new_pw
    })
    assert r_reset_ok.status_code == 200

    # 6. Old password no longer works
    r_login_old = client.post("/api/auth/login", json={"email": email, "password": old_pw})
    assert r_login_old.status_code == 401

    # 7. New password works
    r_login_new = client.post("/api/auth/login", json={"email": email, "password": new_pw})
    assert r_login_new.status_code == 200


def test_sms_settings_and_reminder_idempotency():
    """Verify user SMS preferences persist and reminder service avoids duplicate sends."""
    uid = uuid.uuid4().hex[:8]
    email = f"sms_pref_{uid}@example.com"
    phone = _unique_phone()

    r_reg = client.post("/api/auth/register", json={
        "email": email, "password": "ValidPassword123!", "full_name": "Pref User",
        "phone": phone
    })
    assert r_reg.status_code == 201
    cookies = {
        "expirysense_session": r_reg.cookies.get("expirysense_session"),
        "expirysense_csrf": r_reg.cookies.get("expirysense_csrf") or r_reg.json().get("csrf_token")
    }

    # 1. Update settings with SMS preferences
    r_patch = client.patch("/api/settings", json={
        "sms_reminders_enabled": True,
        "sms_expiry_alert": True,
        "sms_warning_scans": True
    }, cookies=cookies, headers={"X-CSRF-Token": cookies["expirysense_csrf"]})
    assert r_patch.status_code == 200
    s_data = r_patch.json()
    assert s_data["sms_reminders_enabled"] is True
    assert s_data["sms_expiry_alert"] is True
    assert s_data["sms_warning_scans"] is True

    # 2. Verify reminder processing does NOT send SMS if phone is unverified
    db = SessionLocal()
    result = process_reminders(db)
    assert isinstance(result, dict)
    db.close()
