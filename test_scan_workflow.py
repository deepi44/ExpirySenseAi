"""Scan-page workflow tests for ExpirySense AI.

Verifies:
- the separate Products/History pages are removed from the frontend,
- the Scan page contains the saved-products, manual-add and alert-summary UI,
- expiry reminders fire at 30/7/3/1/0 day thresholds without duplicates,
- expiry-day and already-expired products get the correct alert exactly once,
- products without an expiry date never generate expiry alerts,
- correcting a product's expiry date recalculates its reminders,
- alerts remain scoped to the owning authenticated user,
- the dashboard/scan alert summary is built from real saved products.

Runs against a throw-away SQLite database. No real email/SMS is sent.
"""
from __future__ import annotations

import os
import uuid
from datetime import date, timedelta
from pathlib import Path

import pytest

TEST_DB = Path("test_scan_workflow_run.db").resolve()
TEST_UPLOADS = Path("test_scan_workflow_uploads").resolve()
os.environ["DATABASE_URL"] = f"sqlite:///{TEST_DB.as_posix()}"
os.environ["UPLOAD_DIR"] = str(TEST_UPLOADS)
os.environ["SCHEDULER_ENABLED"] = "false"
os.environ["SMTP_ENABLED"] = "false"
os.environ["SMTP_HOST"] = ""
os.environ["SMS_TEST_MODE"] = "false"
os.environ["SMS_PROVIDER"] = ""

for suffix in ("", "-wal", "-shm"):
    Path(str(TEST_DB) + suffix).unlink(missing_ok=True)

from fastapi.testclient import TestClient  # noqa: E402
from sqlalchemy import select  # noqa: E402

from backend.database import Base, SessionLocal, engine  # noqa: E402
from backend.main import app  # noqa: E402
from backend.models import Notification, Product, ReminderDelivery, User, UserSettings  # noqa: E402
from backend.security import hash_password  # noqa: E402
from backend.services.ocr_service import OcrLine  # noqa: E402
from backend.services.product_extraction import extract_product_fields  # noqa: E402
from backend.services.reminder_service import process_reminders  # noqa: E402

ROOT = Path(__file__).resolve().parent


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
        TEST_UPLOADS.rmdir()


client = TestClient(app, raise_server_exceptions=False)


def _register_user() -> tuple[dict, dict]:
    uid = uuid.uuid4().hex[:10]
    email = f"workflow_{uid}@example.com"
    phone = f"+919{uuid.uuid4().int % 1000000000:09d}"
    r = client.post("/api/auth/register", json={
        "email": email,
        "password": "ValidPassword123!",
        "full_name": "Workflow Test",
        "phone": phone,
    })
    assert r.status_code == 201, r.text
    csrf = r.cookies.get("expirysense_csrf") or r.json().get("csrf_token")
    cookies = {
        "expirysense_session": r.cookies.get("expirysense_session"),
        "expirysense_csrf": csrf,
    }
    headers = {"X-CSRF-Token": csrf or ""}
    return cookies, headers


def _make_user(db, reminder_days: str = "30,15,7,3,1") -> User:
    uid = uuid.uuid4().hex[:10]
    user = User(
        email=f"direct_{uid}@example.com",
        password_hash=hash_password("ValidPassword123!"),
        full_name="Direct Test",
    )
    db.add(user)
    db.flush()
    db.add(UserSettings(user_id=user.id, reminder_days=reminder_days,
                        inapp_notifications=True))
    db.commit()
    return user


def _make_product(db, user: User, name: str, expiry: date | None,
                  reminder_enabled: bool = True) -> Product:
    product = Product(
        user_id=user.id, name=name, category="Food", expiry_date=expiry,
        reminder_enabled=reminder_enabled, batch_key=uuid.uuid4().hex[:32],
    )
    db.add(product)
    db.commit()
    db.refresh(product)
    return product


# --------------------------------------------------------------------------- #
# 1. Separate Products / History pages are gone
# --------------------------------------------------------------------------- #
def test_frontend_history_and_products_pages_removed():
    html = (ROOT / "frontend" / "index.html").read_text(encoding="utf-8")
    app_js = (ROOT / "frontend" / "js" / "app.js").read_text(encoding="utf-8")
    scanner_js = (ROOT / "frontend" / "js" / "scanner.js").read_text(encoding="utf-8")

    assert "#/history" not in html
    assert "#/products" not in html
    assert "history.js" not in html
    assert "products.js" not in html
    assert not (ROOT / "frontend" / "js" / "history.js").exists()
    assert not (ROOT / "frontend" / "js" / "products.js").exists()

    routes_line = next(line for line in app_js.splitlines() if "var ROUTES" in line)
    assert '"history"' not in routes_line
    assert '"products"' not in routes_line
    assert '"scan"' in routes_line

    # Scan page is the workspace: saved products, manual add and alerts live there.
    assert "data-alerts" in scanner_js
    assert "renderAlerts" in scanner_js
    assert "data-manual-add-form" in scanner_js
    assert "bindManualAdd" in scanner_js
    assert "data-products-list" in scanner_js
    assert "#/history" not in scanner_js


