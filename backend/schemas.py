"""Pydantic request/response schemas."""
from __future__ import annotations

from datetime import date, datetime, timezone
from typing import Any, Literal, Optional

from pydantic import (
    BaseModel, ConfigDict, EmailStr, Field, computed_field, field_validator, model_validator,
)

Category = Literal[
    "Medicine", "Food", "Cosmetics", "Other",
    # Legacy values accepted so existing saved records keep validating. They are
    # normalised to one of the four canonical categories on write.
    "Cosmetic", "Personal Care", "Baby Products", "Household",
]


def _canonical_category(value: str | None) -> str | None:
    if value is None:
        return None
    from .services.category_classifier import normalize_category
    return normalize_category(value)
Status = Literal["SAFE", "EXPIRING_SOON", "EXPIRED", "VERIFICATION_REQUIRED"]


def _check_date_pair(mfg: date | None, expiry: date | None) -> None:
    """Reject impossible or clearly out-of-range dates without guessing."""
    for label, value in (("Manufacturing", mfg), ("Expiry", expiry)):
        if value is not None and not (1900 <= value.year <= 2100):
            raise ValueError(f"{label} date must be between 1900 and 2100.")
    if mfg and expiry and mfg > expiry:
        raise ValueError("Manufacturing date cannot be after the expiry date.")


class ORMModel(BaseModel):
    model_config = ConfigDict(from_attributes=True)


# ------------------------- auth -------------------------
class RegisterIn(BaseModel):
    email: EmailStr
    password: str = Field(min_length=8, max_length=128)
    full_name: str = Field(default="", max_length=120)
    phone: Optional[str] = Field(default=None, description="Optional legacy phone number")

    @field_validator("email")
    @classmethod
    def _lower(cls, v: str) -> str:
        return v.strip().lower()


class LoginIn(BaseModel):
    email: EmailStr
    password: str = Field(min_length=1, max_length=128)

    @field_validator("email")
    @classmethod
    def _lower(cls, v: str) -> str:
        return v.strip().lower()


class UserOut(ORMModel):
    id: int
    email: EmailStr
    full_name: str
    is_admin: bool
    email_verified: bool = False
    phone: Optional[str] = None
    phone_verified: bool = False
    created_at: datetime


class AuthResponse(BaseModel):
    user: UserOut
    message: str = "Logged in"
    csrf_token: str = Field(default="")
    requires_verification: bool = False


class ProfileUpdate(BaseModel):
    full_name: str = Field(max_length=120)


class PhoneUpdateIn(BaseModel):
    """Legacy phone update schema."""
    phone: str = Field(default="", max_length=20)


class OtpVerifyIn(BaseModel):
    otp: str = Field(min_length=4, max_length=8)
    email: EmailStr | None = None

    @field_validator("email")
    @classmethod
    def _lower(cls, v: str | None) -> str | None:
        if v:
            return v.strip().lower()
        return None


class OtpResendIn(BaseModel):
    email: EmailStr

    @field_validator("email")
    @classmethod
    def _lower(cls, v: str) -> str:
        return v.strip().lower()


class ForgotPasswordIn(BaseModel):
    email: EmailStr

    @field_validator("email")
    @classmethod
    def _lower(cls, v: str) -> str:
        return v.strip().lower()


class ResetPasswordIn(BaseModel):
    """Used for password reset with token or after redirect."""
    token: str = Field(default="", max_length=512)
    new_password: str = Field(min_length=8, max_length=128)
    confirm_password: str = Field(min_length=8, max_length=128)

    @field_validator("confirm_password")
    @classmethod
    def _match(cls, v: str, info) -> str:
        if "new_password" in info.data and v != info.data["new_password"]:
            raise ValueError("Passwords do not match.")
        return v



class PasswordChange(BaseModel):
    current_password: str = Field(min_length=1, max_length=128)
    new_password: str = Field(min_length=8, max_length=128)


