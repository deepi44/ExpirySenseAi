"""Focused tests for the requested changes.

Runs against a throw-away SQLite database so existing user data is never read or
modified. SMTP and SMS are forced off: these tests never send a real message.
"""
from __future__ import annotations

import os
import uuid
from datetime import date, timedelta
from pathlib import Path

import pytest

TEST_DB = Path("test_requirements_run.db").resolve()
TEST_UPLOADS = Path("test_requirements_uploads").resolve()
os.environ["DATABASE_URL"] = f"sqlite:///{TEST_DB.as_posix()}"
os.environ["UPLOAD_DIR"] = str(TEST_UPLOADS)
os.environ["SCHEDULER_ENABLED"] = "false"
os.environ["SMTP_ENABLED"] = "false"
os.environ["SMTP_HOST"] = ""


for suffix in ("", "-wal", "-shm"):
    Path(str(TEST_DB) + suffix).unlink(missing_ok=True)

from fastapi.testclient import TestClient  # noqa: E402
from sqlalchemy import select  # noqa: E402

from backend.database import Base, SessionLocal, engine  # noqa: E402
from backend.main import app  # noqa: E402
from backend.models import Notification, Product, Scan, User  # noqa: E402
from backend.services.expiry_detection import compute_product_status  # noqa: E402
from backend.services.ocr_service import OcrLine  # noqa: E402
from backend.services.product_extraction import (  # noqa: E402
    compute_field_extraction_score,
    extract_product_fields,
)


@pytest.fixture(scope="session", autouse=True)
def _cleanup_test_database():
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


def _register() -> tuple[str, dict[str, str]]:
    token = uuid.uuid4()
    uid = token.hex[:10]
    email = f"req_{uid}@example.com"
    phone = f"+919{token.int % 1000000000:09d}"
    r = client.post("/api/auth/register", json={
        "email": email,
        "password": "ValidPassword123!",
        "full_name": "Requirements Test",
        "phone": phone,
    })
    assert r.status_code == 201, r.text
    csrf = r.cookies.get("expirysense_csrf") or r.json().get("csrf_token")
    return email, {"X-CSRF-Token": csrf or ""}


def _lines() -> list[OcrLine]:
    return [
        OcrLine("ACME Almond Milk", 0.94, "original", 0,
                [[10, 10], [330, 10], [330, 65], [10, 65]]),
        OcrLine("Expiry Date: 12/2027", 0.90, "original", 0,
                [[10, 200], [280, 200], [280, 230], [10, 230]]),
        OcrLine("Batch No: AB12345", 0.86, "original", 0,
                [[10, 250], [260, 250], [260, 280], [10, 280]]),
    ]


def test_extracts_product_fields_from_ocr_text():
    fields = extract_product_fields(_lines(), default_category="Other")
    assert fields.product_name == "ACME Almond Milk"
    assert fields.category == "Food"
    assert fields.category_source == "ocr_keyword"
    assert fields.batch_number == "AB12345"
    assert fields.name_confidence > 0.5


def test_extraction_score_is_evidence_based():
    fields = extract_product_fields(_lines())
    score, parts = compute_field_extraction_score(fields, True, True, True)
    assert 0 <= score <= 100
    assert {p["component"] for p in parts} == {
        "product_name", "category", "manufacturing_date", "expiry_date", "batch_number"
    }
    assert sum(p["contribution"] for p in parts) == score
    empty = compute_field_extraction_score(
        extract_product_fields([]), False, False, False)
    assert empty[0] == 0


def test_user_confirmed_dates_bypass_ocr_trust_gate():
    class P:
        expiry_date = date.today() + timedelta(days=10)
        date_source = "user"
        date_role = "user"
        trust_score = 10

    assert compute_product_status(P(), date.today(), 30) == "EXPIRING_SOON"
    P.date_source = "ocr"
    P.date_role = "unknown"
    assert compute_product_status(P(), date.today(), 30) == "VERIFICATION_REQUIRED"


def test_manual_product_analytics_and_date_clearing():
    _email, headers = _register()
    expiry = (date.today() + timedelta(days=12)).isoformat()
    r = client.post("/api/products", json={
        "name": "Test Milk", "category": "Food", "brand": "",
        "notes": "", "mfg_date": None, "expiry_date": expiry,
    }, headers=headers)
    assert r.status_code == 201, r.text
    pid = r.json()["id"]

    r_clear = client.patch(f"/api/products/{pid}", json={
        "expiry_date": None, "clear_expiry_date": True,
    }, headers=headers)
    assert r_clear.status_code == 200, r_clear.text
    assert r_clear.json()["expiry_date"] is None

    # Re-add a dated product for analytics.
    r2 = client.post("/api/products", json={
        "name": "Test Yogurt", "category": "Food", "expiry_date": expiry,
    }, headers=headers)
    assert r2.status_code == 201, r2.text

    dash = client.get("/api/products/stats/dashboard")
    assert dash.status_code == 200, dash.text
    assert dash.json()["expiring_soon"] >= 1

    report = client.get("/api/reports")
    assert report.status_code == 200, report.text
    assert report.json()["totals"]["products"] >= 1
    assert "avg_trust_score" in report.json()["totals"]
    export = client.get("/api/reports/json")
    assert export.status_code == 200
    assert "attachment" in export.headers.get("content-disposition", "")


