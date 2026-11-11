"""Verification test suite for ExpirySense AI:
- Email registration (phone is optional, email required)
- Email OTP verification lifecycle, hashing, expiry, rate-limiting
- Secure Forgot Password, timed token verification and session revocation
- Email notification preferences, channel status and reminder processing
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
os.environ["SMTP_ENABLED"] = "true"
os.environ["SMTP_TEST_MODE"] = "true"

for suffix in ("", "-wal", "-shm"):
    Path(str(TEST_DB) + suffix).unlink(missing_ok=True)

from backend.main import app
from backend.config import settings
from backend.database import Base, SessionLocal, engine
from backend.models import User, UserSettings, Notification, ReminderDelivery
from backend.security import (
    generate_password_reset_token, verify_password_reset_token,
    hash_password, verify_password
)
from backend.services import email_service
from backend.services.reminder_service import process_reminders

client = TestClient(app, raise_server_exceptions=False)


@pytest.fixture(autouse=True)
def _mock_email_provider():
    from unittest.mock import patch
    with patch("backend.services.email_service.email_configured", return_value=True), \
         patch("backend.services.email_service._send", return_value=(True, "Email accepted by test SMTP mock.")):
        yield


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


def test_registration_email_required_phone_optional():
    """Verify registration requires a valid email and password; phone is optional."""
    uid = uuid.uuid4().hex[:8]
    email = f"user_{uid}@example.com"

    # 1. Registration without phone succeeds
    r_ok = client.post("/api/auth/register", json={
        "email": email, "password": "ValidPassword123!", "full_name": "Email Only User"
    })
    assert r_ok.status_code == 201
    user_data = r_ok.json()["user"]
    assert user_data["email"] == email
    assert user_data.get("email_verified") is False
    assert user_data.get("phone") is None

    # 2. Duplicate email -> 409
    r_dup = client.post("/api/auth/register", json={
        "email": email, "password": "ValidPassword123!", "full_name": "Duplicate User"
    })
    assert r_dup.status_code == 409
    assert "email" in r_dup.text.lower()


def test_email_otp_lifecycle_and_verification():
    """Verify email OTP generation, HMAC storage, verification, and replay protection."""
    uid = uuid.uuid4().hex[:8]
    email = f"otp_user_{uid}@example.com"

    r_reg = client.post("/api/auth/register", json={
        "email": email, "password": "ValidPassword123!", "full_name": "OTP User"
    })
    assert r_reg.status_code == 201
    cookies = {
        "expirysense_session": r_reg.cookies.get("expirysense_session"),
        "expirysense_csrf": r_reg.cookies.get("expirysense_csrf") or r_reg.json().get("csrf_token")
    }

    # 1. Registration automatically dispatches initial OTP; verify HMAC hash in DB
    db = SessionLocal()
    u = db.query(User).filter(User.email == email).first()
    assert u.email_otp is not None
    assert len(u.email_otp) == 64
    assert u.email_verified is False
    db.close()

    # 2. Immediate resend within 60s -> 429 rate limit cooldown
    r_cooldown = client.post("/api/auth/email/send-otp", json={}, cookies=cookies)
    assert r_cooldown.status_code == 429

    # 3. Simulate cooldown elapsed (advance timestamp so >60s elapsed)
    db = SessionLocal()
    u = db.query(User).filter(User.email == email).first()
    u.email_otp_expires_at = datetime.now(timezone.utc) + timedelta(minutes=8)
    db.commit()
    db.close()

    r_send = client.post("/api/auth/email/send-otp", json={}, cookies=cookies)
    assert r_send.status_code == 200
    assert "Verification code sent" in r_send.json()["message"]

    # 3. Wrong OTP -> 400
    r_verify_bad = client.post("/api/auth/email/verify-otp", json={"otp": "000000"}, cookies=cookies)
    assert r_verify_bad.status_code == 400

    # 4. Generate matching test OTP
    test_otp = "739102"
    db = SessionLocal()
    u = db.query(User).filter(User.email == email).first()
    u.email_otp = email_service.hash_otp(test_otp)
    u.email_otp_expires_at = datetime.now(timezone.utc) + timedelta(minutes=10)
    db.commit()
    db.close()

    # 5. Successful verification
    r_verify_ok = client.post("/api/auth/email/verify-otp", json={"otp": test_otp}, cookies=cookies)
    assert r_verify_ok.status_code == 200
    assert r_verify_ok.json()["email_verified"] is True

    # Check database state
    db = SessionLocal()
    u = db.query(User).filter(User.email == email).first()
    assert u.email_verified is True
    assert u.email_otp is None  # cleared on successful verify
    db.close()

    # 6. Replay protection: cannot reuse already verified OTP
    r_reuse = client.post("/api/auth/email/verify-otp", json={"otp": test_otp}, cookies=cookies)
    assert r_reuse.status_code == 400


def test_forgot_password_and_token_recovery():
    """Verify forgot-password enumeration safety, token expiration, and password reset."""
    uid = uuid.uuid4().hex[:8]
    email = f"recover_user_{uid}@example.com"
    old_pw = "OldPassword123!"
    new_pw = "NewSecurePassword456!"

    # Register user
    r_reg = client.post("/api/auth/register", json={
        "email": email, "password": old_pw, "full_name": "Recover User"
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


def test_email_settings_and_notification_channels():
    """Verify notification channels endpoint reports email status and no SMS channel."""
    uid = uuid.uuid4().hex[:8]
    email = f"pref_user_{uid}@example.com"

    r_reg = client.post("/api/auth/register", json={
        "email": email, "password": "ValidPassword123!", "full_name": "Channel User"
    })
    assert r_reg.status_code == 201
    cookies = {
        "expirysense_session": r_reg.cookies.get("expirysense_session"),
        "expirysense_csrf": r_reg.cookies.get("expirysense_csrf") or r_reg.json().get("csrf_token")
    }

    # 1. Query notification channels - should only have email, no sms
    r_chan = client.get("/api/settings/notification-channels", cookies=cookies)
    assert r_chan.status_code == 200
    channels = r_chan.json()
    assert "email" in channels
    assert "sms" not in channels
    assert channels["email"]["recipient"] == email

    # 2. Update settings with email reminder preferences
    r_patch = client.patch("/api/settings", json={
        "email_reminders_enabled": True,
        "inapp_notifications": True
    }, cookies=cookies, headers={"X-CSRF-Token": cookies["expirysense_csrf"]})
    assert r_patch.status_code == 200
    s_data = r_patch.json()
    assert s_data["email_reminders_enabled"] is True

    # 3. Verify reminder processing executes cleanly
    db = SessionLocal()
    result = process_reminders(db)
    assert isinstance(result, dict)
    db.close()
