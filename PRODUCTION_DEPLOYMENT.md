# ExpirySense AI — Production Deployment Guide

This guide covers deploying the existing ExpirySense AI stack (FastAPI backend +
static HTML/JS frontend) to production. It does **not** redesign or rebuild the
application — it configures the existing code for secure, reliable production
operation.

> **Important:** Publishing the static frontend files alone does **not** deploy
> the FastAPI backend. The backend must be hosted separately (or on the same
> origin) and reachable at the API base URL configured in the frontend.

---

## 1. Architecture options

| Option | Description | When to use |
|--------|-------------|-------------|
| **Same origin** | Frontend and backend served from the same host/port (backend serves static files on port 8000). `api.js` resolves to same-origin automatically. | Simplest deployment; single host. |
| **Split origin** | Frontend on one domain (e.g. `https://app.example.com`), backend on another (e.g. `https://api.example.com`). You **must** set `window.__EXPIRYSENSE_API_BASE__` or `data-api-base` to the backend origin and configure CORS. | Separate teams, CDN for frontend, specialized backend hosting. |

---

## 2. Backend hosting requirements

- **Runtime:** Python 3.10+, dependencies from `requirements.txt`
- **Process:** `uvicorn backend.main:app --host 0.0.0.0 --port $PORT` (behind a reverse proxy)
- **Process manager:** systemd, supervisor, Docker, or your platform's equivalent
- **Reverse proxy:** nginx, Cloudflare, ALB, etc. terminating HTTPS and forwarding to uvicorn
- **Database:** The existing SQLite file (`expirysense.db`) is **not safe on an ephemeral filesystem**. Use a persistent volume or migrate to PostgreSQL (SQLAlchemy models are already defined; change `DATABASE_URL` in `.env`).

### Required environment variables (production)

Copy `.env` to `.env.production` and set:

```env
APP_NAME=ExpirySense AI
APP_VERSION=1.0.0
FRONTEND_ORIGIN=https://app.example.com          # your frontend origin
EXTRA_CORS_ORIGINS=https://app.example.com       # restrict to deployed frontend

SECRET_KEY=<strong random string - generate with openssl rand -hex 32>
SESSION_HOURS=72
COOKIE_SECURE=true                               # HTTPS in production

ADMIN_EMAIL=admin@example.com
ADMIN_PASSWORD=<strong admin password>

DATABASE_URL=sqlite:///./data/expirysense.db     # on a PERSISTENT volume
UPLOAD_DIR=./data/uploads
MAX_UPLOAD_MB=10
MAX_UPLOAD_FILES=5
MAX_IMAGE_PIXELS=40000000

OCR_LANGUAGES=en
OCR_DEVICE=cpu
OCR_MODEL_DIR=
TESSERACT_FALLBACK=false

SCHEDULER_ENABLED=true
SCHEDULER_INTERVAL_MINUTES=15
REMINDER_OFFSET_DAYS=30,15,7,3,1
DEFAULT_EXPIRY_SOON_DAYS=30
ARCHIVE_POLICY_DAYS=30

# SMTP email (optional — reminders fall back to in-app if not configured)
SMTP_ENABLED=true
SMTP_HOST=smtp.gmail.com
SMTP_PORT=587
SMTP_USERNAME=<your app email>
SMTP_PASSWORD=<your app password / app token>
SMTP_USE_TLS=true
SMTP_FROM_EMAIL=<your app email>
NOTIFICATION_EMAIL=<your app email>

# SMS (optional — not required for core app)
SMS_PROVIDER=
SMS_API_KEY=
SMS_API_SECRET=
SMS_SENDER_ID=
SMS_OTP_TTL_MINUTES=10
SMS_TEST_MODE=false

# Supabase (existing auth integration — keep current values or rotate keys)
SUPABASE_URL=https://vvwqwmlglpflugahhmqq.supabase.co
SUPABASE_ANON_KEY=<your publishable anon key>
SUPABASE_JWT_SECRET=

DOCS_ENABLED=false
```

> Never commit `.env.production` or any file containing secrets to version control.
> `SECRET_KEY` is used for session hashing — generate a unique value per deployment.

### Persistent storage

- `expirysense.db` must live on a persistent volume (not an ephemeral container layer).
- `./uploads` (product images) must live on a persistent volume.
- Back up both regularly.

### Systemd example (`/etc/systemd/system/expirysense.service`)