# --------------------------------------------------------------------------- #
# 2. Threshold alerts: 30, 7, 3, 1 and expiry-today, each exactly once
# --------------------------------------------------------------------------- #
def test_reminder_thresholds_fire_once_each():
    today = date(2030, 1, 1)
    expiry = today + timedelta(days=30)

    db = SessionLocal()
    try:
        user = _make_user(db)
        product = _make_product(db, user, "Threshold Juice", expiry)

        process_reminders(db, today=today)                       # 30 days left
        process_reminders(db, today=today)                       # duplicate run
        process_reminders(db, today=today + timedelta(days=23))  # 7 left
        process_reminders(db, today=today + timedelta(days=27))  # 3 left
        process_reminders(db, today=today + timedelta(days=29))  # 1 left
        process_reminders(db, today=today + timedelta(days=30))  # today

        deliveries = db.execute(select(ReminderDelivery).where(
            ReminderDelivery.product_id == product.id,
            ReminderDelivery.channel == "inapp",
        )).scalars().all()
        offsets = sorted(d.offset_days for d in deliveries)
        assert offsets == [0, 1, 3, 7, 30], offsets

        notes = db.execute(select(Notification).where(
            Notification.product_id == product.id,
            Notification.kind == "reminder",
        )).scalars().all()
        assert len(notes) == 5, [n.title for n in notes]
        today_note = next(n for n in notes if n.dedupe_key.endswith(":0:2030-01-31"))
        assert "expires today" in today_note.title.lower()
    finally:
        db.close()


# --------------------------------------------------------------------------- #
# 3. Already-expired products get one overdue alert, never duplicated
# --------------------------------------------------------------------------- #
def test_expired_product_alert_is_single_and_clear():
    today = date(2030, 2, 1)
    db = SessionLocal()
    try:
        user = _make_user(db)
        product = _make_product(db, user, "Old Milk", today - timedelta(days=4))
        product_id = product.id

        process_reminders(db, today=today)
        process_reminders(db, today=today)
    finally:
        db.close()

    # Re-open to prove the alert was actually committed, not just pending.
    db = SessionLocal()
    try:
        notes = db.execute(select(Notification).where(
            Notification.product_id == product_id)).scalars().all()
        assert len(notes) == 1, [n.title for n in notes]
        assert notes[0].kind == "expired"
        assert "expired" in notes[0].title.lower()
        assert notes[0].level == "danger"
    finally:
        db.close()


# --------------------------------------------------------------------------- #
# 4. No expiry date -> no expiry alert
# --------------------------------------------------------------------------- #
def test_no_alert_without_expiry_date():
    today = date(2030, 3, 1)
    db = SessionLocal()
    try:
        user = _make_user(db)
        product = _make_product(db, user, "Undated Item", None)

        process_reminders(db, today=today)
        process_reminders(db, today=today)

        notes = db.execute(select(Notification).where(
            Notification.product_id == product.id)).scalars().all()
        assert notes == []
        deliveries = db.execute(select(ReminderDelivery).where(
            ReminderDelivery.product_id == product.id)).scalars().all()
        assert deliveries == []
    finally:
        db.close()


