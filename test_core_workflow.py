"""End-to-end workflow tests for the OCR -> saved product -> dashboard path.

Covers the Task 6 acceptance points:
- four-category classification (Food / Medicine / Cosmetic / Other),
- legacy categories still accepted and normalised for the dashboard,
- a saved product (with multiple images) counted exactly once,
- auto-persistence of product + image + scan across a fresh session,
- dashboard active products, overdue products and 30-day upcoming reminders,
- category counts and percentages,
- missing/unconfirmed expiry dates never generate alerts,
- duplicate saves are idempotent,
- dashboard reflects edits immediately,
- dashboards stay isolated per authenticated user,
- SQLite schema upgrade adds batch_number without a reset.

Runs against a throw-away SQLite database. No real email/SMS is sent.
"""
from __future__ import annotations

import hashlib
import io
import os
import uuid
from datetime import date, datetime, timedelta, timezone
from pathlib import Path

import pytest
from PIL import Image

TEST_DB = Path("test_core_workflow_run.db").resolve()
TEST_UPLOADS = Path("test_core_workflow_uploads").resolve()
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
from sqlalchemy import create_engine, select  # noqa: E402

from backend.database import Base, SessionLocal, engine, ensure_schema_compatibility  # noqa: E402
from backend.main import app  # noqa: E402
from backend.models import Notification, Product, ProductImage, Scan, User, UserSettings  # noqa: E402
from backend.security import hash_password  # noqa: E402
from backend.services.category_classifier import classify_category  # noqa: E402
from backend.services.evidence_fusion import AnalysisResult  # noqa: E402
from backend.services.media_token import make_image_token  # noqa: E402
from backend.services.ocr_service import OcrLine  # noqa: E402
import backend.routers.scans as scans_router  # noqa: E402
from backend.services.product_extraction import extract_product_fields  # noqa: E402
from backend.services.reminder_service import process_reminders  # noqa: E402

from backend.config import settings  # noqa: E402
settings.upload_dir = str(TEST_UPLOADS)
client = TestClient(app, raise_server_exceptions=False)
TODAY = datetime.now(timezone.utc).date()


@pytest.fixture(scope="session", autouse=True)
def _setup_teardown_db():
    Base.metadata.create_all(bind=engine)
    TEST_UPLOADS.mkdir(parents=True, exist_ok=True)
    yield
    engine.dispose()
    for suffix in ("", "-wal", "-shm"):
        Path(str(TEST_DB) + suffix).unlink(missing_ok=True)
    if TEST_UPLOADS.is_dir():
        for child in TEST_UPLOADS.iterdir():
            child.unlink(missing_ok=True)
    TEST_UPLOADS.rmdir()


def _line(text: str, confidence: float = 0.95, index: int = 0) -> OcrLine:
    return OcrLine(text, confidence, "original", index,
                   [[10, 10], [300, 10], [300, 40], [10, 40]])


def _register() -> tuple[dict, dict]:
    uid = uuid.uuid4().hex[:10]
    phone = f"+919{uuid.uuid4().int % 1000000000:09d}"
    r = client.post("/api/auth/register", json={
        "email": f"core_{uid}@example.com",
        "password": "ValidPassword123!",
        "full_name": "Core Workflow",
        "phone": phone,
    })
    assert r.status_code == 201, r.text
    csrf = r.cookies.get("expirysense_csrf") or r.json().get("csrf_token")
    cookies = {
        "expirysense_session": r.cookies.get("expirysense_session"),
        "expirysense_csrf": csrf,
    }
    return cookies, {"X-CSRF-Token": csrf or ""}


def _create(cookies: dict, headers: dict, **payload) -> dict:
    r = client.post("/api/products", json=payload, cookies=cookies, headers=headers)
    assert r.status_code == 201, r.text
    return r.json()


def _dashboard(cookies: dict) -> dict:
    r = client.get("/api/products/stats/dashboard", cookies=cookies)
    assert r.status_code == 200, r.text
    return r.json()


def _make_user(db, reminder_days: str = "7") -> User:
    uid = uuid.uuid4().hex[:10]
    user = User(
        email=f"direct_{uid}@example.com",
        password_hash=hash_password("ValidPassword123!"),
        full_name="Direct Core",
    )
    db.add(user)
    db.flush()
    db.add(UserSettings(user_id=user.id, reminder_days=reminder_days,
                        inapp_notifications=True))
    db.commit()
    db.refresh(user)
    return user


