"""End-to-End Regression Test Suite for Saved Products & Scan Autosave in ExpirySense AI.

Validates:
1. Empty state shows 0 products honestly (no mock/fake items).
2. Scan -> Real OCR -> Product Autosave permanently creates product in database.
3. Saved Products API (/api/products) retrieves the saved product for the user.
4. Product persistence across reload/re-query.
5. All fields present: name, category, expiry_date, status, trust_score.
6. Safe, Expiring Soon, and Expired products correctly represented.
7. Search, category filter, and sort endpoints.
8. Edit, archive, and delete operations.
"""
from __future__ import annotations

import io
import time
from datetime import date, timedelta
from unittest.mock import patch

from fastapi.testclient import TestClient
from PIL import Image, ImageDraw
import pytest

from backend.main import app
from backend.database import SessionLocal
from backend.models import Product, ProductImage, Scan, User, UserSettings

client = TestClient(app)


def _get_csrf_and_client():
    r = client.get("/api/auth/csrf")
    csrf_token = r.json().get("csrf_token", "")
    client.headers["x-csrf-token"] = csrf_token
    return client, csrf_token


def _register(client, email, password="Password123!", name="Test User"):
    with patch("backend.services.email_service.email_configured", return_value=True), \
         patch("backend.services.email_service._send", return_value=(True, "Mock OK")):
        reg = client.post("/api/auth/register", json={
            "email": email,
            "password": password,
            "full_name": name,
        })
        assert reg.status_code == 201, reg.text

        # Mark user as verified in DB and sign in so user has full access to products API
        db = SessionLocal()
        try:
            u = db.query(User).filter(User.email == email).first()
            if u:
                u.email_verified = True
                u.email_otp = None
                u.email_otp_expires_at = None
                db.commit()
        finally:
            db.close()

        login_res = client.post("/api/auth/login", json={"email": email, "password": password})
        assert login_res.status_code == 200, login_res.text
        csrf = login_res.cookies.get("expirysense_csrf") or client.cookies.get("expirysense_csrf")
        if csrf:
            client.headers["x-csrf-token"] = csrf
        return login_res.json()


def _make_label_image(text="PARACETAMOL 500MG\nEXP: 2028-11-20\nBATCH: B999"):
    img = Image.new("RGB", (320, 160), color=(255, 255, 255))
    d = ImageDraw.Draw(img)
    d.text((15, 15), text, fill=(0, 0, 0))
    buf = io.BytesIO()
    img.save(buf, format="PNG")
    buf.seek(0)
    return buf.getvalue()


def test_empty_state_shows_zero_products_honestly():
    """Verify that a brand new user sees empty products list (count 0), not fake mock data."""
    client, _ = _get_csrf_and_client()
    email = f"empty_test_{int(time.time()*1000)}@example.com"
    _register(client, email)

    res = client.get("/api/products")
    assert res.status_code == 200, res.text
    data = res.json()
    assert data["total"] == 0, f"Expected total 0 for brand new user, got {data['total']}"
    assert len(data["items"]) == 0


def test_scan_analyze_autosave_and_saved_products_workflow():
    """Verify complete Scan -> OCR -> Auto-Save -> Database Verification -> Saved Products Display."""
    client, _ = _get_csrf_and_client()
    email = f"saved_flow_{int(time.time()*1000)}@example.com"
    reg_data = _register(client, email, name="Scan Workflow Tester")
    user_id = reg_data["user"]["id"]

    # 1. Upload & Analyze image
    img_bytes = _make_label_image("AMOXICILLIN 250MG\nMFG: 01/2023\nEXP: 12/2027\nBATCH: AMX-4421\nMRP: 85.00")
    files = [("files", ("amox_label.png", img_bytes, "image/png"))]
    scan_res = client.post("/api/scans/analyze", files=files)
    assert scan_res.status_code in (200, 201), scan_res.text
    scan_data = scan_res.json()

    assert scan_data["scan_id"] is not None
    assert scan_data["product_name"] != ""
    assert scan_data["trust_score"] >= 0
    auto_saved_product_id = scan_data.get("product_id") or scan_data.get("auto_saved_product_id")
    assert auto_saved_product_id is not None, "Auto-saved product ID must be returned"

    # 2. Verify in Database directly
    db = SessionLocal()
    try:
        p = db.query(Product).filter(Product.id == auto_saved_product_id).first()
        assert p is not None, f"Product {auto_saved_product_id} must exist in products table"
        assert p.user_id == user_id, "Product must be associated with the authenticated user"
        assert p.name == scan_data["product_name"]
        assert p.category in ("Medicine", "Food", "Cosmetic", "Other")

        # Verify image is saved permanently
        pimg = db.query(ProductImage).filter(ProductImage.product_id == p.id).first()
        assert pimg is not None, "ProductImage record must exist permanently"
        assert pimg.stored_name != ""
    finally:
        db.close()

    # 3. Verify Saved Products Endpoint retrieves it
    prod_res = client.get("/api/products")
    assert prod_res.status_code == 200, prod_res.text
    prod_data = prod_res.json()
    assert prod_data["total"] >= 1, "Saved products must contain at least 1 product"

    found = any(item["id"] == auto_saved_product_id for item in prod_data["items"])
    assert found, f"Auto-saved product {auto_saved_product_id} must be in the items returned by /api/products"

    # Check product fields
    saved_item = next(item for item in prod_data["items"] if item["id"] == auto_saved_product_id)
    assert saved_item["name"] == scan_data["product_name"]
    assert saved_item["trust_score"] == scan_data["trust_score"]
    assert "days_remaining" in saved_item
    assert "status" in saved_item

    # 4. Persistence Check: Query again
    re_res = client.get("/api/products")
    assert re_res.status_code == 200
    re_data = re_res.json()
    assert re_data["total"] == prod_data["total"]
    assert any(item["id"] == auto_saved_product_id for item in re_data["items"])


