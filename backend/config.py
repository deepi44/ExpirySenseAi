R"""Application configuration loaded from environment variables / .env file."""
from __future__ import annotations

import os
from functools import lru_cache
from pathlib import Path

from pydantic import Field, field_validator
from pydantic_settings import BaseSettings, SettingsConfigDict

BASE_DIR = Path(__file__).resolve().parent.parent  # project root


class Settings(BaseSettings):
    model_config = SettingsConfigDict(
        env_file=os.getenv("ENV_FILE", str(BASE_DIR / ".env")),
        env_file_encoding="utf-8",
        extra="ignore",
    )

    app_name: str = "ExpirySense AI"
    app_version: str = "1.0.0"
    frontend_origin: str = "http://127.0.0.1:5500"
    extra_cors_origins: str = ""
    docs_enabled: bool = True

    environment: str = "development"
    enforce_https: bool = False

    secret_key: str = "dev-only-secret-change-me"
    session_hours: int = 72
    cookie_secure: bool = False
    cookie_name: str = "expirysense_session"
    csrf_cookie_name: str = "expirysense_csrf"
    csrf_token_ttl_hours: int = 12
    cookie_samesite: str = "lax"

    @property
    def is_production(self) -> bool:
        return self.environment.strip().lower() in ("production", "prod")

    admin_email: str = ""
    admin_password: str = ""

    database_url: str = "sqlite:///./expirysense.db"
    upload_dir: str = "./uploads"
    max_upload_mb: int = 8
    max_upload_files: int = 3
    max_image_pixels: int = 40_000_000

    ocr_languages: str = "en"
    ocr_device: str = "auto"
    ocr_model_dir: str = ""
    tesseract_fallback: bool = False

    scheduler_enabled: bool = True
    scheduler_interval_minutes: int = 15
    reminder_offset_days: str = "30,7,3,1"
    default_expiry_soon_days: int = 30
    archive_policy_days: int = 30

    smtp_enabled: bool = False
    smtp_host: str = ""
    smtp_port: int = 587
    smtp_username: str = ""
    smtp_password: str = ""
    smtp_use_tls: bool = True
    # Sender address. Falls back to SMTP_USERNAME, then NOTIFICATION_EMAIL.
    smtp_from_email: str = ""
    notification_email: str = ""
    smtp_test_mode: bool = False

    email_otp_ttl_minutes: int = 5   # Email OTP expiry window (minutes)

    # Supabase Configuration
    supabase_url: str = "https://vvwqwmlglpflugahhmqq.supabase.co"
    supabase_anon_key: str = "sb_publishable_1lEbD6BFRP8lSeBUOLZUBA_r1-h11-N"
    supabase_jwt_secret: str = ""

    # ---- derived helpers ----
    @property
    def upload_path(self) -> Path:
        p = Path(self.upload_dir)
        if not p.is_absolute():
            p = BASE_DIR / p
        return p

    @property
    def cors_origins(self) -> list[str]:
        from urllib.parse import urlsplit

        def _normalize_origin(raw: str) -> str:
            cleaned = raw.strip().rstrip("/")
            if not cleaned:
                return ""
            parsed = urlsplit(cleaned)
            if parsed.scheme and parsed.netloc:
                return f"{parsed.scheme}://{parsed.netloc}"
            return cleaned

        defaults = [
            "https://deepi44.github.io",
            "http://127.0.0.1:5500", "http://localhost:5500",
            "http://127.0.0.1:8000", "http://localhost:8000",
            "http://127.0.0.1:3000", "http://localhost:3000",
        ]
        origins = [_normalize_origin(self.frontend_origin)]
        origins += [_normalize_origin(o) for o in self.extra_cors_origins.split(",") if o.strip()]
        origins += defaults
        return list(dict.fromkeys([o for o in origins if o]))

    @property
    def reminder_offsets(self) -> list[int]:
        out: list[int] = []
        for part in self.reminder_offset_days.split(","):
            part = part.strip()
            if part.isdigit():
                out.append(int(part))
        return sorted(set(out), reverse=True)

    @field_validator("secret_key")
    @classmethod
    def _warn_default(cls, v: str) -> str:
        return v


@lru_cache
def get_settings() -> Settings:
    return Settings()


settings = get_settings()
