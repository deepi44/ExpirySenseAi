"""ExpirySense AI — FastAPI application entry point.

Run:
  .\\.venv\\Scripts\\python.exe -m uvicorn backend.main:app --host 127.0.0.1 --port 8000
"""
from __future__ import annotations

import logging
import os
from contextlib import asynccontextmanager

from fastapi import FastAPI, Request
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import JSONResponse

from .config import BASE_DIR, settings
from .database import SessionLocal, init_db
from .models import User, UserSettings
from .routers import auth, health, notifications, products, reports, scans, settings as settings_router
from .security import hash_password
from .services.ocr_service import ocr_service

logging.basicConfig(level=logging.INFO,
                    format="%(asctime)s %(levelname)s %(name)s: %(message)s")
logger = logging.getLogger("expirysense")


def ensure_admin() -> None:
    """Idempotent first-run admin creation from ADMIN_EMAIL/ADMIN_PASSWORD.

    NEVER resets an existing account's password on restart.
    """
    email = (settings.admin_email or "").strip().lower()
    pw = settings.admin_password or ""
    if not email or not pw:
        logger.info("ADMIN_EMAIL/ADMIN_PASSWORD not both set - skipping admin bootstrap. "
                    "First account can be created via /api/auth/register.")
        return
    from sqlalchemy import select
    db = SessionLocal()
    try:
        existing = db.execute(select(User).where(User.email == email)).scalar_one_or_none()
        if existing:
            logger.info("Admin account %s already exists; password untouched.", email)
            return
        user = User(email=email, password_hash=hash_password(pw),
                    full_name="Administrator", is_admin=True)
        db.add(user)
        db.flush()
        db.add(UserSettings(user_id=user.id))
        db.commit()
        logger.info("Created initial administrator account: %s", email)
    finally:
        db.close()


_scheduler = None
_scheduler_lock = None


def start_scheduler() -> None:
    """Start one APScheduler instance per process. Honest state reporting."""
    global _scheduler, _scheduler_lock
    from .services.reminder_service import run_archive_job, run_reminder_job, scheduler_state
    from .services.scheduler_lock import SchedulerLock

    if not settings.scheduler_enabled or os.environ.get("PYTEST_CURRENT_TEST") or os.environ.get("TESTING"):
        scheduler_state["enabled"] = False
        logger.info("Scheduler disabled by configuration or during testing.")
        return
    if _scheduler is not None and _scheduler.running:
        logger.info("Scheduler already running in this process; not starting another.")
        return
    try:
        from apscheduler.schedulers.background import BackgroundScheduler
    except Exception as exc:
        scheduler_state["enabled"] = False
        scheduler_state["last_error"] = f"APScheduler unavailable: {exc}"
        logger.error("APScheduler unavailable: %s", exc)
        return

    # Only one process (uvicorn worker) may run reminder/archive jobs.
    lock = SchedulerLock(BASE_DIR / "scheduler.lock")
    if not lock.acquire():
        scheduler_state["enabled"] = False
        scheduler_state["running"] = False
        scheduler_state["last_error"] = "Another process owns the scheduler lock."
        logger.info("Scheduler lock held by another process; not starting here.")
        return
    _scheduler_lock = lock

    scheduler = BackgroundScheduler(timezone="Asia/Kolkata")
    scheduler.add_job(run_reminder_job, "interval",
                      minutes=settings.scheduler_interval_minutes,
                      id="reminders", replace_existing=True, max_instances=1,
                      coalesce=True)
    scheduler.add_job(run_archive_job, "cron", hour=3, minute=17,
                      id="archive", replace_existing=True, max_instances=1,
                      coalesce=True)
    scheduler.start()
    _scheduler = scheduler
    scheduler_state["enabled"] = True
    scheduler_state["running"] = bool(scheduler.running)
    logger.info("Scheduler started: reminders every %s min, archive daily 03:17 IST.",
                settings.scheduler_interval_minutes)


def stop_scheduler() -> None:
    global _scheduler, _scheduler_lock
    from .services.reminder_service import scheduler_state

    if _scheduler is not None:
        try:
            _scheduler.shutdown(wait=False)
        except Exception:
            logger.exception("Scheduler shutdown failed")
        finally:
            _scheduler = None
    if _scheduler_lock is not None:
        _scheduler_lock.release()
        _scheduler_lock = None
    scheduler_state["running"] = False


@asynccontextmanager
async def lifespan(app: FastAPI):
    settings.upload_path.mkdir(parents=True, exist_ok=True)
    (BASE_DIR / "dataset" / "images").mkdir(parents=True, exist_ok=True)
    init_db()
    ensure_admin()
    start_scheduler()
    # Warm the OCR engine in the background so the first scan isn't blocked by
    # model loading; readiness is reported honestly via /api/health.
    import threading
    if not os.environ.get("PYTEST_CURRENT_TEST") and not os.environ.get("TESTING"):
        threading.Thread(target=ocr_service.warm_up, daemon=True, name="ocr-warmup").start()
    try:
        yield
    finally:
        stop_scheduler()


docs_url = "/docs" if settings.docs_enabled else None
redoc_url = "/redoc" if settings.docs_enabled else None
openapi_url = "/openapi.json" if settings.docs_enabled else None