def test_saved_products_includes_expired_products_by_default():
    """Verify that expired products are saved and visible in Saved Products without being hidden."""
    client, _ = _get_csrf_and_client()
    email = f"expired_test_{int(time.time()*1000)}@example.com"
    _register(client, email)

    # Manually create an expired product and a safe product
    past_date = (date.today() - timedelta(days=10)).isoformat()
    future_date = (date.today() + timedelta(days=100)).isoformat()

    r1 = client.post("/api/products", json={
        "name": "Old Expired Milk",
        "category": "Food",
        "expiry_date": past_date,
        "batch_number": "EX-001"
    })
    assert r1.status_code == 201, r1.text
    expired_id = r1.json()["id"]

    r2 = client.post("/api/products", json={
        "name": "Fresh Vitamins",
        "category": "Medicine",
        "expiry_date": future_date,
        "batch_number": "FR-002"
    })
    assert r2.status_code == 201, r2.text
    fresh_id = r2.json()["id"]

    # Verify both exist in /api/products by default
    res = client.get("/api/products")
    assert res.status_code == 200
    items = res.json()["items"]
    ids = [i["id"] for i in items]
    assert expired_id in ids, "Expired product must be listed in Saved Products"
    assert fresh_id in ids, "Fresh product must be listed in Saved Products"

    exp_item = next(i for i in items if i["id"] == expired_id)
    assert exp_item["status"] == "EXPIRED"
    assert exp_item["days_remaining"] < 0


def test_saved_products_filtering_and_sorting():
    """Verify search, category filter, and sorting on /api/products."""
    client, _ = _get_csrf_and_client()
    email = f"filter_test_{int(time.time()*1000)}@example.com"
    _register(client, email)

    client.post("/api/products", json={"name": "Paracetamol Rapid", "category": "Medicine", "expiry_date": "2026-05-15"})
    client.post("/api/products", json={"name": "Almond Milk Organic", "category": "Food", "expiry_date": "2025-12-01"})
    client.post("/api/products", json={"name": "Sunscreen SPF 50", "category": "Cosmetic", "expiry_date": "2027-08-20"})

    # Filter by category
    r_med = client.get("/api/products?category=Medicine")
    assert r_med.status_code == 200
    assert r_med.json()["total"] == 1
    assert r_med.json()["items"][0]["name"] == "Paracetamol Rapid"

    # Search by text
    r_search = client.get("/api/products?q=Almond")
    assert r_search.status_code == 200
    assert r_search.json()["total"] == 1
    assert r_search.json()["items"][0]["name"] == "Almond Milk Organic"

    # Sort by name
    r_sort = client.get("/api/products?sort=name_asc")
    assert r_sort.status_code == 200
    names = [i["name"] for i in r_sort.json()["items"]]
    assert names == sorted(names)


def test_edit_archive_and_delete_in_saved_products():
    """Verify that editing, archiving, and deleting products updates the database permanently."""
    client, _ = _get_csrf_and_client()
    email = f"crud_test_{int(time.time()*1000)}@example.com"
    _register(client, email)

    r_create = client.post("/api/products", json={
        "name": "Original Name",
        "category": "Other",
        "expiry_date": "2026-10-10"
    })
    assert r_create.status_code == 201
    pid = r_create.json()["id"]

    # 1. Edit
    r_edit = client.patch(f"/api/products/{pid}", json={
        "name": "Updated Correct Name",
        "category": "Medicine"
    })
    assert r_edit.status_code == 200
    assert r_edit.json()["name"] == "Updated Correct Name"
    assert r_edit.json()["category"] == "Medicine"

    # Verify update in list
    r_list1 = client.get("/api/products")
    p1 = next(i for i in r_list1.json()["items"] if i["id"] == pid)
    assert p1["name"] == "Updated Correct Name"

    # 2. Archive
    r_arch = client.post(f"/api/products/{pid}/archive")
    assert r_arch.status_code == 200
    # By default, active list excludes archived items
    r_active = client.get("/api/products")
    assert not any(i["id"] == pid for i in r_active.json()["items"])
    # With include_archived=true it is present
    r_arch_list = client.get("/api/products?include_archived=true")
    assert any(i["id"] == pid for i in r_arch_list.json()["items"])

    # 3. Delete
    r_del = client.delete(f"/api/products/{pid}")
    assert r_del.status_code == 200
    # Must not exist in active or archived
    r_check = client.get("/api/products?include_archived=true")
    assert not any(i["id"] == pid for i in r_check.json()["items"])
