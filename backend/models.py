"""ORM models: users, sessions, products, images, scans, evidence, notifications, settings, activity."""
from __future__ import annotations

import uuid
from datetime import date, datetime, timezone

from sqlalchemy import (
    Boolean, Date, DateTime, Float, ForeignKey, Index,
    Integer, JSON, String, Text, UniqueConstraint,
)
from sqlalchemy.orm import Mapped, mapped_column, relationship

from .database import Base


def utcnow() -> datetime:
    return datetime.now(timezone.utc)


def new_id() -> str:
    return uuid.uuid4().hex


CANONICAL_CATEGORIES = ["Medicine", "Food", "Cosmetics", "Other"]
LEGACY_CATEGORIES = ["Cosmetic", "Personal Care", "Baby Products", "Household"]
CATEGORIES = CANONICAL_CATEGORIES + LEGACY_CATEGORIES
DATE_ROLES = ["mfg", "expiry", "best_before", "packed_on", "shelf_life", "unknown"]
STATUSES = ["SAFE", "EXPIRING_SOON", "EXPIRED", "VERIFICATION_REQUIRED"]


class User(Base):
    __tablename__ = "users"

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    public_id: Mapped[str] = mapped_column(String(32), unique=True, default=new_id, index=True)
    email: Mapped[str] = mapped_column(String(255), unique=True, nullable=False, index=True)
    password_hash: Mapped[str] = mapped_column(String(512), nullable=False)
    full_name: Mapped[str] = mapped_column(String(120), default="")
    is_admin: Mapped[bool] = mapped_column(Boolean, default=False)
    is_active: Mapped[bool] = mapped_column(Boolean, default=True)
    email_verified: Mapped[bool] = mapped_column(Boolean, default=False)
    email_otp: Mapped[str | None] = mapped_column(String(64), nullable=True)        # hashed OTP (HMAC-SHA256 hex)
    email_otp_expires_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    # Legacy phone fields (nullable, preserved for database backward compatibility)
    phone: Mapped[str | None] = mapped_column(String(20), nullable=True, unique=True, index=True)
    phone_verified: Mapped[bool] = mapped_column(Boolean, default=False)
    phone_otp: Mapped[str | None] = mapped_column(String(64), nullable=True)
    phone_otp_expires_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)
    updated_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow, onupdate=utcnow)

    sessions: Mapped[list["UserSession"]] = relationship(back_populates="user", cascade="all, delete-orphan")
    products: Mapped[list["Product"]] = relationship(back_populates="user", cascade="all, delete-orphan")
    settings: Mapped["UserSettings | None"] = relationship(
        back_populates="user", cascade="all, delete-orphan", uselist=False
    )


class UserSession(Base):
    __tablename__ = "user_sessions"

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    token_hash: Mapped[str] = mapped_column(String(128), unique=True, nullable=False, index=True)
    csrf_token: Mapped[str] = mapped_column(String(128), nullable=False)
    user_id: Mapped[int] = mapped_column(ForeignKey("users.id", ondelete="CASCADE"), nullable=False, index=True)
    user_agent: Mapped[str] = mapped_column(String(255), default="")
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)
    expires_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)
    revoked_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)

    user: Mapped[User] = relationship(back_populates="sessions")


class Product(Base):
    __tablename__ = "products"
    __table_args__ = (
        Index("ix_products_user_expiry", "user_id", "expiry_date"),
        Index("ix_products_user_status", "user_id", "status"),
        UniqueConstraint("user_id", "name", "expiry_date", "batch_key", name="uq_product_dedupe"),
    )

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    user_id: Mapped[int] = mapped_column(ForeignKey("users.id", ondelete="CASCADE"), nullable=False, index=True)
    name: Mapped[str] = mapped_column(String(200), nullable=False)
    category: Mapped[str] = mapped_column(String(40), default="Other", index=True)
    brand: Mapped[str] = mapped_column(String(120), default="")
    batch_number: Mapped[str] = mapped_column(String(80), default="", server_default="")
    notes: Mapped[str] = mapped_column(Text, default="")
    mfg_date: Mapped[date | None] = mapped_column(Date, nullable=True)
    expiry_date: Mapped[date | None] = mapped_column(Date, nullable=True, index=True)
    expiry_precision: Mapped[str] = mapped_column(String(10), default="day")  # day|month|year
    date_role: Mapped[str] = mapped_column(String(20), default="unknown")
    status: Mapped[str] = mapped_column(String(30), default="VERIFICATION_REQUIRED", index=True)
    trust_score: Mapped[int] = mapped_column(Integer, default=0)
    date_source: Mapped[str] = mapped_column(String(20), default="user")  # ocr|derived|user
    derived_explanation: Mapped[str] = mapped_column(Text, default="")
    reminder_enabled: Mapped[bool] = mapped_column(Boolean, default=True)
    archived: Mapped[bool] = mapped_column(Boolean, default=False, index=True)
    archived_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    batch_key: Mapped[str] = mapped_column(String(64), default="")
    scan_count: Mapped[int] = mapped_column(Integer, default=1)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)
    updated_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow, onupdate=utcnow)

    user: Mapped[User] = relationship(back_populates="products")
    images: Mapped[list["ProductImage"]] = relationship(
        back_populates="product", cascade="all, delete-orphan", order_by="ProductImage.id"
    )
    scans: Mapped[list["Scan"]] = relationship(back_populates="product", cascade="all, delete-orphan")