app = FastAPI(
    title=settings.app_name,
    version=settings.app_version,
    description=("Intelligent Product Expiry Verification System: real OpenCV quality "
                 "assessment, EasyOCR text recognition, date-role classification, "
                 "multi-image evidence fusion and explainable trust scoring."),
    lifespan=lifespan,
    docs_url=docs_url,
    redoc_url=redoc_url,
    openapi_url=openapi_url,
)

app.add_middleware(
    CORSMiddleware,
    allow_origins=settings.cors_origins,
    allow_origin_regex=r"^https?://(localhost|127\.0\.0\.1)(:\d+)?$",
    allow_credentials=True,
    allow_methods=["*"],
    allow_headers=["*"],
    expose_headers=["Content-Disposition", "Set-Cookie"],
)


def check_https_redirect(proto: str, host: str, url_str: str) -> str | None:
    """Determine if an incoming request must be upgraded to HTTPS."""
    is_production = settings.is_production or settings.enforce_https
    is_local = host in ("localhost", "127.0.0.1", "testclient") or host.endswith(".local")
    if is_production and proto != "https" and not is_local:
        if url_str.startswith("http://"):
            return "https://" + url_str[7:]
        return "https://" + url_str
    return None


@app.middleware("http")
async def enforce_https_and_security_headers(request: Request, call_next):
    """1. Enforce HTTPS for production requests.
    2. Add Strict-Transport-Security (HSTS), X-Content-Type-Options, X-Frame-Options, Referrer-Policy.
    """
    from fastapi.responses import RedirectResponse
    is_production = settings.is_production or settings.enforce_https
    proto = request.headers.get("x-forwarded-proto", request.url.scheme).lower()
    host = request.url.hostname or ""
    is_local = host in ("localhost", "127.0.0.1", "testclient") or host.endswith(".local")

    redirect_url = check_https_redirect(proto, host, str(request.url))
    if redirect_url:
        return RedirectResponse(url=redirect_url, status_code=status.HTTP_301_MOVED_PERMANENTLY)

    response = await call_next(request)

    response.headers.setdefault("X-Content-Type-Options", "nosniff")
    response.headers.setdefault("X-Frame-Options", "DENY")
    response.headers.setdefault("Referrer-Policy", "same-origin")

    if (proto == "https" or is_production) and not is_local:
        response.headers.setdefault("Strict-Transport-Security", "max-age=31536000; includeSubDomains; preload")

    return response


@app.exception_handler(Exception)
async def unhandled_exception_handler(request: Request, exc: Exception):
    logger.exception("Unhandled error on %s %s", request.method, request.url.path)
    return JSONResponse(status_code=500, content={
        "detail": "Internal server error. Check the backend logs for the traceback."})


# Routers. CSRF double-submit is enforced per-route via dependencies.verify_csrf
# wired through the Cookie/Header check applied globally below.
from .dependencies import verify_csrf  # noqa: E402
from fastapi import Depends  # noqa: E402

protected = [Depends(verify_csrf)]

app.include_router(health.router)
app.include_router(auth.router)
app.include_router(products.router, dependencies=protected)
app.include_router(scans.router, dependencies=protected)
app.include_router(notifications.router, dependencies=protected)
app.include_router(reports.router, dependencies=protected)
app.include_router(settings_router.router, dependencies=protected)


@app.get("/api/csrf")
def issue_csrf(request: Request):
    """Bootstrap cryptographically signed CSRF token with expiration timestamp for clients."""
    from fastapi.responses import JSONResponse as _JSON
    from .security import generate_csrf_token, is_cookie_secure, verify_csrf_token

    token = request.cookies.get(settings.csrf_cookie_name, "")
    valid, reason = verify_csrf_token(token) if token else (False, "missing")

    if not valid:
        token = generate_csrf_token()
        resp = _JSON(content={"csrf_token": token})
        resp.set_cookie(
            key=settings.csrf_cookie_name,
            value=token,
            max_age=settings.csrf_token_ttl_hours * 3600,
            httponly=False,
            samesite=settings.cookie_samesite.lower(),
            secure=is_cookie_secure(request),
            path="/",
        )
        return resp
    return {"csrf_token": token}


@app.get("/api/config")
def public_config():
    """Public frontend configuration (Supabase URL and publishable anon key)."""
    return {
        "app_name": settings.app_name,
        "supabase_url": settings.supabase_url,
        "supabase_anon_key": settings.supabase_anon_key,
    }


if settings.docs_enabled:
    @app.get("/api/openapi.json", include_in_schema=False)
    def api_openapi_json():
        """Compatibility route for clients and tests requesting /api/openapi.json."""
        return JSONResponse(content=app.openapi())

    @app.get("/api/docs", include_in_schema=False)
    async def api_docs():
        """Compatibility route for clients requesting /api/docs."""
        from fastapi.openapi.docs import get_swagger_ui_html
        return get_swagger_ui_html(openapi_url="/api/openapi.json", title=f"{app.title} - Swagger UI")

    @app.get("/api/redoc", include_in_schema=False)
    async def api_redoc():
        """Compatibility route for clients requesting /api/redoc."""
        from fastapi.openapi.docs import get_redoc_html
        return get_redoc_html(openapi_url="/api/openapi.json", title=f"{app.title} - ReDoc")


frontend_dir = BASE_DIR / "frontend"
if frontend_dir.is_dir():
    from fastapi.staticfiles import StaticFiles
    app.mount("/", StaticFiles(directory=str(frontend_dir), html=True), name="frontend")