# ------------------------- products -------------------------
class ProductCreate(BaseModel):
    name: str = Field(min_length=1, max_length=200)
    category: Category = "Other"
    brand: str = Field(default="", max_length=120)
    batch_number: str = Field(default="", max_length=80)
    notes: str = Field(default="", max_length=5000)
    mfg_date: date | None = None
    expiry_date: date | None = None
    expiry_precision: Literal["day", "month", "year"] = "day"
    date_role: str = Field(default="user", max_length=20)
    trust_score: int | None = Field(default=None, ge=0, le=100)
    date_source: Literal["ocr", "derived", "user"] = "user"
    derived_explanation: str = Field(default="", max_length=2000)
    reminder_enabled: bool = True
    scan_id: int | None = None
    image_ids: list[int] = Field(default_factory=list)

    @field_validator("name")
    @classmethod
    def _strip(cls, v: str) -> str:
        v = v.strip()
        if not v:
            raise ValueError("Product name cannot be empty")
        return v

    @field_validator("mfg_date", "expiry_date", mode="before")
    @classmethod
    def _coerce_date(cls, v: Any) -> Any:
        if v == "" or v is False:
            return None
        return v

    @field_validator("category", mode="after")
    @classmethod
    def _category(cls, v: str) -> str:
        return _canonical_category(v) or "Other"

    @model_validator(mode="after")
    def _validate_dates(self) -> "ProductCreate":
        _check_date_pair(self.mfg_date, self.expiry_date)
        return self


class ProductUpdate(BaseModel):
    name: str | None = Field(default=None, min_length=1, max_length=200)
    category: Category | None = None
    brand: str | None = Field(default=None, max_length=120)
    batch_number: str | None = Field(default=None, max_length=80)
    notes: str | None = Field(default=None, max_length=5000)
    mfg_date: date | None = None
    expiry_date: date | None = None
    expiry_precision: Literal["day", "month", "year"] | None = None
    date_source: Literal["ocr", "derived", "user"] | None = None
    date_role: str | None = Field(default=None, max_length=20)
    reminder_enabled: bool | None = None
    clear_dates: bool = False
    clear_mfg_date: bool = False
    clear_expiry_date: bool = False

    @field_validator("mfg_date", "expiry_date", mode="before")
    @classmethod
    def _coerce_date_up(cls, v: Any) -> Any:
        if v == "" or v is False:
            return None
        return v

    @field_validator("category", mode="after")
    @classmethod
    def _category(cls, v: str | None) -> str | None:
        return _canonical_category(v)

    @model_validator(mode="after")
    def _validate_dates(self) -> "ProductUpdate":
        if not self.clear_dates:
            _check_date_pair(self.mfg_date, self.expiry_date)
        return self


class ImageOut(ORMModel):
    id: int
    user_id: int = 0
    original_name: str
    width: int
    height: int
    role: str
    created_at: datetime

    @computed_field
    @property
    def url(self) -> str:
        """Signed, owner-scoped URL usable by plain <img> tags (no Bearer header)."""
        from .services.media_token import make_image_token
        return f"/api/scans/images/{self.id}?token={make_image_token(self.user_id, self.id)}"


class ProductOut(ORMModel):
    id: int
    name: str
    category: str
    brand: str
    batch_number: str = ""
    notes: str
    mfg_date: date | None
    expiry_date: date | None
    expiry_precision: str
    date_role: str
    status: str
    trust_score: int
    date_source: str
    derived_explanation: str
    reminder_enabled: bool
    archived: bool
    scan_count: int
    created_at: datetime
    updated_at: datetime
    images: list[ImageOut] = Field(default_factory=list)

    @computed_field
    @property
    def days_remaining(self) -> int | None:
        """Days from today (UTC) to the expiry date; None when no date is set."""
        if self.expiry_date is None:
            return None
        return (self.expiry_date - datetime.now(timezone.utc).date()).days


class ProductListOut(BaseModel):
    items: list[ProductOut]
    total: int


class DashboardOut(BaseModel):
    total: int
    safe: int
    expiring_soon: int
    expired: int
    verification_required: int
    archived: int
    unread_notifications: int
    avg_trust_score: float | None = None
    upcoming_reminders: list[dict[str, Any]]
    active_products: list[ProductOut] = Field(default_factory=list)
    overdue_products: list[ProductOut] = Field(default_factory=list)
    recent_products: list[ProductOut]
    recent_scans: list[dict[str, Any]] = Field(default_factory=list)
    recent_activity: list[dict[str, Any]]
    category_breakdown: list[dict[str, Any]]
    expiry_trends: list[dict[str, Any]]
    reference_date: date