class ProductImage(Base):
    __tablename__ = "product_images"

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    product_id: Mapped[int | None] = mapped_column(
        ForeignKey("products.id", ondelete="CASCADE"), nullable=True, index=True
    )
    scan_id: Mapped[int | None] = mapped_column(ForeignKey("scans.id", ondelete="CASCADE"), nullable=True, index=True)
    user_id: Mapped[int] = mapped_column(ForeignKey("users.id", ondelete="CASCADE"), nullable=False, index=True)
    stored_name: Mapped[str] = mapped_column(String(80), unique=True, nullable=False)
    # Optional EXIF-corrected display copy. The original bytes are always kept
    # under stored_name; this is only an additional, browser-friendly variant.
    processed_name: Mapped[str] = mapped_column(String(80), default="", server_default="")
    processed_mime: Mapped[str] = mapped_column(String(60), default="", server_default="")
    processed_size: Mapped[int] = mapped_column(Integer, default=0, server_default="0")
    original_name: Mapped[str] = mapped_column(String(255), default="")
    mime_type: Mapped[str] = mapped_column(String(60), default="")
    size_bytes: Mapped[int] = mapped_column(Integer, default=0)
    width: Mapped[int] = mapped_column(Integer, default=0)
    height: Mapped[int] = mapped_column(Integer, default=0)
    sha256: Mapped[str] = mapped_column(String(64), default="", index=True)
    role: Mapped[str] = mapped_column(String(30), default="photo")  # photo|front|back|label
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)

    product: Mapped["Product | None"] = relationship(back_populates="images")
    scan: Mapped["Scan | None"] = relationship(back_populates="images")


class Scan(Base):
    __tablename__ = "scans"
    __table_args__ = (Index("ix_scans_user_created", "user_id", "created_at"),)

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    user_id: Mapped[int] = mapped_column(ForeignKey("users.id", ondelete="CASCADE"), nullable=False, index=True)
    product_id: Mapped[int | None] = mapped_column(
        ForeignKey("products.id", ondelete="SET NULL"), nullable=True, index=True
    )
    product_name: Mapped[str] = mapped_column(String(200), default="")
    category: Mapped[str] = mapped_column(String(40), default="Other")
    category_needs_confirmation: Mapped[bool] = mapped_column(
        Boolean, default=False, server_default="0"
    )
    status: Mapped[str] = mapped_column(String(30), default="VERIFICATION_REQUIRED", index=True)
    trust_score: Mapped[int] = mapped_column(Integer, default=0)
    mfg_date: Mapped[date | None] = mapped_column(Date, nullable=True)
    expiry_date: Mapped[date | None] = mapped_column(Date, nullable=True)
    expiry_precision: Mapped[str] = mapped_column(String(10), default="day")
    date_role: Mapped[str] = mapped_column(String(20), default="unknown")
    derived_explanation: Mapped[str] = mapped_column(Text, default="")
    ambiguous: Mapped[bool] = mapped_column(Boolean, default=False)
    outcome: Mapped[str] = mapped_column(String(20), default="pending")  # saved|discarded|pending
    stages: Mapped[list | None] = mapped_column(JSON, nullable=True)      # verification replay
    candidates: Mapped[list | None] = mapped_column(JSON, nullable=True)  # date candidates snapshot
    reference_date: Mapped[date | None] = mapped_column(Date, nullable=True)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow, index=True)

    product: Mapped["Product | None"] = relationship(back_populates="scans")
    images: Mapped[list[ProductImage]] = relationship(back_populates="scan")


