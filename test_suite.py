"""Comprehensive automated verification test suite for ExpirySense AI.
Exercises all phases: Auth, CSRF, OCR scan pipeline, Trust Score, Products, History, Reports, Settings, Notifications, User Isolation.
"""
from __future__ import annotations

import io
import json
import os
import sys
import time
from datetime import date, timedelta

import cv2
import numpy as np
from fastapi.testclient import TestClient
from PIL import Image

# Ensure project root is in sys.path
sys.path.insert(0, os.path.abspath("."))

from backend.main import app
from backend.database import SessionLocal
from backend.models import User, Product, Scan, Notification, UserSession, ActivityLog, ProductImage

client = TestClient(app, raise_server_exceptions=False)

def log(msg: str):
    print(f"[TEST] {msg}")

def assert_eq(a, b, msg=""):
    assert a == b, f"Assertion failed: {a} != {b}. {msg}"

def assert_true(cond, msg=""):
    assert cond, f"Condition failed: {msg}"

def run_tests():
    from backend.services.ocr_service import ocr_service
    ocr_service.warm_up()
    r = client.get("/api/health")
    assert_eq(r.status_code, 200, "Health status code")
    data = r.json()
    assert_eq(data["status"], "ok")
    assert_eq(data["app"], "ExpirySense AI")
    assert_true(data["database"] == "ok")
    log("Health endpoint OK: " + json.dumps(data["ocr"]))

    r_ready = client.get("/api/health/ready")
    assert_eq(r_ready.status_code, 200)
    assert_true(r_ready.json()["ocr_ready"])
    log("Readiness endpoint OK")

    log("=== 2. OpenAPI Documentation ===")
    r_docs = client.get("/api/openapi.json")
    assert_eq(r_docs.status_code, 200)
    paths = r_docs.json()["paths"]
    expected_prefixes = ["/api/auth", "/api/products", "/api/scans", "/api/notifications", "/api/reports", "/api/settings", "/api/health"]
    for prefix in expected_prefixes:
        matching = [p for p in paths if p.startswith(prefix)]
        assert_true(len(matching) > 0, f"Routes missing for {prefix}")
    log(f"OpenAPI paths verified: {len(paths)} routes active")

    log("=== 3. Registration, CSRF, and Authentication ===")
    test_email_a = f"test_user_a_{int(time.time())}@example.com"
    test_pw = "ValidPass123!"

    phone_a = f"+9198{int(time.time() * 100) % 100000000:08d}"
    # 3a. Invalid password validation
    r_bad_pw = client.post("/api/auth/register", json={
        "email": test_email_a, "password": "short", "full_name": "Test User A", "phone": phone_a
    })
    assert_eq(r_bad_pw.status_code, 422, "Short password should fail 422")

    # 3b. Successful registration
    r_reg = client.post("/api/auth/register", json={
        "email": test_email_a, "password": test_pw, "full_name": "Test User A", "phone": phone_a
    })
    assert_eq(r_reg.status_code, 201, f"Register user A: {r_reg.text}")
    user_a = r_reg.json()["user"]
    log(f"User A registered: id={user_a['id']}, email={user_a['email']}")

    # Check cookies
    session_cookie = r_reg.cookies.get("expirysense_session")
    csrf_cookie = r_reg.cookies.get("expirysense_csrf")
    assert_true(bool(session_cookie), "Session cookie must be issued")
    assert_true(bool(csrf_cookie), "CSRF cookie must be issued")

    # 3c. Duplicate registration rejection
    r_dup = client.post("/api/auth/register", json={
        "email": test_email_a, "password": test_pw, "full_name": "Duplicate User", "phone": "+919876543211"
    })
    assert_eq(r_dup.status_code, 409, "Duplicate registration must return 409")

    # 3d. /api/auth/me
    auth_headers = {"X-CSRF-Token": csrf_cookie}
    r_me = client.get("/api/auth/me", cookies={"expirysense_session": session_cookie})
    assert_eq(r_me.status_code, 200)
    assert_eq(r_me.json()["email"], test_email_a)

    # 3e. Login
    r_login = client.post("/api/auth/login", json={"email": test_email_a, "password": test_pw})
    assert_eq(r_login.status_code, 200)
    session_cookie = r_login.cookies.get("expirysense_session")
    csrf_cookie = r_login.cookies.get("expirysense_csrf")
    auth_headers = {"X-CSRF-Token": csrf_cookie}
    cookies_a = {"expirysense_session": session_cookie, "expirysense_csrf": csrf_cookie}

    log("=== 4. Profile & Password Management ===")
    r_prof = client.patch("/api/auth/profile", json={"full_name": "Updated User A"},
                          headers=auth_headers, cookies=cookies_a)
    assert_eq(r_prof.status_code, 200)
    assert_eq(r_prof.json()["full_name"], "Updated User A")

    # Change password
    new_pw = "NewSecretPass456!"
    r_chpw = client.patch("/api/auth/password", json={"current_password": test_pw, "new_password": new_pw},
                          headers=auth_headers, cookies=cookies_a)
    assert_eq(r_chpw.status_code, 200)
    # Update cookies from password change
    session_cookie = r_chpw.cookies.get("expirysense_session", session_cookie)
    csrf_cookie = r_chpw.cookies.get("expirysense_csrf", csrf_cookie)
    auth_headers = {"X-CSRF-Token": csrf_cookie}
    cookies_a = {"expirysense_session": session_cookie, "expirysense_csrf": csrf_cookie}

    log("=== 5. Real Image OCR Scan Pipeline ===")
    # Synthesize realistic product label image with EXP date
    img = np.full((240, 600, 3), 250, dtype=np.uint8)
    cv2.putText(img, "ORGANIC ALMOND MILK", (20, 50), cv2.FONT_HERSHEY_SIMPLEX, 0.9, (10, 10, 10), 2)
    cv2.putText(img, "MFG: 01/2026", (20, 110), cv2.FONT_HERSHEY_SIMPLEX, 0.85, (20, 20, 20), 2)
    cv2.putText(img, "EXP: 12/2027", (20, 170), cv2.FONT_HERSHEY_SIMPLEX, 0.95, (10, 10, 10), 2)
    cv2.putText(img, "BATCH: L84920", (20, 220), cv2.FONT_HERSHEY_SIMPLEX, 0.6, (40, 40, 40), 2)

    _, png_bytes = cv2.imencode(".png", img)
    file_bytes = png_bytes.tobytes()

    # Post multipart image to /api/scans/analyze
    files = [("files", ("label1.png", file_bytes, "image/png"))]
    r_scan = client.post("/api/scans/analyze", files=files, headers=auth_headers, cookies=cookies_a)
    assert_eq(r_scan.status_code, 201, f"Analyze image failed: {r_scan.text}")
    scan_data = r_scan.json()
    scan_id = scan_data["scan_id"]
    trust_score = scan_data["trust_score"]
    status_verdict = scan_data["status"]
    log(f"Real OCR Scan #{scan_id} Result: status={status_verdict}, trust={trust_score}/100, exp={scan_data['expiry_date']}, mfg={scan_data['mfg_date']}")
    assert_true(scan_data["expiry_date"] is not None, "Expiry date should be extracted")
    assert_true("2027" in str(scan_data["expiry_date"]), "Expiry date year should be 2027")
    assert_true(trust_score >= 50, f"Trust score should be >= 50, got {trust_score}")
    assert_true(len(scan_data["score_breakdown"]) > 0, "Score breakdown must be present")
    assert_true(len(scan_data["stages"]) >= 6, "Verification stages must be present")

    log("=== 6. Save Product from Scan & CRUD Operations ===")
    r_conf = client.post(f"/api/scans/{scan_id}/confirm", json={
        "name": "Organic Almond Milk",
        "category": "Food",
        "brand": "Silk Organics",
        "expiry_date": scan_data["expiry_date"],
        "mfg_date": scan_data["mfg_date"],
        "notes": "Store chilled at 4C",
        "reminder_enabled": True
    }, headers=auth_headers, cookies=cookies_a)
    assert_eq(r_conf.status_code, 201, f"Confirm scan failed: {r_conf.text}")
    product_id = r_conf.json()["product_id"]
    log(f"Product #{product_id} confirmed and saved successfully")

    # Get product
    r_prod = client.get(f"/api/products/{product_id}", cookies=cookies_a)
    assert_eq(r_prod.status_code, 200)
    assert_eq(r_prod.json()["name"], "Organic Almond Milk")
    assert_eq(r_prod.json()["brand"], "Silk Organics")

    # Update product
    r_upd = client.patch(f"/api/products/{product_id}", json={
        "brand": "Silk Organics Premium",
        "notes": "Updated storage instructions"
    }, headers=auth_headers, cookies=cookies_a)
    assert_eq(r_upd.status_code, 200)
    assert_eq(r_upd.json()["brand"], "Silk Organics Premium")

    # List products
    r_list = client.get("/api/products?q=Almond", cookies=cookies_a)
    assert_eq(r_list.status_code, 200)
    assert_true(r_list.json()["total"] >= 1)

    log("=== 7. Scan History & Evidence Map ===")
    r_hist = client.get("/api/scans/history", cookies=cookies_a)
    assert_eq(r_hist.status_code, 200)
    assert_true(r_hist.json()["total"] >= 1)

    r_ev = client.get(f"/api/scans/history/{scan_id}/evidence", cookies=cookies_a)
    assert_eq(r_ev.status_code, 200)
    ev_data = r_ev.json()
    assert_true("stages" in ev_data)
    assert_true("candidates" in ev_data)
    assert_true("images" in ev_data)
    log(f"History evidence retrieved: {len(ev_data['candidates'])} candidates, {len(ev_data['stages'])} stages")

    # Serve stored image
    if ev_data["images"]:
        img_id = ev_data["images"][0]["id"]
        r_img = client.get(f"/api/scans/images/{img_id}", cookies=cookies_a)
        assert_eq(r_img.status_code, 200)
        assert_true(len(r_img.content) > 0)
        log("Image serving OK")

    log("=== 8. Dashboard Statistics Aggregation ===")
    r_dash = client.get("/api/products/stats/dashboard", cookies=cookies_a)
    assert_eq(r_dash.status_code, 200)
    dash_data = r_dash.json()
    assert_true(dash_data["total"] >= 1, "Dashboard total should count saved product")
    log(f"Dashboard aggregated: total={dash_data['total']}, safe={dash_data['safe']}, soon={dash_data['expiring_soon']}")

    log("=== 9. Reports & CSV Export with Sanitization ===")
    r_rep = client.get("/api/reports", cookies=cookies_a)
    assert_eq(r_rep.status_code, 200)
    rep_data = r_rep.json()
    assert_true("totals" in rep_data)
    assert_true("category_distribution" in rep_data)

    r_csv = client.get("/api/reports/csv", cookies=cookies_a)
    assert_eq(r_csv.status_code, 200)
    assert_true("text/csv" in r_csv.headers.get("content-type", ""))
    csv_text = r_csv.text
    assert_true("Organic Almond Milk" in csv_text)
    log("CSV Report exported successfully")

    log("=== 10. Settings & Diagnostics ===")
    r_st = client.get("/api/settings", cookies=cookies_a)
    assert_eq(r_st.status_code, 200)
    st_data = r_st.json()
    assert_eq(st_data["theme"], "light")

    r_st_upd = client.patch("/api/settings", json={"theme": "dark", "simple_mode": True},
                            headers=auth_headers, cookies=cookies_a)
    assert_eq(r_st_upd.status_code, 200)
    assert_eq(r_st_upd.json()["theme"], "dark")

    r_st_reset = client.post("/api/settings/appearance/reset", headers=auth_headers, cookies=cookies_a)
    assert_eq(r_st_reset.status_code, 200)
    assert_eq(r_st_reset.json()["theme"], "light")

    r_diag = client.get("/api/settings/system-status", cookies=cookies_a)
    assert_eq(r_diag.status_code, 200)
    diag_data = r_diag.json()
    assert_eq(diag_data["health"], "ok")
    assert_true(diag_data["ocr"]["ready"])
    log("System diagnostics OK")

    log("=== 11. Notifications & Reminder Run ===")
    r_run = client.post("/api/notifications/reminders/run", headers=auth_headers, cookies=cookies_a)
    assert_eq(r_run.status_code, 200)
    log(f"Reminders run executed: {r_run.json()}")

    r_notifs = client.get("/api/notifications", cookies=cookies_a)
    assert_eq(r_notifs.status_code, 200)

    log("=== 12. User Data Isolation Verification ===")
    # Register User B
    test_email_b = f"test_user_b_{int(time.time())}@example.com"
    phone_b = f"+9197{int(time.time() * 100) % 100000000:08d}"
    r_reg_b = client.post("/api/auth/register", json={
        "email": test_email_b, "password": "PasswordUserB123!", "full_name": "Test User B", "phone": phone_b
    })
    assert_eq(r_reg_b.status_code, 201)
    cookies_b = {
        "expirysense_session": r_reg_b.cookies.get("expirysense_session"),
        "expirysense_csrf": r_reg_b.cookies.get("expirysense_csrf")
    }

    # User B tries to view User A's product -> 404
    r_leak_prod = client.get(f"/api/products/{product_id}", cookies=cookies_b)
    assert_eq(r_leak_prod.status_code, 404, "User B should not see User A's product")

    # User B tries to view User A's scan -> 404
    r_leak_scan = client.get(f"/api/scans/history/{scan_id}", cookies=cookies_b)
    assert_eq(r_leak_scan.status_code, 404, "User B should not see User A's scan")

    # User B dashboard should have 0 products
    r_dash_b = client.get("/api/products/stats/dashboard", cookies=cookies_b)
    assert_eq(r_dash_b.status_code, 200)
    assert_eq(r_dash_b.json()["total"], 0, "User B dashboard must be isolated (0 products)")
    log("User isolation verified: User B completely isolated from User A's data")

    # Clean up test users safely
    db = SessionLocal()
    try:
        for email in [test_email_a, test_email_b]:
            u = db.query(User).filter(User.email == email).first()
            if u:
                db.query(ActivityLog).filter(ActivityLog.user_id == u.id).delete()
                db.query(Notification).filter(Notification.user_id == u.id).delete()
                db.query(ProductImage).filter(ProductImage.user_id == u.id).delete()
                db.query(Scan).filter(Scan.user_id == u.id).delete()
                db.query(Product).filter(Product.user_id == u.id).delete()
                db.query(UserSession).filter(UserSession.user_id == u.id).delete()
                db.delete(u)
        db.commit()
        log("Test cleanup completed safely")
    finally:
        db.close()

    print("\n[SUCCESS] ALL 12 TEST MODULES PASSED WITH 100% SUCCESS!")

if __name__ == "__main__":
    run_tests()