# ------------------------- scans -------------------------
class QualityOut(BaseModel):
    blur_score: float
    brightness: float
    contrast: float
    glare_ratio: float
    width: int
    height: int
    issues: list[str] = Field(default_factory=list)
    guidance: list[str] = Field(default_factory=list)


class OcrTextOut(BaseModel):
    text: str
    confidence: float
    variant: str
    image_index: int
    bbox: list[list[float]] | None = None


class DateCandidateOut(BaseModel):
    image_index: int
    raw_text: str
    parsed_date: date | None
    precision: str
    role: str
    role_confidence: float
    ambiguous: bool
    ocr_confidence: float
    source: str
    reason: str
    bbox: list[list[float]] | None = None
    used: bool = False


class StageOut(BaseModel):
    key: str
    title: str
    status: Literal["ok", "warning", "error"] = "ok"
    summary: str = ""
    data: Any = None


class AnalyzeOut(BaseModel):
    scan_id: int
    product_name: str = ""
    category: str = "Other"
    category_confidence: float = 0.0
    category_source: str = "default"
    category_needs_confirmation: bool = False
    category_scores: dict[str, float] = Field(default_factory=dict)
    category_evidence: list[str] = Field(default_factory=list)
    product_name_confidence: float = 0.0
    batch_number: str = ""
    brand: str = ""
    brand_confidence: float = 0.0
    mrp: str = ""
    extraction_score: int = 0
    field_extraction_breakdown: list[dict[str, Any]] = Field(default_factory=list)
    status: Status
    trust_score: int
    mfg_date: date | None
    expiry_date: date | None
    days_remaining: int | None = None
    expiry_precision: str
    date_role: str
    derived_explanation: str
    ambiguous: bool
    explanation: str
    quality: list[QualityOut]
    ocr_texts: list[OcrTextOut]
    candidates: list[DateCandidateOut]
    stages: list[StageOut]
    score_breakdown: list[dict[str, Any]]
    image_ids: list[int]
    image_urls: list[str] = Field(default_factory=list)
    reference_date: date
    ocr_engine: str
    analysis_ok: bool = True
    error: str = ""
    product_id: int | None = None
    saved: bool = False


class ScanJobOut(BaseModel):
    id: int
    status: str
    stage: str
    progress: int
    scan_id: int | None = None
    result: dict[str, Any] | None = None
    error: str = ""
    created_at: datetime


class ConfirmScanIn(BaseModel):
    name: str = Field(min_length=1, max_length=200)
    category: Category = "Other"
    brand: str = Field(default="", max_length=120)
    notes: str = Field(default="", max_length=5000)
    batch_number: str = Field(default="", max_length=80)
    mfg_date: date | None = None
    expiry_date: date | None = None
    expiry_precision: Literal["day", "month", "year"] = "day"
    reminder_enabled: bool = True
    # True only when the user explicitly confirms an OCR date that was flagged ambiguous.
    date_confirmed: bool = False
    # True when the user explicitly confirms a category the classifier flagged as ambiguous.
    category_confirmed: bool = False

    @field_validator("mfg_date", "expiry_date", mode="before")
    @classmethod
    def _coerce_date_scan(cls, v: Any) -> Any:
        if v == "" or v is False:
            return None
        return v

    @field_validator("category", mode="after")
    @classmethod
    def _category(cls, v: str) -> str:
        return _canonical_category(v) or "Other"

    @model_validator(mode="after")
    def _validate_dates(self) -> "ConfirmScanIn":
        _check_date_pair(self.mfg_date, self.expiry_date)
        return self


class ScanOut(ORMModel):
    id: int
    product_id: int | None
    product_name: str
    category: str
    status: str
    trust_score: int
    mfg_date: date | None
    expiry_date: date | None
    expiry_precision: str
    date_role: str
    derived_explanation: str
    ambiguous: bool
    outcome: str
    created_at: datetime