class OcrEvidence(Base):
    __tablename__ = "ocr_evidence"
    __table_args__ = (Index("ix_ocr_scan_image", "scan_id", "image_id"),)

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    scan_id: Mapped[int] = mapped_column(ForeignKey("scans.id", ondelete="CASCADE"), nullable=False, index=True)
    image_id: Mapped[int | None] = mapped_column(
        ForeignKey("product_images.id", ondelete="SET NULL"), nullable=True
    )
    image_index: Mapped[int] = mapped_column(Integer, default=0)
    variant: Mapped[str] = mapped_column(String(40), default="original")
    text: Mapped[str] = mapped_column(Text, nullable=False)
    confidence: Mapped[float] = mapped_column(Float, default=0.0)
    bbox: Mapped[list | None] = mapped_column(JSON, nullable=True)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)


class DateCandidate(Base):
    __tablename__ = "date_candidates"

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    scan_id: Mapped[int] = mapped_column(ForeignKey("scans.id", ondelete="CASCADE"), nullable=False, index=True)
    image_index: Mapped[int] = mapped_column(Integer, default=0)
    raw_text: Mapped[str] = mapped_column(Text, nullable=False)
    parsed_date: Mapped[date | None] = mapped_column(Date, nullable=True)
    precision: Mapped[str] = mapped_column(String(10), default="day")
    role: Mapped[str] = mapped_column(String(20), default="unknown", index=True)
    role_confidence: Mapped[float] = mapped_column(Float, default=0.0)
    ambiguous: Mapped[bool] = mapped_column(Boolean, default=False)
    ocr_confidence: Mapped[float] = mapped_column(Float, default=0.0)
    source: Mapped[str] = mapped_column(String(20), default="ocr")  # ocr|derived|user
    reason: Mapped[str] = mapped_column(Text, default="")
    bbox: Mapped[list | None] = mapped_column(JSON, nullable=True)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)


class Notification(Base):
    __tablename__ = "notifications"
    __table_args__ = (
        UniqueConstraint("user_id", "dedupe_key", name="uq_notification_dedupe"),
        Index("ix_notifications_user_read", "user_id", "is_read"),
    )

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    user_id: Mapped[int] = mapped_column(ForeignKey("users.id", ondelete="CASCADE"), nullable=False, index=True)
    product_id: Mapped[int | None] = mapped_column(
        ForeignKey("products.id", ondelete="CASCADE"), nullable=True, index=True
    )
    kind: Mapped[str] = mapped_column(String(40), default="reminder")
    title: Mapped[str] = mapped_column(String(200), nullable=False)
    body: Mapped[str] = mapped_column(Text, default="")
    level: Mapped[str] = mapped_column(String(20), default="info")
    dedupe_key: Mapped[str] = mapped_column(String(140), nullable=False)
    is_read: Mapped[bool] = mapped_column(Boolean, default=False)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow, index=True)


class ReminderDelivery(Base):
    __tablename__ = "reminder_deliveries"
    __table_args__ = (
        UniqueConstraint(
            "user_id", "product_id", "offset_days", "expiry_date", "channel",
            name="uq_reminder_delivery",
        ),
    )

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    user_id: Mapped[int] = mapped_column(ForeignKey("users.id", ondelete="CASCADE"), nullable=False, index=True)
    product_id: Mapped[int] = mapped_column(ForeignKey("products.id", ondelete="CASCADE"), nullable=False, index=True)
    notification_id: Mapped[int | None] = mapped_column(
        ForeignKey("notifications.id", ondelete="SET NULL"), nullable=True
    )
    offset_days: Mapped[int] = mapped_column(Integer, nullable=False)
    expiry_date: Mapped[date] = mapped_column(Date, nullable=False)
    channel: Mapped[str] = mapped_column(String(20), default="inapp")
    status: Mapped[str] = mapped_column(String(20), default="sent")
    detail: Mapped[str] = mapped_column(Text, default="")
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)