# --------------------------------------------------------------------------- #
# 5. Correcting an expiry date recalculates reminders
# --------------------------------------------------------------------------- #
def test_expiry_date_change_recalculates_reminders():
    cookies, headers = _register_user()
    near = (date.today() + timedelta(days=1)).isoformat()
    far = (date.today() + timedelta(days=30)).isoformat()

    r = client.post("/api/products", json={
        "name": "Corrected Snack", "category": "Food", "expiry_date": near,
    }, cookies=cookies, headers=headers)
    assert r.status_code == 201, r.text
    pid = r.json()["id"]

    first = client.post("/api/notifications/reminders/run", json={},
                        cookies=cookies, headers=headers)
    assert first.status_code == 200, first.text

    db = SessionLocal()
    try:
        first_offsets = [d.offset_days for d in db.execute(select(ReminderDelivery).where(
            ReminderDelivery.product_id == pid)).scalars().all()]
        assert first_offsets == [1], first_offsets
    finally:
        db.close()

    r = client.patch(f"/api/products/{pid}", json={"expiry_date": far},
                     cookies=cookies, headers=headers)
    assert r.status_code == 200, r.text

    db = SessionLocal()
    try:
        # Immediate reminder generation runs after the update: the stale 1-day
        # delivery is replaced by a delivery for the corrected 30-day date.
        rows = db.execute(select(ReminderDelivery).where(
            ReminderDelivery.product_id == pid)).scalars().all()
        assert [d.offset_days for d in rows] == [30]
        assert all(d.expiry_date.isoformat() == far for d in rows)
        notifs = db.execute(select(Notification).where(
            Notification.product_id == pid,
            Notification.kind == "reminder")).scalars().all()
        assert len(notifs) == 1
        assert far in notifs[0].dedupe_key
    finally:
        db.close()

    second = client.post("/api/notifications/reminders/run", json={},
                         cookies=cookies, headers=headers)
    assert second.status_code == 200, second.text

    db = SessionLocal()
    try:
        deliveries = db.execute(select(ReminderDelivery).where(
            ReminderDelivery.product_id == pid)).scalars().all()
        assert [d.offset_days for d in deliveries] == [30]
        notes = db.execute(select(Notification).where(
            Notification.product_id == pid,
            Notification.kind == "reminder")).scalars().all()
        assert len(notes) == 1
        assert "30 day" in notes[0].title
    finally:
        db.close()


# --------------------------------------------------------------------------- #
# 6. Notifications stay scoped to the owning user
# --------------------------------------------------------------------------- #
def test_notifications_are_user_scoped():
    cookies_a, headers_a = _register_user()
    cookies_b, headers_b = _register_user()
    near = (date.today() + timedelta(days=2)).isoformat()

    for cookies, headers, name in (
        (cookies_a, headers_a, "User A Yogurt"),
        (cookies_b, headers_b, "User B Yogurt"),
    ):
        r = client.post("/api/products", json={
            "name": name, "category": "Food", "expiry_date": near,
        }, cookies=cookies, headers=headers)
        assert r.status_code == 201, r.text

    assert client.post("/api/notifications/reminders/run", json={},
                       cookies=cookies_a, headers=headers_a).status_code == 200

    a = client.get("/api/notifications", cookies=cookies_a, headers=headers_a)
    b = client.get("/api/notifications", cookies=cookies_b, headers=headers_b)
    assert a.status_code == 200 and b.status_code == 200
    a_text = " ".join(n["title"] for n in a.json()["items"])
    b_text = " ".join(n["title"] for n in b.json()["items"])
    assert "User A Yogurt" in a_text
    assert "User B Yogurt" not in a_text
    assert "User A Yogurt" not in b_text


# --------------------------------------------------------------------------- #
# 8. Brand is extracted only from an explicit label (never invented)
# --------------------------------------------------------------------------- #
def test_brand_extraction_requires_explicit_label():
    lines = [
        OcrLine("ACME Almond Milk", 0.94, "original", 0,
                [[10, 10], [330, 10], [330, 65], [10, 65]]),
        OcrLine("Brand: ACME Foods", 0.90, "original", 0,
                [[10, 80], [300, 80], [300, 110], [10, 110]]),
    ]
    fields = extract_product_fields(lines)
    assert fields.brand == "ACME Foods"
    assert fields.brand_confidence > 0.5

    # A generic line must never be turned into a brand.
    blank = extract_product_fields([
        OcrLine("Keep refrigerated", 0.95, "original", 0,
                [[10, 10], [300, 10], [300, 40], [10, 40]]),
    ])
    assert blank.brand == ""


# --------------------------------------------------------------------------- #
# 9. Scan-page alert summary is built from real saved products
# --------------------------------------------------------------------------- #
def test_scan_alert_summary_uses_saved_products():
    cookies, headers = _register_user()
    expired = (date.today() - timedelta(days=3)).isoformat()
    soon = (date.today() + timedelta(days=4)).isoformat()

    for name, expiry in (("Summary Expired", expired), ("Summary Soon", soon)):
        r = client.post("/api/products", json={
            "name": name, "category": "Food", "expiry_date": expiry,
        }, cookies=cookies, headers=headers)
        assert r.status_code == 201, r.text

    r = client.get("/api/products/stats/dashboard", cookies=cookies, headers=headers)
    assert r.status_code == 200, r.text
    d = r.json()
    assert d["expired"] >= 1
    assert d["expiring_soon"] >= 1
    upcoming_names = {u["name"] for u in d["upcoming_reminders"]}
    assert "Summary Soon" in upcoming_names
    assert "Summary Expired" not in upcoming_names
    soon_item = next(u for u in d["upcoming_reminders"] if u["name"] == "Summary Soon")
    assert soon_item["days_left"] == 4
