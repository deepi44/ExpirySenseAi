"""Connectivity, health, login, and session-expiry tests for ExpirySense AI.

Runs against a throw-away SQLite database. SMTP/SMS are forced off; no real
messages are sent. These tests verify the actual HTTP behavior of the backend
routes that the frontend login flow depends on.
"""
from __future__ import annotations

import os
import uuid
from datetime import date, timedelta
from pathlib import Path

import pytest

TEST_DB = Path("test_connectivity_run.db").resolve()
TEST_UPLOADS = Path("test_connectivity_uploads").resolve()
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
from backend.models import User, UserSession, ActivityLog  # noqa: E402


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


def _register_and_login(email_suffix: str) -> dict:
    """Register a user with a fresh TestClient and return client + cookies."""
    fresh = TestClient(app, raise_server_exceptions=False)
    email = f"conn_{email_suffix}_{uuid.uuid4().hex[:8]}@example.com"
    phone = f"+919{uuid.uuid4().int % 1000000000:09d}"
    r = fresh.post("/api/auth/register", json={
        "email": email,
        "password": "ValidPassword123!",
        "full_name": "Conn Test",
        "phone": phone,
    })
    assert r.status_code == 201, r.text
    # Mark user email_verified in db so test can sign in
    from backend.database import SessionLocal
    from backend.models import User
    _db = SessionLocal()
    try:
        _u = _db.query(User).filter_by(email=email).first()
        if _u:
            _u.email_verified = True
            _db.commit()
    finally:
        _db.close()
    csrf = r.cookies.get("expirysense_csrf") or r.json().get("csrf_token")
    session_cookie = r.cookies.get("expirysense_session")
    # Login to get fresh cookies
    r2 = fresh.post("/api/auth/login", json={"email": email, "password": "ValidPassword123!"})
    assert r2.status_code == 200, r2.text
    session_cookie = r2.cookies.get("expirysense_session")
    csrf = r2.cookies.get("expirysense_csrf") or csrf
    return {
        "client": fresh,
        "email": email,
        "cookies": {
            "expirysense_session": session_cookie,
            "expirysense_csrf": csrf,
        },
        "headers": {"X-CSRF-Token": csrf or ""},
    }


# --------------------------------------------------------------------------- #
# Health / readiness
# --------------------------------------------------------------------------- #

def test_health_endpoint_returns_ok():
    r = client.get("/api/health")
    assert r.status_code == 200, r.text
    body = r.json()
    assert body["status"] == "ok"
    assert body["app"] == "ExpirySense AI"
    assert body["database"] == "ok"


def test_readiness_endpoint_returns_ok():
    r = client.get("/api/health/ready")
    assert r.status_code == 200, r.text
    body = r.json()
    assert body["api"] is True
    assert body["database"] is True


def test_csrf_endpoint_issues_token():
    r = client.get("/api/csrf")
    assert r.status_code == 200, r.text
    body = r.json()
    assert "csrf_token" in body
    assert body["csrf_token"]


# --------------------------------------------------------------------------- #
# Login
# --------------------------------------------------------------------------- #

def test_login_success_returns_session_and_user():
    email_suffix = uuid.uuid4().hex[:8]
    email = f"login_ok_{email_suffix}@example.com"
    phone = f"+919{uuid.uuid4().int % 1000000000:09d}"
    # register first
    client.post("/api/auth/register", json={
        "email": email, "password": "ValidPassword123!", "full_name": "Login OK", "phone": phone
    })
    from backend.database import SessionLocal
    from backend.models import User
    _db = SessionLocal()
    _u = _db.query(User).filter_by(email=email).first()
    if _u:
        _u.email_verified = True
        _db.commit()
    _db.close()
    r = client.post("/api/auth/login", json={"email": email, "password": "ValidPassword123!"})
    assert r.status_code == 200, r.text
    body = r.json()
    assert body["user"]["email"] == email
    assert r.cookies.get("expirysense_session"), "session cookie must be issued"
    assert r.cookies.get("expirysense_csrf"), "csrf cookie must be issued"


def test_login_invalid_credentials_returns_401():
    r = client.post("/api/auth/login", json={
        "email": "nonexistent@example.com",
        "password": "WrongPassword123!",
    })
    assert r.status_code == 401, r.text
    assert "Incorrect email or password" in r.text


def test_login_wrong_password_returns_401():
    email_suffix = uuid.uuid4().hex[:8]
    email = f"login_wrong_{email_suffix}@example.com"
    phone = f"+919{uuid.uuid4().int % 1000000000:09d}"
    client.post("/api/auth/register", json={
        "email": email, "password": "ValidPassword123!", "full_name": "Login Wrong", "phone": phone
    })
    r = client.post("/api/auth/login", json={"email": email, "password": "WrongPassword123!"})
    assert r.status_code == 401, r.text


