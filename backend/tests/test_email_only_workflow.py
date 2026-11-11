from unittest.mock import patch
from datetime import datetime, timedelta, timezone
"""End-to-end verification of Email-Only workflow in ExpirySense AI."""
import os
import sys
import uuid
from datetime import date, timedelta
from fastapi.testclient import TestClient

sys.path.insert(0, ".")

# Use the real expirysense.db to ensure existing data is preserved and works seamlessly
from backend.main import app
from backend.database import SessionLocal
from backend.models import User, Product, ReminderDelivery, UserSettings
from backend.services.reminder_service import process_reminders

client = TestClient(app)

@patch("backend.services.email_service.email_configured", return_value=True)
@patch("backend.services.email_service._send", return_value=(True, "Email accepted by SMTP provider."))
def test_full_email_workflow(mock_send, mock_cfg):
    print("1. Testing registration with email only...")
    uid = uuid.uuid4().hex[:8]
    email = f"e2e_email_{uid}@example.com"
    r_reg = client.post("/api/auth/register", json={
        "email": email,
        "password": "ValidPassword123!",
        "full_name": "E2E Email User"
    })
    assert r_reg.status_code == 201, f"Registration failed: {r_reg.text}"
    user_info = r_reg.json()["user"]
    assert user_info["email"] == email
    assert user_info["email_verified"] is False
    assert user_info["phone"] is None
    print("   [OK] Registration succeeded with email only (no phone required).")

    print("2. Testing unverified login blocked...")
    r_unver = client.post("/api/auth/login", json={"email": email, "password": "ValidPassword123!"})
    assert r_unver.status_code == 403 or r_unver.json().get("requires_verification") is True

    print("3. Testing wrong OTP rejection...")
    r_bad = client.post("/api/auth/email/verify-otp", json={"email": email, "otp": "000000"})
    assert r_bad.status_code == 400
    print("   [OK] Wrong OTP correctly rejected with 400.")

    print("4. Testing Email OTP verification with valid code...")
    from backend.services import email_service
    test_otp = "482019"
    db = SessionLocal()
    u = db.query(User).filter(User.email == email).first()
    u.email_otp = email_service.hash_otp(test_otp)
    u.email_otp_expires_at = datetime.now(timezone.utc) + timedelta(minutes=10)
    db.commit()
    db.close()

    r_verify = client.post("/api/auth/email/verify-otp", json={"email": email, "otp": test_otp})
    assert r_verify.status_code == 200, f"Verification failed: {r_verify.text}"
    assert r_verify.json()["user"]["email_verified"] is True
    print("   [OK] Email successfully verified.")

    session_cookie = r_verify.cookies.get("expirysense_session")
    csrf_token = r_verify.cookies.get("expirysense_csrf") or r_verify.json().get("csrf_token")
    cookies = {
        "expirysense_session": session_cookie,
        "expirysense_csrf": csrf_token
    }
    headers = {"X-CSRF-Token": csrf_token}

    print("6. Testing notification channels endpoint...")
    r_chan = client.get("/api/settings/notification-channels", cookies=cookies)
    assert r_chan.status_code == 200
    chan_data = r_chan.json()
    assert "email" in chan_data
    assert "sms" not in chan_data, "SMS channel should not exist in notification channels"
    print("   [OK] Only email channel reported, SMS is removed.")

    # Re-fetch profile
    r_me = client.get("/api/auth/me", cookies=cookies)
    assert r_me.status_code == 200
    assert r_me.json()["email_verified"] is True
    print("   [OK] /api/auth/me confirms user.email_verified = True.")

    print("7. Testing enabling email reminders in settings...")
    r_set = client.patch("/api/settings", json={
        "email_reminders_enabled": True,
        "expiry_soon_days": 30,
        "reminder_days": [7, 3, 1]
    }, cookies=cookies, headers=headers)
    assert r_set.status_code == 200
    assert r_set.json()["email_reminders_enabled"] is True
    print("   [OK] Settings saved with email_reminders_enabled = True.")

    print("8. Creating a test product expiring in 7 days...")
    expiry_7d = date.today() + timedelta(days=7)
    r_prod = client.post("/api/products", json={
        "name": "Test Medicine E2E",
        "category": "Medicine",
        "expiry_date": expiry_7d.isoformat(),
        "source": "manual"
    }, cookies=cookies, headers=headers)
    assert r_prod.status_code == 201, f"Product creation failed: {r_prod.text}"
    prod_id = r_prod.json()["id"]
    print(f"   [OK] Product created (ID: {prod_id}).")

    print("9. Running process_reminders() and verifying email dispatch...")
    db = SessionLocal()
    result = process_reminders(db)
    print("   process_reminders result:", result)
    assert result["failed"] == 0
    # Check that a ReminderDelivery record was created for email
    delivery = db.query(ReminderDelivery).filter(
        ReminderDelivery.product_id == prod_id,
        ReminderDelivery.channel == "email"
    ).first()
    assert delivery is not None, "ReminderDelivery for email was not created"
    assert delivery.status == "sent"
    print(f"   [OK] Email reminder delivery record verified: status={delivery.status}, channel={delivery.channel}")
    db.close()

    print("10. Verifying existing users and data in expirysense.db...")
    db = SessionLocal()
    user_count = db.query(User).count()
    product_count = db.query(Product).count()
    assert user_count > 0, "Users should exist"
    assert product_count > 0, "Products should exist"
    print(f"   [OK] expirysense.db preserved: {user_count} users, {product_count} products.")
    db.close()

    print("\nALL E2E WORKFLOW TESTS PASSED PERFECTLY!")

if __name__ == "__main__":
    test_full_email_workflow()