class ScanJob(Base):
    """Durable background analysis job.

    Images are saved before the job starts, so closing the browser never loses
    the upload. Status/progress are honest values written by the worker.
    """
    __tablename__ = "scan_jobs"

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    user_id: Mapped[int] = mapped_column(ForeignKey("users.id", ondelete="CASCADE"), nullable=False, index=True)
    status: Mapped[str] = mapped_column(String(20), default="queued", index=True)  # queued|running|done|failed|cancelled
    stage: Mapped[str] = mapped_column(String(60), default="Queued")
    progress: Mapped[int] = mapped_column(Integer, default=0)
    scan_id: Mapped[int | None] = mapped_column(ForeignKey("scans.id", ondelete="SET NULL"), nullable=True)
    image_ids: Mapped[str] = mapped_column(Text, default="[]")
    result: Mapped[str] = mapped_column(Text, default="")
    error: Mapped[str] = mapped_column(Text, default="")
    reference_date: Mapped[date | None] = mapped_column(Date, nullable=True)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow, index=True)
    updated_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow, onupdate=utcnow)


class UserSettings(Base):
    __tablename__ = "user_settings"

    user_id: Mapped[int] = mapped_column(ForeignKey("users.id", ondelete="CASCADE"), primary_key=True)
    expiry_soon_days: Mapped[int] = mapped_column(Integer, default=30)
    reminder_days: Mapped[str] = mapped_column(String(60), default="30,7,3,1")
    email_reminders_enabled: Mapped[bool] = mapped_column(Boolean, default=True)
    browser_notifications: Mapped[bool] = mapped_column(Boolean, default=True)
    inapp_notifications: Mapped[bool] = mapped_column(Boolean, default=True)
    # SMS reminders: only ever sent to a verified phone number
    sms_reminders_enabled: Mapped[bool] = mapped_column(Boolean, default=False)
    sms_expiry_alert: Mapped[bool] = mapped_column(Boolean, default=True)   # product EXPIRED event
    sms_warning_scans: Mapped[bool] = mapped_column(Boolean, default=False)  # scan VERIFICATION_REQUIRED
    default_category: Mapped[str] = mapped_column(String(40), default="Other")
    # IANA timezone used to decide "today" for expiry status and reminders.
    timezone: Mapped[str] = mapped_column(String(64), default="Asia/Kolkata")
    theme: Mapped[str] = mapped_column(String(20), default="light")
    simple_mode: Mapped[bool] = mapped_column(Boolean, default=False)
    high_contrast: Mapped[bool] = mapped_column(Boolean, default=False)
    large_text: Mapped[bool] = mapped_column(Boolean, default=False)
    reduce_motion: Mapped[bool] = mapped_column(Boolean, default=False)
    archive_policy_days: Mapped[int] = mapped_column(Integer, default=0)
    updated_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow, onupdate=utcnow)

    user: Mapped[User] = relationship(back_populates="settings")


class SmsDelivery(Base):
    """Immutable audit row: one row per SMS attempt, never updated.

    Unique constraint on (user_id, dedupe_key) prevents duplicate messages
    even if the scheduler restarts or multiple workers run concurrently.
    """
    __tablename__ = "sms_deliveries"
    __table_args__ = (
        UniqueConstraint("user_id", "dedupe_key", name="uq_sms_dedupe"),
    )

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    user_id: Mapped[int] = mapped_column(ForeignKey("users.id", ondelete="CASCADE"), nullable=False, index=True)
    product_id: Mapped[int | None] = mapped_column(
        ForeignKey("products.id", ondelete="SET NULL"), nullable=True, index=True
    )
    dedupe_key: Mapped[str] = mapped_column(String(200), nullable=False)  # e.g. sms:expiry:{uid}:{pid}:{date}
    phone_e164: Mapped[str] = mapped_column(String(20), nullable=False)   # destination (verified only)
    message_body: Mapped[str] = mapped_column(Text, default="")            # no PII beyond phone already stored
    status: Mapped[str] = mapped_column(String(20), default="pending")    # pending|sent|failed
    provider: Mapped[str] = mapped_column(String(30), default="")          # legacy provider log
    provider_message_id: Mapped[str] = mapped_column(String(120), default="")  # SID/message-id from API
    failure_reason: Mapped[str] = mapped_column(Text, default="")          # safe error text (no secrets)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow, index=True)


class ActivityLog(Base):
    __tablename__ = "activity_log"
    __table_args__ = (Index("ix_activity_user_created", "user_id", "created_at"),)

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    user_id: Mapped[int] = mapped_column(ForeignKey("users.id", ondelete="CASCADE"), nullable=False, index=True)
    action: Mapped[str] = mapped_column(String(60), nullable=False)
    entity_type: Mapped[str] = mapped_column(String(40), default="")
    entity_id: Mapped[str] = mapped_column(String(64), default="")
    detail: Mapped[str] = mapped_column(Text, default="")
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)