# --------------------------------------------------------------------------- #
# 1. Category classification
# --------------------------------------------------------------------------- #
def test_four_category_classification_and_weak_evidence_fallback():
    cases = {
        "Almond Milk": "Food",
        "Paracetamol Tablets": "Medicine",
        "Moisturizer Face Cream": "Cosmetics",
        "Unknown Widget": "Other",
    }
    for text, expected in cases.items():
        fields = extract_product_fields([_line(text)])
        assert fields.category == expected, text

    weak = extract_product_fields([_line("Milk", confidence=0.2)])
    assert weak.category == "Other"
    assert weak.category_confidence == 0.0
    assert weak.category_source == "default"


def test_legacy_category_is_accepted_and_normalised_on_dashboard():
    cookies, headers = _register()
    _create(cookies, headers, name="Legacy Cream", category="Personal Care",
            expiry_date=(TODAY + timedelta(days=20)).isoformat())
    data = _dashboard(cookies)
    counts = {row["category"]: row for row in data["category_breakdown"]}
    assert counts["Cosmetics"]["count"] == 1
    assert "Cosmetic" not in counts


# --------------------------------------------------------------------------- #
# 2. Empty dashboard and days_remaining
# --------------------------------------------------------------------------- #
def test_empty_dashboard_and_days_remaining():
    cookies, headers = _register()
    data = _dashboard(cookies)
    assert data["total"] == 0
    assert data["active_products"] == []
    assert data["overdue_products"] == []
    assert data["upcoming_reminders"] == []
    assert data["category_breakdown"] == []

    product = _create(cookies, headers, name="Soon Juice", category="Food",
                      expiry_date=(TODAY + timedelta(days=5)).isoformat())
    assert product["days_remaining"] == 5
    assert product["batch_number"] == ""

    undated = _create(cookies, headers, name="Undated Item", category="Other")
    assert undated["days_remaining"] is None


# --------------------------------------------------------------------------- #
# 3. Dashboard windows and category percentages
# --------------------------------------------------------------------------- #
def test_dashboard_active_upcoming_overdue_windows_and_percentages():
    cookies, headers = _register()
    exp = lambda days: (TODAY + timedelta(days=days)).isoformat()

    today_product = _create(cookies, headers, name="Today Yogurt", category="Food",
                            expiry_date=exp(0))
    thirty = _create(cookies, headers, name="Thirty Bread", category="Food",
                     expiry_date=exp(30))
    thirty_one = _create(cookies, headers, name="ThirtyOne Rice", category="Medicine",
                         expiry_date=exp(31))
    expired = _create(cookies, headers, name="Old Cheese", category="Cosmetic",
                      expiry_date=exp(-1))
    undated = _create(cookies, headers, name="No Date Soap", category="Cosmetic")

    data = _dashboard(cookies)
    active_ids = {p["id"] for p in data["active_products"]}
    overdue_ids = {p["id"] for p in data["overdue_products"]}
    upcoming_ids = {u["product_id"] for u in data["upcoming_reminders"]}

    assert active_ids == {today_product["id"], thirty["id"], thirty_one["id"], undated["id"]}
    assert overdue_ids == {expired["id"]}
    assert upcoming_ids == {today_product["id"], thirty["id"]}
    assert thirty_one["id"] not in upcoming_ids
    assert undated["id"] not in upcoming_ids

    days = {u["product_id"]: u["days_left"] for u in data["upcoming_reminders"]}
    assert days[today_product["id"]] == 0
    assert days[thirty["id"]] == 30

    counts = {row["category"]: row for row in data["category_breakdown"]}
    assert counts["Food"]["count"] == 2
    assert counts["Medicine"]["count"] == 1
    assert counts["Cosmetics"]["count"] == 2
    assert counts["Other"]["count"] == 0
    assert counts["Food"]["percentage"] == 40.0
    assert counts["Medicine"]["percentage"] == 20.0
    assert counts["Cosmetics"]["percentage"] == 40.0


def test_unconfirmed_expiry_is_active_but_never_upcoming():
    cookies, _ = _register()
    user_id = _user_id(cookies)
    db = SessionLocal()
    try:
        product = Product(
            user_id=user_id, name="Unconfirmed Syrup", category="Medicine",
            expiry_date=TODAY + timedelta(days=3), date_source="ocr",
            date_role="ocr", trust_score=0, batch_key=uuid.uuid4().hex[:32],
        )
        db.add(product)
        db.commit()
        db.refresh(product)
        pid = product.id
    finally:
        db.close()

    data = _dashboard(cookies)
    assert pid in {p["id"] for p in data["active_products"]}
    assert pid not in {u["product_id"] for u in data["upcoming_reminders"]}
    assert pid not in {p["id"] for p in data["overdue_products"]}
    assert next(p for p in data["active_products"] if p["id"] == pid)["status"] == "VERIFICATION_REQUIRED"


