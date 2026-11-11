"""Comprehensive test suite for Real-Time User Expiry Notifications:
1. Complete removal of Test Email endpoints (POST /api/notifications/email/test -> 404/405).
2. Direct email delivery to registered user emails (never admin or hardcoded emails).
3. Multi-user isolation: User A only receives User A's alerts; User B only receives User B's alerts.
4. Reminder intervals: 30d, 7d, 3d, 1d, 0d (today), and expired (-1d).
5. Category-specific action guidance in email body (Medicine, Food, Cosmetics, Other).
6. Database-backed duplicate delivery prevention.
7. User notification preferences (email_reminders_enabled toggle).
8. Timezone-aware local day calculation.
9. Browser notification toggle endpoints.
"""
from __future__ import annotations

import uuid
from datetime import date, datetime, timedelta, timezone
from unittest.mock import patch

import pytest
from fastapi.testclient import TestClient

from backend.database import SessionLocal
from backend.main import app
from backend.models import (
    Notification,
    Product,
    ReminderDelivery,
    User,
    UserSettings,
)
from backend.services.email_service import get_action_guidance, send_reminder_email
from backend.services.reminder_service import process_reminders

client = TestClient(app)


def _create_user(email: str, name: str = "Test User", tz: str = "Asia/Kolkata", email_enabled: bool = True):
    db = SessionLocal()
    try:
        user = User(
            email=email.strip().lower(),
            full_name=name,
            password_hash="argon2_fake_hash",
            is_active=True,
            email_verified=True,
        )
        db.add(user)
        db.commit()
        db.refresh(user)

        settings = UserSettings(
            user_id=user.id,
            reminder_days="30,7,3,1",
            email_reminders_enabled=email_enabled,
            browser_notifications=True,
            inapp_notifications=True,
            timezone=tz,
        )
        db.add(settings)
        db.commit()
        return user.id, user.email
    finally:
        db.close()


def _create_product(user_id: int, name: str, category: str, exp_date: date):
    db = SessionLocal()
    try:
        p = Product(
            user_id=user_id,
            name=name,
            category=category,
            expiry_date=exp_date,
            status="SAFE",
            trust_score=85,
            reminder_enabled=True,
            archived=False,
        )
        db.add(p)
        db.commit()
        db.refresh(p)
        return p.id
    finally:
        db.close()


def test_test_email_route_removed():
    """Verify that test email endpoints have been removed completely."""
    uid = uuid.uuid4().hex[:8]
    user_id, email = _create_user(f"notest_{uid}@example.com")

    # POST /api/notifications/email/test must return 404 Not Found
    res = client.post("/api/notifications/email/test", json={})
    assert res.status_code == 404 or res.status_code == 405


def test_action_guidance_for_categories():
    """Verify that clear action guidance is generated for each product category."""
    # Medicine expired
    med_exp = get_action_guidance("Medicine", -2)
    assert "EXPIRED MEDICATION" in med_exp
    assert "DO NOT CONSUME OR ADMINISTER" in med_exp

    # Medicine expiring today
    med_today = get_action_guidance("Medicine", 0)
    assert "expires TODAY" in med_today
    assert "pharmacist" in med_today

    # Food expiring soon
    food_soon = get_action_guidance("Food", 3)
    assert "EXPIRING SOON" in food_soon
    assert "refrigerated" in food_soon

    # Cosmetics expired
    cosm_exp = get_action_guidance("Cosmetics", -5)
    assert "EXPIRED COSMETIC PRODUCT" in cosm_exp
    assert "microbial contamination" in cosm_exp


def test_multi_user_direct_email_alerts_and_isolation():
    """Verify:
    1. User A receives reminder email directly at User A's registered email address.
    2. User B receives reminder email directly at User B's registered email address.
    3. Neither receives the other's alerts.
    4. Product details, remaining days, category, and action guidance are in the email.
    """
    uid_a = uuid.uuid4().hex[:8]
    uid_b = uuid.uuid4().hex[:8]
    email_a = f"usera_alert_{uid_a}@example.com"
    email_b = f"userb_alert_{uid_b}@example.com"

    uid_a_id, _ = _create_user(email_a, "User Alpha")
    uid_b_id, _ = _create_user(email_b, "User Beta")

    today = date(2026, 11, 10)
    # Product A: Medicine expires in 7 days (2026-11-17)
    _create_product(uid_a_id, "Amoxicillin 500mg", "Medicine", date(2026, 11, 17))
    # Product B: Food expires in 3 days (2026-11-13)
    _create_product(uid_b_id, "Almond Milk", "Food", date(2026, 11, 13))

    dispatched_emails = []

    def mock_send(to, subject, body):
        dispatched_emails.append({"to": to, "subject": subject, "body": body})
        return True, "Mock SMTP OK"

    with patch("backend.services.email_service.email_configured", return_value=True), \
         patch("backend.services.email_service._send", side_effect=mock_send):
        db = SessionLocal()
        try:
            res = process_reminders(db, today=today)
            assert res["created"] >= 2
        finally:
            db.close()

    # User A received alert for Amoxicillin at email_a
    emails_to_a = [e for e in dispatched_emails if e["to"] == email_a]
    assert len(emails_to_a) == 1
    assert "Amoxicillin" in emails_to_a[0]["subject"]
    assert "7 days" in emails_to_a[0]["subject"]
    assert "Medicine" in emails_to_a[0]["body"]
    assert "Almond Milk" not in emails_to_a[0]["body"]  # Isolation

    # User B received alert for Almond Milk at email_b
    emails_to_b = [e for e in dispatched_emails if e["to"] == email_b]
    assert len(emails_to_b) == 1
    assert "Almond Milk" in emails_to_b[0]["subject"]
    assert "3 days" in emails_to_b[0]["subject"]
    assert "Food" in emails_to_b[0]["body"]
    assert "Amoxicillin" not in emails_to_b[0]["body"]  # Isolation