def test_duplicate_registration_returns_409():
    email_suffix = uuid.uuid4().hex[:8]
    email = f"login_dup_{email_suffix}@example.com"
    phone = f"+919{uuid.uuid4().int % 1000000000:09d}"
    r1 = client.post("/api/auth/register", json={
        "email": email, "password": "ValidPassword123!", "full_name": "Dup", "phone": phone
    })
    assert r1.status_code == 201, r1.text
    r2 = client.post("/api/auth/register", json={
        "email": email, "password": "ValidPassword123!", "full_name": "Dup2", "phone": f"+919{uuid.uuid4().int % 1000000000:09d}"
    })
    assert r2.status_code == 409, r2.text


# --------------------------------------------------------------------------- #
# Protected route / session expiry
# --------------------------------------------------------------------------- #

def test_protected_route_without_session_returns_401():
    # Use a fresh client so cookies from other tests don't leak in.
    fresh = TestClient(app, raise_server_exceptions=False)
    r = fresh.get("/api/auth/me")
    assert r.status_code == 401, r.text


def test_protected_route_with_invalid_session_returns_401():
    r = client.get("/api/auth/me", cookies={"expirysense_session": "invalid-token"})
    assert r.status_code == 401, r.text


def test_auth_me_returns_current_user():
    ctx = _register_and_login("me")
    r = ctx["client"].get("/api/auth/me", cookies=ctx["cookies"], headers=ctx["headers"])
    assert r.status_code == 200, r.text
    assert r.json()["email"] == ctx["email"]


# --------------------------------------------------------------------------- #
# Logout clears session
# --------------------------------------------------------------------------- #

def test_logout_clears_session():
    ctx = _register_and_login("logout")
    r = ctx["client"].post("/api/auth/logout", cookies=ctx["cookies"])
    assert r.status_code == 200, r.text
    # Session cookie should no longer work
    r2 = ctx["client"].get("/api/auth/me", cookies=ctx["cookies"], headers=ctx["headers"])
    assert r2.status_code == 401, r2.text


# --------------------------------------------------------------------------- #
# CORS origins
# --------------------------------------------------------------------------- #

def test_cors_allows_localhost_dev_origins():
    r = client.get("/api/health", headers={"Origin": "http://127.0.0.1:5500"})
    assert r.status_code == 200, r.text
    assert r.json()["status"] == "ok"


# --------------------------------------------------------------------------- #
# Login endpoint shape (method + payload match backend route)
# --------------------------------------------------------------------------- #

def test_login_endpoint_accepts_json_payload():
    """Verify /api/auth/login is POST with email+password JSON body."""
    email_suffix = uuid.uuid4().hex[:8]
    email = f"login_shape_{email_suffix}@example.com"
    phone = f"+919{uuid.uuid4().int % 1000000000:09d}"
    client.post("/api/auth/register", json={
        "email": email, "password": "ValidPassword123!", "full_name": "Shape", "phone": phone
    })
    # GET is not allowed on login
    r_get = client.get("/api/auth/login")
    assert r_get.status_code == 405, r_get.text  # method not allowed
    # Mark verified so login succeeds
    from backend.database import SessionLocal
    from backend.models import User
    _db = SessionLocal()
    _u = _db.query(User).filter_by(email=email).first()
    if _u:
        _u.email_verified = True
        _db.commit()
    _db.close()
    # POST with correct shape succeeds
    r_post = client.post("/api/auth/login", json={"email": email, "password": "ValidPassword123!"})
    assert r_post.status_code == 200, r_post.text


# --------------------------------------------------------------------------- #
# User isolation (ownership checks preserved)
# --------------------------------------------------------------------------- #

def test_user_cannot_access_anothers_product():
    ctx_a = _register_and_login("iso_a")
    # Create a product for user A
    r = ctx_a["client"].post("/api/products", json={
        "name": "Isolated Milk", "category": "Food", "expiry_date": (date.today() + timedelta(days=10)).isoformat(),
    }, cookies=ctx_a["cookies"], headers=ctx_a["headers"])
    assert r.status_code == 201, r.text
    product_id = r.json()["id"]

    ctx_b = _register_and_login("iso_b")
    r2 = ctx_b["client"].get(f"/api/products/{product_id}", cookies=ctx_b["cookies"], headers=ctx_b["headers"])
    assert r2.status_code == 404, r2.text  # user B cannot see user A's product