# --------------------------------------------------------------------------- #
# 4. Auto-persistence with images, counted once, idempotent confirm
# --------------------------------------------------------------------------- #
def _make_scan_with_image(user_id: int, expiry: date | None) -> tuple[int, int]:
    buf = io.BytesIO()
    Image.new("RGB", (64, 64), (220, 220, 220)).save(buf, format="JPEG")
    data = buf.getvalue()
    stored = uuid.uuid4().hex + ".jpg"
    (TEST_UPLOADS / stored).write_bytes(data)

    db = SessionLocal()
    try:
        scan = Scan(
            user_id=user_id, product_name="OCR Yogurt", category="Food",
            status="SAFE", trust_score=82, expiry_date=expiry,
            date_role="ocr", ambiguous=False, outcome="pending",
            reference_date=TODAY,
        )
        db.add(scan)
        db.flush()
        image = ProductImage(
            user_id=user_id, scan_id=scan.id, stored_name=stored,
            original_name="label.jpg", mime_type="image/jpeg",
            size_bytes=len(data), width=64, height=64,
            sha256=hashlib.sha256(data).hexdigest(),
        )
        db.add(image)
        db.commit()
        return scan.id, image.id
    finally:
        db.close()


def test_confirm_persists_product_image_and_scan_and_counts_once():
    cookies, headers = _register()
    user_id = _user_id(cookies)
    expiry = TODAY + timedelta(days=10)
    scan_id, image_id = _make_scan_with_image(user_id, expiry)

    r = client.post(f"/api/scans/{scan_id}/confirm", json={
        "name": "OCR Yogurt", "category": "Food", "brand": "ACME",
        "batch_number": "LOT-778", "expiry_date": expiry.isoformat(),
    }, cookies=cookies, headers=headers)
    assert r.status_code == 201, r.text
    product_id = r.json()["product_id"]

    db = SessionLocal()
    try:
        product = db.get(Product, product_id)
        assert product is not None
        assert product.batch_number == "LOT-778"
        assert product.brand == "ACME"
        image = db.get(ProductImage, image_id)
        assert image.product_id == product_id
        scan = db.get(Scan, scan_id)
        assert scan.outcome == "saved" and scan.product_id == product_id
    finally:
        db.close()

    img = client.get(f"/api/scans/images/{image_id}", cookies=cookies)
    assert img.status_code == 200
    assert img.headers["content-type"].startswith("image/")

    data = _dashboard(cookies)
    matches = [p for p in data["active_products"] if p["id"] == product_id]
    assert len(matches) == 1
    assert len(matches[0]["images"]) == 1
    assert product_id in {u["product_id"] for u in data["upcoming_reminders"]}
    counts = {row["category"]: row["count"] for row in data["category_breakdown"]}
    assert counts["Food"] == 1

    again = client.post(f"/api/scans/{scan_id}/confirm", json={
        "name": "OCR Yogurt", "category": "Food", "brand": "ACME",
        "batch_number": "LOT-778", "expiry_date": expiry.isoformat(),
    }, cookies=cookies, headers=headers)
    assert again.status_code == 200, again.text
    assert again.json()["already_saved"] is True
    assert again.json()["product_id"] == product_id

    db = SessionLocal()
    try:
        rows = db.execute(select(Product).where(
            Product.user_id == user_id, Product.name == "OCR Yogurt")).scalars().all()
        assert len(rows) == 1
    finally:
        db.close()


def _user_id(cookies: dict) -> int:
    r = client.get("/api/auth/me", cookies=cookies)
    assert r.status_code == 200, r.text
    return r.json()["id"]


def test_confirm_without_expiry_saves_verification_required_product():
    cookies, headers = _register()
    user_id = _user_id(cookies)
    scan_id, _ = _make_scan_with_image(user_id, None)

    r = client.post(f"/api/scans/{scan_id}/confirm", json={
        "name": "Mystery Lotion", "category": "Cosmetics",
    }, cookies=cookies, headers=headers)
    assert r.status_code == 201, r.text
    product_id = r.json()["product_id"]

    data = _dashboard(cookies)
    active = next(p for p in data["active_products"] if p["id"] == product_id)
    assert active["expiry_date"] is None
    assert active["status"] == "VERIFICATION_REQUIRED"
    assert product_id not in {u["product_id"] for u in data["upcoming_reminders"]}
    assert product_id not in {p["id"] for p in data["overdue_products"]}