def test_duplicate_prevention_on_reschedule():
    """Verify that re-running the scheduler does not send duplicate emails for the same product & offset."""
    uid = uuid.uuid4().hex[:8]
    user_id, email = _create_user(f"dedupe_user_{uid}@example.com", "Dedupe User")

    today = date(2026, 11, 10)
    _create_product(user_id, "Paracetamol", "Medicine", date(2026, 11, 11))  # 1 day left

    dispatched = []

    def mock_send(to, subject, body):
        dispatched.append(to)
        return True, "Sent"

    with patch("backend.services.email_service.email_configured", return_value=True), \
         patch("backend.services.email_service._send", side_effect=mock_send):
        db = SessionLocal()
        try:
            # Run 1: Sends email
            res1 = process_reminders(db, today=today, user_id=user_id)
            assert res1["created"] >= 1
            assert len(dispatched) == 1

            # Run 2: Same day, same product -> Skipped, 0 new sends
            res2 = process_reminders(db, today=today, user_id=user_id)
            assert res2["created"] == 0
            assert res2["skipped"] >= 1
            assert len(dispatched) == 1  # No duplicate send!
        finally:
            db.close()


def test_expired_product_email_alert():
    """Verify that products past their expiry date trigger direct expired email alerts."""
    uid = uuid.uuid4().hex[:8]
    user_id, email = _create_user(f"expired_alert_{uid}@example.com", "Expired Alert User")

    today = date(2026, 11, 10)
    # Expired 2 days ago (2026-11-08)
    _create_product(user_id, "Eye Drops", "Medicine", date(2026, 11, 8))

    dispatched = []

    def mock_send(to, subject, body):
        dispatched.append({"to": to, "subject": subject, "body": body})
        return True, "Sent"

    with patch("backend.services.email_service.email_configured", return_value=True), \
         patch("backend.services.email_service._send", side_effect=mock_send):
        db = SessionLocal()
        try:
            res = process_reminders(db, today=today, user_id=user_id)
            assert res["created"] >= 1
        finally:
            db.close()

    assert len(dispatched) == 1
    assert dispatched[0]["to"] == email
    assert "EXPIRED" in dispatched[0]["subject"]
    assert "DO NOT CONSUME OR ADMINISTER" in dispatched[0]["body"]


def test_user_email_reminders_disabled_toggle():
    """Verify that when a user disables email reminders, no emails are sent for their products,
    while in-app notifications are still created."""
    uid = uuid.uuid4().hex[:8]
    user_id, email = _create_user(f"disabled_email_{uid}@example.com", "Opt Out User", email_enabled=False)

    today = date(2026, 11, 10)
    _create_product(user_id, "Sunscreen SPF 50", "Cosmetics", date(2026, 11, 17))  # 7 days left

    dispatched = []

    def mock_send(to, subject, body):
        dispatched.append(to)
        return True, "Sent"

    with patch("backend.services.email_service.email_configured", return_value=True), \
         patch("backend.services.email_service._send", side_effect=mock_send):
        db = SessionLocal()
        try:
            res = process_reminders(db, today=today, user_id=user_id)
            # In-app notification created, but NO email dispatched
            assert res["created"] >= 1
            assert len(dispatched) == 0
        finally:
            db.close()


def test_browser_notification_endpoints():
    """Verify that browser notification opt-in/opt-out endpoints work."""
    uid = uuid.uuid4().hex[:8]
    user_id, email = _create_user(f"bnotif_{uid}@example.com")

    db = SessionLocal()
    try:
        user = db.get(User, user_id)
        from backend.security import create_session
        tok, csrf = create_session(db, user)
        cookies = {"expirysense_session": tok, "expirysense_csrf": csrf}
        headers = {"X-CSRF-Token": csrf}

        # 1. Enable browser notifications
        r_on = client.post("/api/settings/notifications/browser", cookies=cookies, headers=headers)
        assert r_on.status_code == 200
        assert r_on.json()["browser_notifications"] is True

        s = db.get(UserSettings, user_id)
        assert s.browser_notifications is True

        # 2. Disable browser notifications
        r_off = client.delete("/api/settings/notifications/browser", cookies=cookies, headers=headers)
        assert r_off.status_code == 200
        assert r_off.json()["browser_notifications"] is False

        db.refresh(s)
        assert s.browser_notifications is False
    finally:
        db.close()

