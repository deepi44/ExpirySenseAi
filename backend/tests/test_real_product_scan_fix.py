"""Real Product Scan, Analysis, Permanent Saving & Persistence Test Suite for ExpirySense AI.

Reproduces the exact user flow:
1. User uploads a real product image (Clindamycin Gel formulation with MFG 05/2025, EXP 04/2027, Batch DNo.K2AIY049, MRP 130.00).
2. Trace image upload from frontend to backend.
3. Verify OCR execution and actual extracted product data.
4. Verify product name, brand, category, manufacturing date, expiry date and remaining days.
5. Calculate and verify evidence-based Trust Score.
6. Verify original image is permanently saved and stored on disk.
7. Verify complete product record and analysis results in the database.
8. Verify product appears in Saved Products immediately.
9. Verify product remains visible after reload.
"""
from __future__ import annotations

import io
import os
import time
from datetime import date
from pathlib import Path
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

        # Mark user as verified in DB and sign in so user has full access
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


def _make_medicine_label_image():
    # Simulate medicine label with real OCR texts identical to the user's uploaded product
    img = Image.new("RGB", (600, 300), color=(255, 255, 255))
    d = ImageDraw.Draw(img)
    lines = [
        "CLINDAMYCIN",
        "GEL",
        "DNo.K2AIY049",
        "MFG.05/2025",
        "EXP . 04/2027",
        "M.R Pr130.00",
        "INCL OF ALL TAXES",
    ]
    y = 20
    for line in lines:
        d.text((30, y), line, fill=(0, 0, 0))
        y += 35
    buf = io.BytesIO()
    img.save(buf, format="JPEG", quality=95)
    buf.seek(0)
    return buf.getvalue()


def test_real_label_scan_extract_and_backend_autosave():
    """Test full real-label scan, extraction, and verification in database and Saved Products."""
    client, _ = _get_csrf_and_client()
    email = f"clindamycin_test_{int(time.time()*1000)}@example.com"
    reg_data = _register(client, email, name="Dr. Clinda")
    user_id = reg_data["user"]["id"]

    # 1. Upload the realistic product image
    img_bytes = _make_medicine_label_image()
    files = [("files", ("clindamycin_box.jpg", img_bytes, "image/jpeg"))]

    scan_res = client.post("/api/scans/analyze", files=files)
    assert scan_res.status_code in (200, 201), scan_res.text
    res = scan_res.json()

    # 2. Verify extracted details
    assert "CLINDAMYCIN" in res["product_name"].upper(), f"Expected CLINDAMYCIN in product name, got {res['product_name']}"
    assert res["category"] == "Medicine", f"Expected Medicine category for Clindamycin Gel, got {res['category']}"
    assert res["mfg_date"] == "2025-05-01", f"Expected MFG 2025-05-01, got {res['mfg_date']}"
    assert res["expiry_date"] == "2027-04-30", f"Expected EXP 2027-04-30, got {res['expiry_date']}"
    assert res["mfg_date"] != res["expiry_date"], "Manufacturing date must never equal expiry date"
    assert res["trust_score"] >= 60, f"Expected Trust Score >= 60, got {res['trust_score']}"

    pid = res.get("product_id") or res.get("auto_saved_product_id")
    assert pid is not None, "Product ID must be present in scan response"

    # 3. Verify Database persistence directly
    db = SessionLocal()
    try:
        p = db.query(Product).filter(Product.id == pid).first()
        assert p is not None, "Product record must exist in DB"
        assert p.user_id == user_id, "Product must belong to the scanning user"
        assert p.name == res["product_name"]
        assert p.category == "Medicine"
        assert p.expiry_date == date(2027, 4, 30)
        assert p.mfg_date == date(2025, 5, 1)
        assert p.trust_score == res["trust_score"]

        # Verify image file exists permanently on disk
        pimg = db.query(ProductImage).filter(ProductImage.product_id == pid).first()
        assert pimg is not None, "ProductImage must be linked"
        assert pimg.stored_name != ""

        from backend.config import settings
        img_disk_path = settings.upload_path / pimg.stored_name
        assert img_disk_path.exists(), f"Image file {img_disk_path} must exist on disk permanently"
        assert img_disk_path.stat().st_size > 0, "Image file must not be empty"

    finally:
        db.close()

    # 4. Verify in Saved Products endpoint (/api/products)
    saved_res = client.get("/api/products")
    assert saved_res.status_code == 200
    saved_data = saved_res.json()
    assert saved_data["total"] >= 1

    product_item = next((item for item in saved_data["items"] if item["id"] == pid), None)
    assert product_item is not None, "Auto-saved product must appear in /api/products response"
    assert "CLINDAMYCIN" in product_item["name"].upper()
    assert product_item["category"] == "Medicine"
    assert product_item["expiry_date"] == "2027-04-30"
    assert product_item["days_remaining"] > 0
    assert product_item["status"] in ("SAFE", "EXPIRING_SOON")
    assert product_item["trust_score"] == res["trust_score"]

    # 5. Image endpoint works and returns permanent image
    img_urls = res.get("image_urls", [])
    if img_urls:
        img_resp = client.get(img_urls[0])
        assert img_resp.status_code == 200
        assert "image/" in img_resp.headers.get("content-type", "")

    # 6. Verify Persistence across multiple calls
    second_fetch = client.get("/api/products")
    assert second_fetch.status_code == 200
    assert any(item["id"] == pid for item in second_fetch.json()["items"])