# --------------------------------------------------------------------------- #
# 5. Duplicate prevention and dashboard refresh after edit
# --------------------------------------------------------------------------- #
def test_duplicate_product_is_rejected_and_edit_updates_dashboard():
    cookies, headers = _register()
    payload = {"name": "Corrected Snack", "category": "Food",
               "expiry_date": (TODAY + timedelta(days=40)).isoformat()}
    created = _create(cookies, headers, **payload)

    dup = client.post("/api/products", json=payload, cookies=cookies, headers=headers)
    assert dup.status_code == 409
    assert dup.json()["detail"]["product_id"] == created["id"]

    before = _dashboard(cookies)
    assert created["id"] not in {u["product_id"] for u in before["upcoming_reminders"]}

    patched = client.patch(f"/api/products/{created['id']}", json={
        "expiry_date": (TODAY + timedelta(days=10)).isoformat(),
        "category": "Medicine",
    }, cookies=cookies, headers=headers)
    assert patched.status_code == 200, patched.text

    after = _dashboard(cookies)
    assert created["id"] in {u["product_id"] for u in after["upcoming_reminders"]}
    counts = {row["category"]: row["count"] for row in after["category_breakdown"]}
    assert counts["Medicine"] == 1 and counts["Food"] == 0


# --------------------------------------------------------------------------- #
# 6. Auth isolation
# --------------------------------------------------------------------------- #
def test_dashboards_are_user_scoped():
    cookies_a, headers_a = _register()
    cookies_b, _ = _register()
    _create(cookies_a, headers_a, name="User A Milk", category="Food",
            expiry_date=(TODAY + timedelta(days=4)).isoformat())

    data_b = _dashboard(cookies_b)
    assert data_b["total"] == 0
    assert data_b["category_breakdown"] == []
    assert data_b["upcoming_reminders"] == []


# --------------------------------------------------------------------------- #
# 7. Reminders skip unconfirmed dates and stay idempotent
# --------------------------------------------------------------------------- #
def test_reminders_skip_unconfirmed_and_are_idempotent():
    db = SessionLocal()
    try:
        user = _make_user(db)
        product = Product(
            user_id=user.id, name="Pending Syrup", category="Medicine",
            expiry_date=TODAY + timedelta(days=2), date_source="ocr",
            date_role="ocr", trust_score=0, batch_key=uuid.uuid4().hex[:32],
        )
        db.add(product)
        db.commit()
        db.refresh(product)
        pid = product.id

        process_reminders(db, TODAY)
        assert db.execute(select(Notification).where(
            Notification.product_id == pid)).scalars().all() == []

        product.date_source = "user"
        product.date_role = "user"
        db.commit()

        first = process_reminders(db, TODAY)
        assert first["created"] >= 1
        rows = db.execute(select(Notification).where(
            Notification.product_id == pid)).scalars().all()
        assert len(rows) == 1

        second = process_reminders(db, TODAY)
        assert second["created"] == 0
        rows = db.execute(select(Notification).where(
            Notification.product_id == pid)).scalars().all()
        assert len(rows) == 1
    finally:
        db.close()


# --------------------------------------------------------------------------- #
# 8. Schema upgrade
# --------------------------------------------------------------------------- #
def test_schema_upgrade_adds_batch_number_without_reset():
    tmp = Path("test_migration_run.db").resolve()
    for suffix in ("", "-wal", "-shm"):
        Path(str(tmp) + suffix).unlink(missing_ok=True)
    legacy = create_engine(f"sqlite:///{tmp.as_posix()}", future=True)
    try:
        with legacy.begin() as conn:
            conn.exec_driver_sql(
                "CREATE TABLE products (id INTEGER PRIMARY KEY, user_id INTEGER, name VARCHAR(200))")
        ensure_schema_compatibility(bind=legacy)
        with legacy.connect() as conn:
            columns = [row[1] for row in conn.exec_driver_sql("PRAGMA table_info(products)")]
        assert "batch_number" in columns
    finally:
        legacy.dispose()
        for suffix in ("", "-wal", "-shm"):
            Path(str(tmp) + suffix).unlink(missing_ok=True)


# --------------------------------------------------------------------------- #
# 9. Task 7: category ambiguity, signed images and failure retention
# --------------------------------------------------------------------------- #
def _png_bytes() -> bytes:
    buf = io.BytesIO()
    Image.new("RGB", (160, 120), (110, 150, 200)).save(buf, format="PNG")
    return buf.getvalue()