def test_confirm_is_idempotent_and_ambiguous_dates_need_confirmation():
    email, headers = _register()
    db = SessionLocal()
    user = db.execute(select(User).where(User.email == email)).scalar_one()
    expiry = date.today() + timedelta(days=20)
    scan = Scan(
        user_id=user.id, product_name="", category="Other",
        status="VERIFICATION_REQUIRED", trust_score=50,
        mfg_date=None, expiry_date=expiry, expiry_precision="day",
        date_role="unknown", ambiguous=False, outcome="pending",
        reference_date=date.today(),
    )
    amb = Scan(
        user_id=user.id, product_name="", category="Other",
        status="VERIFICATION_REQUIRED", trust_score=50,
        mfg_date=None, expiry_date=expiry, expiry_precision="day",
        date_role="unknown", ambiguous=True, outcome="pending",
        reference_date=date.today(),
    )
    db.add_all([scan, amb])
    db.commit()
    scan_id, amb_id = scan.id, amb.id
    db.close()

    payload = {"name": "Scanned Juice", "category": "Food",
               "expiry_date": expiry.isoformat()}
    first = client.post(f"/api/scans/{scan_id}/confirm", json=payload,
                        headers=headers)
    assert first.status_code == 201
    assert first.json()["status"] != "VERIFICATION_REQUIRED"
    second = client.post(f"/api/scans/{scan_id}/confirm", json=payload, headers=headers)
    assert second.status_code == 200
    assert second.json()["already_saved"] is True

    blocked = client.post(f"/api/scans/{amb_id}/confirm", json={
        "name": "Ambiguous Juice", "category": "Food", "expiry_date": expiry.isoformat(),
    }, headers=headers)
    assert blocked.status_code == 409
    accepted = client.post(f"/api/scans/{amb_id}/confirm", json={
        "name": "Ambiguous Juice", "category": "Food", "expiry_date": expiry.isoformat(),
        "date_confirmed": True,
    }, headers=headers)
    assert accepted.status_code == 201, accepted.text

    db = SessionLocal()
    assert db.execute(select(Product).where(
        Product.name.in_(["Scanned Juice", "Ambiguous Juice"]))).scalars().all()
    db.close()


def test_reminders_are_idempotent_and_unconfigured_email_is_honest():
    _email, headers = _register()
    expiry = (date.today() + timedelta(days=1)).isoformat()
    r = client.post("/api/products", json={
        "name": "Expiring Soon Water", "category": "Food", "expiry_date": expiry,
    }, headers=headers)
    assert r.status_code == 201, r.text
    pid = r.json()["id"]

    client.patch("/api/settings", json={
        "email_reminders_enabled": False, "sms_reminders_enabled": False,
        "inapp_notifications": True,
    }, headers=headers)

    first = client.post("/api/notifications/reminders/run", json={}, headers=headers)
    second = client.post("/api/notifications/reminders/run", json={}, headers=headers)
    assert first.status_code == 200 and second.status_code == 200

    db = SessionLocal()
    product = db.get(Product, pid)
    notifications = db.execute(select(Notification).where(
        Notification.product_id == pid, Notification.kind == "reminder")).scalars().all()
    assert len(notifications) == 1, f"expected one reminder, got {len(notifications)}"
    assert product.reminder_enabled is True
    db.close()

    from backend.config import settings
    orig_smtp = settings.smtp_enabled
    try:
        settings.smtp_enabled = False
        channels = client.get("/api/settings/notification-channels")
        assert channels.status_code == 200
        assert channels.json()["email"]["configured"] is False
    finally:
        settings.smtp_enabled = orig_smtp

    forbidden = client.post("/api/notifications/email/test",
                            json={"recipient": "someone-else@example.com"},
                            headers=headers)
    assert forbidden.status_code == 403


def test_theme_preference_persists():
    _email, headers = _register()
    r = client.patch("/api/settings", json={"theme": "dark"}, headers=headers)
    assert r.status_code == 200
    assert r.json()["theme"] == "dark"
    assert client.get("/api/settings").json()["theme"] == "dark"