```ini
[Unit]
Description=ExpirySense AI FastAPI backend
After=network.target

[Service]
Type=simple
WorkingDirectory=/opt/expirysense
Environment=ENV_FILE=/opt/expirysense/.env.production
ExecStart=/opt/expirysense/.venv/Scripts/python.exe -m uvicorn backend.main:app --host 0.0.0.0 --port 8000
Restart=always
RestartSec=5
User=expirysense
Group=expirysense

[Install]
WantedBy=multi-user.target
```

---

## 3. Frontend configuration for production

The frontend is static HTML/JS. It does **not** need a build step. Configure the
API base URL using one of these methods (in priority order):

### Method A — Runtime override (recommended for container/CDN)

Before the scripts load, set the global in your hosting platform's config or
inline in the HTML:

```html
<script>
  window.__EXPIRYSENSE_API_BASE__ = "https://api.example.com";
</script>
<script src="js/api-config.js"></script>
<script src="js/api.js"></script>
```

### Method B — Script data attribute

```html
<script src="js/api-config.js" data-api-base="https://api.example.com"></script>
<script src="js/api.js"></script>
```

### What NOT to do

- Do **not** leave `window.__EXPIRYSENSE_API_BASE__` unset in production. The
  config will throw a clear error instead of silently sending requests to the
  visitor's `localhost:8000`.
- Do **not** put SMTP passwords, SMS API secrets, or `SECRET_KEY` in frontend
  config — those are backend-only environment variables.

---

## 4. CORS configuration (production)

In `.env.production`, restrict `EXTRA_CORS_ORIGINS` to your actual frontend
origin(s):

```
FRONTEND_ORIGIN=https://app.example.com
EXTRA_CORS_ORIGINS=https://app.example.com
```

The backend's `main.py` also allows any `localhost`/`127.0.0.1` origin via
regex for local development. In production, only your listed origins are
accepted.

---

## 5. HTTPS

Terminate HTTPS at your reverse proxy/load balancer. Set `COOKIE_SECURE=true`
so session and CSRF cookies are only sent over HTTPS. The backend sets
`SameSite=lax` on cookies.

---

## 6. Health checks

The backend exposes:

- `GET /api/health` — DB ping, OCR readiness, scheduler state
- `GET /api/health/ready` — OCR engine readiness, DB, scheduler enabled flag

Configure your load balancer / platform health check to hit `GET /api/health`
and expect HTTP 200 with `"status": "ok"`.

---

## 7. Database persistence (do not use ephemeral storage)

If deploying to a platform with an ephemeral filesystem (Heroku free tier,
Render ephemeral disk, etc.), the SQLite database and uploads will be lost on
every deploy/restart. Options:

1. **Persistent volume:** Mount a durable disk at `/opt/expirysense/data` and
   set `DATABASE_URL=sqlite:////opt/expirysense/data/expirysense.db`
   and `UPLOAD_DIR=/opt/expirysense/data/uploads`.
2. **Migrate to PostgreSQL:** Update `DATABASE_URL` to a managed PostgreSQL
   instance. SQLAlchemy 2.0 models are already defined; `init_db()` creates
   tables via `Base.metadata.create_all`.

---

## 8. First deploy checklist

- [ ] `.env.production` created with strong `SECRET_KEY`, `ADMIN_EMAIL/PASSWORD`
- [ ] `FRONTEND_ORIGIN` and `EXTRA_CORS_ORIGINS` set to real frontend domain
- [ ] `COOKIE_SECURE=true`
- [ ] `DATABASE_URL` points to persistent storage
- [ ] `UPLOAD_DIR` points to persistent storage
- [ ] Backend process manager configured with restart policy
- [ ] Reverse proxy terminates HTTPS and forwards to uvicorn
- [ ] Frontend served with `window.__EXPIRYSENSE_API_BASE__` or `data-api-base`
  set to the real backend origin
- [ ] Health check `GET /api/health` returns 200
- [ ] `GET /api/health/ready` returns OCR ready (may take ~20s on first start
  while EasyOCR models warm up)
- [ ] Test login: `POST /api/auth/login` returns 200 with session cookie
- [ ] Test scan → save → product appears in `/api/products`
- [ ] Test reminder run: `POST /api/notifications/reminders/run` creates
  in-app notifications (email only if SMTP configured)

---

## 9. What is NOT covered

- Supabase Auth production configuration (email provider, SMTP for Supabase,
  email templates) — existing Supabase keys are kept as-is.
- SMS provider credentials — SMS is optional; the core app works with in-app
  reminders only. Set `SMS_PROVIDER`, `SMS_API_KEY`, `SMS_API_SECRET` only if
  you have a provider account.
- Automated CI/CD pipelines, container images, or Kubernetes manifests.
