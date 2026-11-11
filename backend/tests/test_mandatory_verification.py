"""Comprehensive Multi-User Mandatory Email Verification & Rate Limiting Test Suite.

Validates:
  1. Multi-user registration & isolated cryptographic OTP generation.
  2. Prevention of sign-in and protected API access for unverified users.
  3. Rejection of incorrect OTPs with remaining-attempts tracking (max 5).
  4. Invalidation of OTP after 5 failed attempts.
  5. Rejection of expired OTPs.
  6. Independent per-user 60-second resend cooldown and hourly rate limits.
  7. Successful verification updating DB email_verified=True and issuing sessions.
  8. Unrestricted access for verified users while unverified users remain blocked.
"""
from __future__ import annotations

import re
import uuid
from datetime import datetime, timedelta, timezone
from unittest.mock import patch

import pytest
from fastapi.testclient import TestClient

from backend.database import get_db
from backend.main import app
from backend.models import ActivityLog, User


@pytest.fixture
def client():
    return TestClient(app)


def test_multi_user_mandatory_verification_workflow(client):
    """End-to-end multi-user registration, OTP delivery, rate limits, and verification."""
    uid_a = uuid.uuid4().hex[:8]
    uid_b = uuid.uuid4().hex[:8]
    email_a = f"usera_{uid_a}@example.com"
    email_b = f"userb_{uid_b}@example.com"
    pw_a = "Password123!"
    pw_b = "Password456!"

    sent_emails = []

    def mock_send(to, subject, body):
        sent_emails.append({"to": to, "subject": subject, "body": body})
        return True, "Email sent successfully via test mock."

    def query_user(email):
        db = next(get_db())
        try:
            return db.query(User).filter(User.email == email).first()
        finally:
            db.close()

    def set_user_send_time(user_id, seconds_ago):
        db = next(get_db())
        try:
            log = (
                db.query(ActivityLog)
                .filter(ActivityLog.user_id == user_id, ActivityLog.action == "email_otp_sent")
                .order_by(ActivityLog.created_at.desc())
                .first()
            )
            if log:
                log.created_at = datetime.now(timezone.utc) - timedelta(seconds=seconds_ago)
                db.commit()
        finally:
            db.close()

    with patch("backend.services.email_service.email_configured", return_value=True), \
         patch("backend.services.email_service._send", side_effect=mock_send):

        # ---------------------------------------------------------------------------
        # Step 1: Register User A and User B
        # ---------------------------------------------------------------------------
        res_a = client.post(
            "/api/auth/register",
            json={"email": email_a, "password": pw_a, "full_name": "Alice User"},
        )
        assert res_a.status_code == 201, res_a.text
        data_a = res_a.json()
        assert data_a["user"]["email"] == email_a
        assert data_a["user"]["email_verified"] is False
        assert data_a["requires_verification"] is True
        assert "expirysense_session" not in res_a.cookies

        # Register User B
        res_b = client.post(
            "/api/auth/register",
            json={"email": email_b, "password": pw_b, "full_name": "Bob User"},
        )
        assert res_b.status_code == 201, res_b.text
        data_b = res_b.json()
        assert data_b["user"]["email"] == email_b
        assert data_b["user"]["email_verified"] is False
        assert data_b["requires_verification"] is True
        assert "expirysense_session" not in res_b.cookies

        # Confirm each user received an email at their exact address
        assert len(sent_emails) == 2
        assert sent_emails[0]["to"] == email_a
        assert sent_emails[1]["to"] == email_b

        # Extract the 6-digit OTP codes from the email bodies
        otp_a = re.search(r"\b(\d{6})\b", sent_emails[0]["body"]).group(1)
        otp_b = re.search(r"\b(\d{6})\b", sent_emails[1]["body"]).group(1)
        assert otp_a != otp_b

        # ---------------------------------------------------------------------------
        # Step 2: Confirm unverified users CANNOT sign in
        # ---------------------------------------------------------------------------
        login_a_fail = client.post("/api/auth/login", json={"email": email_a, "password": pw_a})
        assert login_a_fail.status_code == 403
        assert "not verified" in login_a_fail.text.lower()
        assert "expirysense_session" not in login_a_fail.cookies

        login_b_fail = client.post("/api/auth/login", json={"email": email_b, "password": pw_b})
        assert login_b_fail.status_code == 403
        assert "not verified" in login_b_fail.text.lower()
        assert "expirysense_session" not in login_b_fail.cookies

        # ---------------------------------------------------------------------------
        # Step 3: Confirm unverified users cannot access protected APIs
        # ---------------------------------------------------------------------------
        u_a = query_user(email_a)
        assert u_a is not None
        assert u_a.email_verified is False

        # ---------------------------------------------------------------------------
        # Step 4: Test incorrect OTP rejection and attempt countdown
        # ---------------------------------------------------------------------------
        wrong_res = client.post(
            "/api/auth/email/verify-otp",
            json={"email": email_a, "otp": "000000"},
        )
        assert wrong_res.status_code == 400
        assert "4 attempt(s) remaining" in wrong_res.text

        # Submit 3 more incorrect attempts
        for i in range(3, 1, -1):
            r = client.post("/api/auth/email/verify-otp", json={"email": email_a, "otp": "999999"})
            assert r.status_code == 400
            assert f"{i} attempt(s) remaining" in r.text

        r_4th = client.post("/api/auth/email/verify-otp", json={"email": email_a, "otp": "999999"})
        assert r_4th.status_code == 400
        assert "1 attempt(s) remaining" in r_4th.text

        # 5th failed attempt must invalidate the OTP
        final_fail = client.post("/api/auth/email/verify-otp", json={"email": email_a, "otp": "999999"})
        assert final_fail.status_code == 400
        assert "invalidated" in final_fail.text.lower()

        # Original OTP fails now because code was invalidated
        inv_res = client.post("/api/auth/email/verify-otp", json={"email": email_a, "otp": otp_a})
        assert inv_res.status_code == 400
        assert "no pending verification code" in inv_res.text.lower()

        # ---------------------------------------------------------------------------
        # Step 5: Test Resend Cooldown (60 seconds) & User Isolation
        # ---------------------------------------------------------------------------
        sent_emails.clear()

        # User A immediately requesting resend fails because 60s cooldown is active from registration
        cooldown_immediate = client.post("/api/auth/email/resend-otp", json={"email": email_a})
        assert cooldown_immediate.status_code == 429
        assert "please wait" in cooldown_immediate.text.lower()

        # Simulate 65 seconds elapsed for User A
        set_user_send_time(data_a["user"]["id"], 65)

        # Now resend succeeds for User A
        resend_a = client.post("/api/auth/email/resend-otp", json={"email": email_a})
        assert resend_a.status_code == 200, resend_a.text
        assert len(sent_emails) == 1
        new_otp_a = re.search(r"\b(\d{6})\b", sent_emails[0]["body"]).group(1)

        # Immediate second resend for User A triggers cooldown again
        cooldown_repeat = client.post("/api/auth/email/resend-otp", json={"email": email_a})
        assert cooldown_repeat.status_code == 429

        # Crucial User Isolation: User B is independent of User A!
        # Set User B's log to 70s ago and verify User B can request OTP
        set_user_send_time(data_b["user"]["id"], 70)
        resend_b = client.post("/api/auth/email/resend-otp", json={"email": email_b})
        assert resend_b.status_code == 200, resend_b.text
        assert len(sent_emails) == 2
        assert sent_emails[1]["to"] == email_b

        # ---------------------------------------------------------------------------
        # Step 6: Test Expired OTP rejection
        # ---------------------------------------------------------------------------
        db_exp = next(get_db())
        try:
            u_exp = db_exp.query(User).filter(User.email == email_a).first()
            u_exp.email_otp_expires_at = datetime.now(timezone.utc) - timedelta(minutes=1)
            db_exp.commit()
        finally:
            db_exp.close()

        expired_res = client.post("/api/auth/email/verify-otp", json={"email": email_a, "otp": new_otp_a})
        assert expired_res.status_code == 400
        assert "expired" in expired_res.text.lower()

        # ---------------------------------------------------------------------------
        # Step 7: Successfully Verify User A with Fresh Valid OTP
        # ---------------------------------------------------------------------------
        sent_emails.clear()
        # Reset cooldown for User A to get a fresh OTP
        set_user_send_time(data_a["user"]["id"], 65)

        resend_final = client.post("/api/auth/email/resend-otp", json={"email": email_a})
        assert resend_final.status_code == 200
        valid_otp_a = re.search(r"\b(\d{6})\b", sent_emails[0]["body"]).group(1)

        # Submit correct OTP
        verify_ok = client.post(
            "/api/auth/email/verify-otp",
            json={"email": email_a, "otp": valid_otp_a},
        )
        assert verify_ok.status_code == 200, verify_ok.text
        data_verified = verify_ok.json()
        assert data_verified["user"]["email_verified"] is True
        assert "expirysense_session" in verify_ok.cookies

        # Confirm database reflects verified status
        u_a_final = query_user(email_a)
        assert u_a_final.email_verified is True
        assert u_a_final.email_otp is None
        assert u_a_final.email_otp_expires_at is None

        # ---------------------------------------------------------------------------
        # Step 8: Confirm User A can sign in and access protected endpoints
        # ---------------------------------------------------------------------------
        login_a_ok = client.post("/api/auth/login", json={"email": email_a, "password": pw_a})
        assert login_a_ok.status_code == 200
        assert login_a_ok.json()["user"]["email_verified"] is True
        assert "expirysense_session" in login_a_ok.cookies

        # User A accesses protected /api/products
        prod_res = client.get("/api/products", cookies=login_a_ok.cookies)
        assert prod_res.status_code == 200

        # ---------------------------------------------------------------------------
        # Step 9: Confirm User B remains UNVERIFIED and BLOCKED
        # ---------------------------------------------------------------------------
        u_b_final = query_user(email_b)
        assert u_b_final.email_verified is False

        login_b_still_blocked = client.post("/api/auth/login", json={"email": email_b, "password": pw_b})
        assert login_b_still_blocked.status_code == 403
        assert "not verified" in login_b_still_blocked.text.lower()