class ScanDetailOut(ScanOut):
    stages: list[dict[str, Any]] | None = None
    candidates: list[dict[str, Any]] | None = None
    images: list[ImageOut] = Field(default_factory=list)


# ------------------------- notifications -------------------------
class NotificationOut(ORMModel):
    id: int
    product_id: int | None
    kind: str
    title: str
    body: str
    level: str
    is_read: bool
    created_at: datetime


class NotificationListOut(BaseModel):
    items: list[NotificationOut]
    unread: int
    total: int


# ------------------------- reports -------------------------
class ReportRequest(BaseModel):
    date_from: date | None = None
    date_to: date | None = None
    category: Category | None = None

    @field_validator("category", mode="after")
    @classmethod
    def _category(cls, v: str | None) -> str | None:
        return _canonical_category(v)


class ReportOut(BaseModel):
    generated_at: datetime
    date_from: date | None
    date_to: date | None
    status_summary: list[dict[str, Any]]
    category_distribution: list[dict[str, Any]]
    expiry_trends: list[dict[str, Any]]
    safe_products: list[dict[str, Any]] = Field(default_factory=list)
    expired_products: list[dict[str, Any]]
    expiring_soon_products: list[dict[str, Any]]
    verification_required_products: list[dict[str, Any]]
    scan_outcomes: list[dict[str, Any]]
    scan_stats: list[dict[str, Any]] = Field(default_factory=list)
    totals: dict[str, Any]


# ------------------------- settings -------------------------
class SettingsOut(BaseModel):
    expiry_soon_days: int
    reminder_days: list[int]
    email_reminders_enabled: bool
    browser_notifications: bool
    inapp_notifications: bool
    sms_reminders_enabled: bool = False
    sms_expiry_alert: bool = False
    sms_warning_scans: bool = False
    default_category: str
    timezone: str = "Asia/Kolkata"
    theme: str
    simple_mode: bool
    high_contrast: bool
    large_text: bool
    reduce_motion: bool
    archive_policy_days: int
    updated_at: datetime


class SettingsUpdate(BaseModel):
    expiry_soon_days: int | None = Field(default=None, ge=1, le=365)
    reminder_days: list[int] | None = None
    email_reminders_enabled: bool | None = None
    browser_notifications: bool | None = None
    inapp_notifications: bool | None = None
    sms_reminders_enabled: bool | None = None
    sms_expiry_alert: bool | None = None
    sms_warning_scans: bool | None = None
    default_category: Category | None = None
    timezone: str | None = Field(default=None, max_length=64)
    theme: Literal["light", "dark", "auto"] | None = None
    simple_mode: bool | None = None
    high_contrast: bool | None = None
    large_text: bool | None = None
    reduce_motion: bool | None = None
    archive_policy_days: Literal[0, 7, 15, 30] | None = None

    @field_validator("default_category", mode="after")
    @classmethod
    def _category(cls, v: str | None) -> str | None:
        return _canonical_category(v)

    @field_validator("reminder_days")
    @classmethod
    def _valid_days(cls, v: list[int] | None) -> list[int] | None:
        if v is None:
            return v
        allowed = {1, 3, 7, 15, 30}
        for d in v:
            if d not in allowed:
                raise ValueError(f"Unsupported reminder offset {d}; allowed: {sorted(allowed, reverse=True)}")
        return sorted(set(v), reverse=True)

    @field_validator("timezone")
    @classmethod
    def _valid_timezone(cls, v: str | None) -> str | None:
        if v is None:
            return v
        from .services.time_utils import is_valid_timezone

        value = v.strip()
        if not value:
            return "UTC"
        if not is_valid_timezone(value):
            raise ValueError("Unknown timezone. Use an IANA name such as 'Asia/Kolkata'.")
        return value


# Real user notifications only (test email removed)


class SystemStatusOut(BaseModel):
    app_name: str
    version: str
    api_base: str
    health: str
    database: dict[str, Any]
    scheduler: dict[str, Any]
    ocr: dict[str, Any]
    email: dict[str, Any]
    sms: Optional[dict[str, Any]] = None
    product_count: int
    server_time: datetime