def _fake_analysis(reference_date, *, needs_category=False, **kwargs) -> AnalysisResult:
    return AnalysisResult(
        status="SAFE", trust_score=88, mfg_date=None,
        expiry_date=TODAY + timedelta(days=12), expiry_precision="day",
        date_role="expiry", derived_explanation="", ambiguous=False,
        explanation="Test analysis.", qualities=[], ocr_lines=[], candidates=[],
        stages=[], score_breakdown=[], reference_date=reference_date,
        ocr_engine="test", product_name="Task Seven Product", category="Cosmetics",
        category_confidence=0.9, category_source="ambiguous" if needs_category else "ocr_keyword",
        category_needs_confirmation=needs_category,
        category_scores={"Food": 0.9, "Cosmetics": 1.0} if needs_category else {},
        category_evidence=["test evidence"] if needs_category else [],
    )


def test_category_classifier_requires_confirmation_for_conflict():
    result = classify_category([_line("milk face cream")])
    assert result.needs_confirmation is True
    assert result.source == "ambiguous"
    weak = classify_category([_line("Milk", confidence=0.2)])
    assert weak.category == "Other" and weak.confidence == 0.0 and weak.source == "default"


def test_signed_image_urls_and_analysis_failure_retention(monkeypatch):
    cookies, headers = _register()

    def ok_analysis(paths, reference_date, **kwargs):
        return _fake_analysis(reference_date)

    monkeypatch.setattr(scans_router, "analyze_images", ok_analysis)
    r = client.post("/api/scans/analyze",
                    files=[("files", ("label.png", _png_bytes(), "image/png"))],
                    cookies=cookies, headers=headers)
    assert r.status_code == 201, r.text
    data = r.json()
    assert data["analysis_ok"] is True
    assert len(data["image_urls"]) == 1 and "token=" in data["image_urls"][0]
    anonymous = TestClient(app, raise_server_exceptions=False)
    assert anonymous.get(data["image_urls"][0]).status_code == 200
    assert anonymous.get(f"/api/scans/images/{data['image_ids'][0]}").status_code == 404
    assert anonymous.get(data["image_urls"][0].replace("token=", "token=bad")).status_code == 404

    other_cookies, _ = _register()
    other_client = TestClient(app, raise_server_exceptions=False)
    assert other_client.get(f"/api/scans/images/{data['image_ids'][0]}",
                            cookies=other_cookies).status_code == 404

    def broken_analysis(paths, reference_date, **kwargs):
        raise RuntimeError("OCR engine unavailable")

    monkeypatch.setattr(scans_router, "analyze_images", broken_analysis)
    failed = client.post("/api/scans/analyze",
                         files=[("files", ("broken.png", _png_bytes(), "image/png"))],
                         cookies=cookies, headers=headers)
    assert failed.status_code == 201, failed.text
    body = failed.json()
    assert body["analysis_ok"] is False
    assert "OCR engine unavailable" in body["error"]
    assert body["image_urls"] and client.get(body["image_urls"][0]).status_code == 200

    db = SessionLocal()
    try:
        row = db.get(ProductImage, body["image_ids"][0])
        assert row is not None and row.scan_id == body["scan_id"]
    finally:
        db.close()


def test_ambiguous_category_requires_explicit_confirmation(monkeypatch):
    cookies, headers = _register()

    def ambiguous_analysis(paths, reference_date, **kwargs):
        return _fake_analysis(reference_date, needs_category=True)

    monkeypatch.setattr(scans_router, "analyze_images", ambiguous_analysis)
    r = client.post("/api/scans/analyze",
                    files=[("files", ("label.png", _png_bytes(), "image/png"))],
                    cookies=cookies, headers=headers)
    assert r.status_code == 201, r.text
    an = r.json()
    assert an["category_needs_confirmation"] is True

    payload = {
        "name": "Task Seven Product", "category": "Cosmetics",
        "expiry_date": an["expiry_date"], "date_confirmed": True,
    }
    blocked = client.post(f"/api/scans/{an['scan_id']}/confirm", json=payload,
                          cookies=cookies, headers=headers)
    assert blocked.status_code == 409, blocked.text

    payload["category_confirmed"] = True
    saved = client.post(f"/api/scans/{an['scan_id']}/confirm", json=payload,
                        cookies=cookies, headers=headers)
    assert saved.status_code == 201, saved.text
    product_id = saved.json()["product_id"]
    stored = client.get(f"/api/products/{product_id}", cookies=cookies)
    assert stored.status_code == 200
    assert stored.json()["category"] == "Cosmetics"