def test_async_scan_job_persists_result_and_marks_images(monkeypatch):
    import io

    from PIL import Image
    from backend.routers import scans as scans_router
    from backend.services.evidence_fusion import AnalysisResult

    _email, headers = _register()

    expiry = date.today() + timedelta(days=45)

    def fake_analyze(paths, reference_date, soon_days=30, load_fn=None,
                     default_category="Other", images=None, image_meta=None,
                     progress_cb=None):
        if progress_cb:
            progress_cb(30, "Reading label text (OCR)")
            progress_cb(65, "Text recognized")
        return AnalysisResult(
            status="SAFE", trust_score=82, mfg_date=None, expiry_date=expiry,
            expiry_precision="day", date_role="expiry", derived_explanation="",
            ambiguous=False, explanation="Test analysis", qualities=[], ocr_lines=[],
            candidates=[], stages=[], score_breakdown=[], reference_date=reference_date,
            ocr_engine="test", product_name="Test Milk", category="Food",
            category_confidence=0.9, category_source="ocr_keyword",
            category_needs_confirmation=False,
        )

    monkeypatch.setattr(scans_router, "analyze_images", fake_analyze)

    buf = io.BytesIO()
    Image.new("RGB", (320, 240), (240, 245, 242)).save(buf, format="PNG")
    buf.seek(0)

    created = client.post(
        "/api/scans/jobs",
        files={"files": ("label.png", buf.getvalue(), "image/png")},
        headers=headers,
    )
    assert created.status_code == 202, created.text
    job_id = created.json()["job_id"]
    assert created.json()["status"] == "queued"

    status = client.get(f"/api/scans/jobs/{job_id}")
    assert status.status_code == 200, status.text
    body = status.json()
    assert body["status"] == "done", body
    assert body["progress"] == 100
    result = body["result"]
    assert result["product_name"] == "Test Milk"
    assert result["scan_id"] == body["scan_id"]
    assert result["image_ids"]

    history = client.get("/api/scans/history")
    assert history.status_code == 200
    assert any(row["id"] == body["scan_id"] for row in history.json()["items"])

def test_categories_are_canonical_end_to_end():
    email, headers = _register()
    expiry = (date.today() + timedelta(days=15)).isoformat()
    cases = [
        ("Canonical Cream", "Cosmetic", "Cosmetics"),
        ("Canonical Toner", "Personal Care", "Cosmetics"),
        ("Canonical Milk", "Food", "Food"),
        ("Canonical Tablet", "Medicine", "Medicine"),
        ("Canonical Detergent", "Household", "Other"),
    ]
    for name, sent, expected in cases:
        r = client.post("/api/products", json={
            "name": name, "category": sent, "expiry_date": expiry,
        }, headers=headers)
        assert r.status_code == 201, r.text
        assert r.json()["category"] == expected, (name, r.json())

    # Simulate a record saved before the canonical taxonomy existed.
    db = SessionLocal()
    user = db.execute(select(User).where(User.email == email)).scalar_one()
    legacy = Product(
        user_id=user.id, name="Pre Migration Cream", category="Cosmetic",
        expiry_date=date.today() + timedelta(days=15),
    )
    db.add(legacy)
    db.commit()
    legacy_id = legacy.id
    db.close()

    db = SessionLocal()
    assert db.get(Product, legacy_id).category == "Cosmetic", "stored rows are not rewritten"
    db.close()

    filtered = client.get("/api/products?category=Cosmetics", headers=headers)
    assert filtered.status_code == 200, filtered.text
    names = {p["name"] for p in filtered.json()["items"]}
    assert {"Canonical Cream", "Canonical Toner", "Pre Migration Cream"} <= names
    assert "Canonical Milk" not in names

    dash = client.get("/api/products/stats/dashboard", headers=headers)
    assert dash.status_code == 200, dash.text
    counts = {row["category"]: row["count"] for row in dash.json()["category_breakdown"]}
    assert counts == {"Medicine": 1, "Food": 1, "Cosmetics": 3, "Other": 1}
    assert "Cosmetic" not in counts

    report = client.get("/api/reports?category=Cosmetics", headers=headers)
    assert report.status_code == 200, report.text
    body = report.json()
    assert body["totals"]["products"] == 3
    assert body["category_distribution"] == [{"category": "Cosmetics", "count": 3}]


def test_user_category_correction_persists_and_updates_counts():
    _email, headers = _register()
    created = client.post("/api/products", json={
        "name": "Correct Me Cream", "category": "Cosmetics",
        "expiry_date": (date.today() + timedelta(days=8)).isoformat(),
    }, headers=headers)
    assert created.status_code == 201, created.text
    pid = created.json()["id"]

    corrected = client.patch(f"/api/products/{pid}", json={"category": "Household"},
                             headers=headers)
    assert corrected.status_code == 200, corrected.text
    assert corrected.json()["category"] == "Other"
    assert client.get(f"/api/products/{pid}", headers=headers).json()["category"] == "Other"

    counts = {
        row["category"]: row["count"]
        for row in client.get("/api/products/stats/dashboard", headers=headers).json()["category_breakdown"]
    }
    assert counts["Other"] == 1 and counts["Cosmetics"] == 0

    again = client.patch(f"/api/products/{pid}", json={"category": "Medicine"},
                         headers=headers)
    assert again.status_code == 200 and again.json()["category"] == "Medicine"


def test_unreadable_labels_are_never_defaulted_to_food():
    fields = extract_product_fields([OcrLine("Acme Widget", 0.9, "original", 0)])
    assert fields.category == "Other"
    assert fields.category_source == "default"
    assert fields.category_needs_confirmation is True

    empty = extract_product_fields([])
    assert empty.category == "Other"
    assert empty.category_needs_confirmation is True
