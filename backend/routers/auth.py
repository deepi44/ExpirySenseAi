"""Auth router — registration, login, profile, email OTP verification, and password recovery.

Two authentication layers coexist:
  1. Supabase Auth (client-side): handles email+password auth and password reset.
  2. Local sessions: cookie-based sessions for offline/local operation.

Mandatory Email Verification lifecycle:
  - Registration triggers 6-digit cryptographic OTP delivery via configured SMTP.
  - Unverified accounts cannot sign in (login returns 403 Forbidden).
  - Protected endpoints require verified accounts.
  - POST /api/auth/email/verify-otp verifies the code and logs the user in upon success.
  - POST /api/auth/email/resend-otp allows unverified users to request a fresh OTP.
  - Per-user rate limiting: 60s cooldown and 10 sends/hour cap.
  - Cryptographically secure OTPs (HMAC-SHA256 stored, never plaintext).
"""
from __future__ import annotations

import logging
from datetime import datetime, timedelta, timezone

from fastapi import APIRouter, Depends, HTTPException, Request, Response, status
from sqlalchemy import select

from ..config import settings
from ..dependencies import CurrentUser, DbDep, get_optional_user, verify_csrf
from ..models import ActivityLog, User, UserSettings
from ..schemas import (
    AuthResponse, ForgotPasswordIn, LoginIn, OtpResendIn, OtpVerifyIn,
    PasswordChange, PhoneUpdateIn, ProfileUpdate, RegisterIn, ResetPasswordIn,
    UserOut,
)
from ..security import (
    create_session, generate_password_reset_token, hash_password,
    is_cookie_secure, revoke_all_sessions, revoke_session, validate_password,
    verify_password, verify_password_reset_token,
)
from ..services import email_service

logger = logging.getLogger(__name__)

router = APIRouter(prefix="/api/auth", tags=["auth"])

_failed_otp_attempts: dict[int, int] = {}


def _log(db, user_id: int, action: str, entity_type: str = "", entity_id: str = "", detail: str = "") -> None:
    db.add(ActivityLog(user_id=user_id, action=action, entity_type=entity_type,
                       entity_id=entity_id, detail=detail))


def _to_utc(dt: datetime | None) -> datetime | None:
    if dt is None:
        return None
    if dt.tzinfo is None:
        return dt.replace(tzinfo=timezone.utc)
    return dt.astimezone(timezone.utc)


def _set_session_cookies(response: Response, raw_token: str, csrf_token: str, request: Request | None = None) -> None:
    """Set Secure, HttpOnly, and SameSite cookie attributes properly."""
    secure = is_cookie_secure(request)
    samesite = settings.cookie_samesite.lower()
    response.set_cookie(
        key=settings.cookie_name,
        value=raw_token,
        max_age=settings.session_hours * 3600,
        httponly=True,
        samesite=samesite,
        secure=secure,
        path="/",
    )
    response.set_cookie(
        key=settings.csrf_cookie_name,
        value=csrf_token,
        max_age=settings.session_hours * 3600,
        httponly=False,
        samesite=samesite,
        secure=secure,
        path="/",
    )


def _clear_session_cookies(response: Response, request: Request | None = None) -> None:
    """Clear session and CSRF cookies securely."""
    secure = is_cookie_secure(request)
    samesite = settings.cookie_samesite.lower()
    response.delete_cookie(settings.cookie_name, path="/", httponly=True, samesite=samesite, secure=secure)
    response.delete_cookie(settings.csrf_cookie_name, path="/", httponly=False, samesite=samesite, secure=secure)


# --------------------------------------------------------------------------- #
#  OTP Rate Limiting & Dispatch Helpers                                        #
# --------------------------------------------------------------------------- #

def _check_otp_rate_limit(db, user: User, now: datetime) -> None:
    """Enforce per-user 60-second cooldown and 10 sends/hour rate limit."""
    # 1. 60-second cooldown per user
    last_send = db.execute(
        select(ActivityLog).where(
            ActivityLog.user_id == user.id,
            ActivityLog.action == "email_otp_sent",
        ).order_by(ActivityLog.created_at.desc())
    ).scalars().first()
    if last_send and last_send.created_at:
        last_dt = _to_utc(last_send.created_at)
        elapsed = (now - last_dt).total_seconds()
        if 0 <= elapsed < 60:
            remaining = int(60 - elapsed)
            raise HTTPException(
                status_code=status.HTTP_429_TOO_MANY_REQUESTS,
                detail=f"Please wait {remaining}s before requesting a new verification code.",
            )

    # 2. Hourly rate limit (max 10 OTP requests per hour per user)
    one_hour_ago = now - timedelta(hours=1)
    recent_sends = db.execute(
        select(ActivityLog).where(
            ActivityLog.user_id == user.id,
            ActivityLog.action == "email_otp_sent",
            ActivityLog.created_at >= one_hour_ago,
        ).order_by(ActivityLog.created_at.asc())
    ).scalars().all()
    if len(recent_sends) >= 10:
        oldest = recent_sends[0]
        oldest_dt = _to_utc(oldest.created_at)
        seconds_until_available = max(1, int(3600 - (now - oldest_dt).total_seconds()))
        wait_mins = max(1, (seconds_until_available + 59) // 60)
        raise HTTPException(
            status_code=status.HTTP_429_TOO_MANY_REQUESTS,
            detail=f"Rate limit exceeded (maximum 10 verification codes per hour). Please wait {wait_mins} minute(s) before requesting again.",
        )


def _dispatch_user_email_otp(db, user: User) -> dict:
    """Generate, hash, send via SMTP, and persist verification OTP for a user."""
    now = datetime.now(timezone.utc)

    # 1. Check SMTP Provider configuration
    if not email_service.email_configured():
        st = email_service.email_status()
        missing_str = ", ".join(st.get("missing", [])) or "SMTP settings"
        raise HTTPException(
            status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
            detail=f"Email delivery is not configured on this server. Missing: {missing_str}. Configure SMTP settings in .env to enable email verification.",
        )

    # 2. Check per-user rate limit & cooldown
    _check_otp_rate_limit(db, user, now)

    # 3. Generate cryptographically secure 6-digit OTP
    otp = email_service.generate_otp(6)
    otp_hash = email_service.hash_otp(otp)
    expiry = email_service.otp_expiry()

    # 4. Dispatch via real SMTP
    ok, detail = email_service.send_otp_email(user.email, otp)
    if not ok:
        raise HTTPException(
            status_code=status.HTTP_502_BAD_GATEWAY,
            detail=f"Email delivery failed: {detail}",
        )

    # 5. Persist hashed OTP only upon successful dispatch
    user.email_otp = otp_hash
    user.email_otp_expires_at = expiry
    _failed_otp_attempts[user.id] = 0
    _log(db, user.id, "email_otp_sent", "user", str(user.id), f"OTP dispatched to {user.email}")
    db.commit()

    return {
        "message": f"Verification code sent to {user.email}. Please check your email inbox.",
        "email": user.email,
        "cooldown_seconds": 60,
    }


# --------------------------------------------------------------------------- #
#  Registration & Login                                                         #
# --------------------------------------------------------------------------- #

@router.post("/register", response_model=AuthResponse, status_code=status.HTTP_201_CREATED)
def register(payload: RegisterIn, request: Request, response: Response, db: DbDep):
    """Register a new user account. Triggers mandatory email verification."""
    email = payload.email.strip().lower()
    existing = db.execute(select(User).where(User.email == email)).scalar_one_or_none()
    if existing:
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail="An account with this email already exists.",
        )

    user = User(
        email=email,
        full_name=payload.full_name.strip() or email.split("@")[0],
        password_hash=hash_password(payload.password),
        is_active=True,
        is_admin=False,
        email_verified=False,
        phone=payload.phone,
        phone_verified=False,
    )
    db.add(user)
    db.flush()

    # Create associated user settings
    db.add(UserSettings(user_id=user.id))
    _log(db, user.id, "register", "user", str(user.id), f"User {user.email} registered")

    # Generate and dispatch initial OTP verification code
    otp_code = email_service.generate_otp(6)
    user.email_otp = email_service.hash_otp(otp_code)
    user.email_otp_expires_at = email_service.otp_expiry()

    sent, detail = email_service.send_otp_email(user.email, otp_code)
    if not sent:
        db.rollback()
        raise HTTPException(
            status_code=status.HTTP_502_BAD_GATEWAY,
            detail=f"Verification email could not be sent to {user.email}: {detail}. Please verify SMTP configuration in .env.",
        )

    _log(db, user.id, "email_otp_sent", "user", str(user.id), f"Initial OTP dispatched to {user.email}")
    db.commit()
    db.refresh(user)

    # Note: Unverified users are NOT logged in. No session cookies are set.
    message = "Account registered successfully! A 6-digit verification code has been sent to your email. Please verify your email to sign in."
    return AuthResponse(
        user=UserOut.model_validate(user),
        message=message,
        csrf_token="",
        requires_verification=True,
    )


@router.get("/login", include_in_schema=False)
def login_get_not_allowed():
    raise HTTPException(status_code=status.HTTP_405_METHOD_NOT_ALLOWED, detail="Method Not Allowed")


@router.post("/login", response_model=AuthResponse, status_code=status.HTTP_200_OK)
def login(payload: LoginIn, request: Request, response: Response, db: DbDep):
    """Authenticate existing user with Argon2 password verification.
    Mandatory email verification is enforced: unverified accounts cannot sign in.
    """
    email = payload.email.strip().lower()
    user = db.execute(select(User).where(User.email == email)).scalar_one_or_none()

    if user is None or not user.is_active or not verify_password(user.password_hash, payload.password):
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="Incorrect email or password.",
        )

    # Mandatory Email Verification check: unverified users must verify first
    if not user.email_verified:
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail=f"Your email address ({user.email}) is not verified. Please verify your email with the 6-digit code sent during registration to sign in.",
        )

    raw_token, csrf_token = create_session(db, user, request.headers.get("user-agent", ""))
    _set_session_cookies(response, raw_token, csrf_token, request)
    _log(db, user.id, "login", "user", str(user.id), f"User {user.email} logged in")
    db.commit()
    db.refresh(user)

    return AuthResponse(
        user=UserOut.model_validate(user),
        message="Logged in successfully.",
        csrf_token=csrf_token,
        requires_verification=False,
    )


@router.patch("/password", status_code=status.HTTP_200_OK)
def change_password(payload: PasswordChange, user: CurrentUser, request: Request, response: Response, db: DbDep):
    """Update password with verification of current password."""
    if not verify_password(user.password_hash, payload.current_password):
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="Current password does not match.",
        )

    user.password_hash = hash_password(payload.new_password)
    raw_token, csrf_token = create_session(db, user, request.headers.get("user-agent", ""))
    _set_session_cookies(response, raw_token, csrf_token, request)
    _log(db, user.id, "password_change", "user", str(user.id), "Password changed")
    db.commit()

    return {"message": "Password updated successfully."}


# --------------------------------------------------------------------------- #
#  Email OTP Endpoints                                                         #
# --------------------------------------------------------------------------- #

@router.post("/email/send-otp", status_code=status.HTTP_200_OK)
def send_email_otp(user: CurrentUser, db: DbDep):
    """Send a 6-digit verification code to the authenticated user's email."""
    return _dispatch_user_email_otp(db, user)


@router.post("/email/resend-otp", status_code=status.HTTP_200_OK)
def resend_email_otp(payload: OtpResendIn, db: DbDep):
    """Public endpoint to resend a verification code to an unverified email address."""
    email = payload.email.strip().lower()
    user = db.execute(select(User).where(User.email == email)).scalar_one_or_none()
    if not user:
        return {
            "message": "If an account with that email exists and is unverified, a verification code has been sent.",
            "cooldown_seconds": 60,
        }
    if user.email_verified:
        return {
            "message": "This account is already verified. You can sign in directly.",
            "email_verified": True,
            "cooldown_seconds": 0,
        }
    return _dispatch_user_email_otp(db, user)


@router.post("/email/verify-otp", response_model=AuthResponse, status_code=status.HTTP_200_OK)
def verify_email_otp(
    payload: OtpVerifyIn,
    request: Request,
    response: Response,
    db: DbDep,
    user: User | None = Depends(get_optional_user),
):
    """Verify email OTP submitted by user.
    Supports both unauthenticated (by email+otp) and authenticated verification.
    On success: marks email_verified=True, sets session cookies, and returns AuthResponse.
    """
    now = datetime.now(timezone.utc)

    target_user: User | None = None
    if payload.email:
        target_user = db.execute(select(User).where(User.email == payload.email.strip().lower())).scalar_one_or_none()
        if not target_user:
            raise HTTPException(
                status_code=status.HTTP_404_NOT_FOUND,
                detail="User account not found with the provided email address.",
            )
    elif user is not None:
        target_user = user
    else:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="Email address is required to verify the verification code.",
        )

    if not target_user.email_otp or not target_user.email_otp_expires_at:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="No pending verification code found. Please request a new verification code.",
        )

    expires_at = _to_utc(target_user.email_otp_expires_at)
    if expires_at < now:
        target_user.email_otp = None
        target_user.email_otp_expires_at = None
        _failed_otp_attempts.pop(target_user.id, None)
        db.commit()
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="The verification code has expired. Please request a new code.",
        )

    if not email_service.verify_otp(target_user.email_otp, payload.otp):
        attempts = _failed_otp_attempts.get(target_user.id, 0) + 1
        _failed_otp_attempts[target_user.id] = attempts
        if attempts >= 5:
            target_user.email_otp = None
            target_user.email_otp_expires_at = None
            _failed_otp_attempts.pop(target_user.id, None)
            db.commit()
            raise HTTPException(
                status_code=status.HTTP_400_BAD_REQUEST,
                detail="Too many incorrect attempts (5/5). Your verification code has been invalidated. Please request a new code.",
            )
        remaining_attempts = 5 - attempts
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail=f"Incorrect verification code. {remaining_attempts} attempt(s) remaining.",
        )

    # Valid OTP
    target_user.email_verified = True
    target_user.email_otp = None
    target_user.email_otp_expires_at = None
    _failed_otp_attempts.pop(target_user.id, None)
    _log(db, target_user.id, "email_verified", "user", str(target_user.id), f"Email {target_user.email} verified successfully")

    # Create session cookies so user is immediately logged in after verifying
    raw_token, csrf_token = create_session(db, target_user, request.headers.get("user-agent", ""))
    _set_session_cookies(response, raw_token, csrf_token, request)
    db.commit()
    db.refresh(target_user)

    return AuthResponse(
        user=UserOut.model_validate(target_user),
        message="Email verified successfully! You are now logged in.",
        csrf_token=csrf_token,
        requires_verification=False,
    )


@router.post("/phone/send-otp", status_code=status.HTTP_410_GONE)
def deprecated_send_phone_otp():
    raise HTTPException(status_code=status.HTTP_410_GONE, detail="SMS/phone verification has been discontinued. Please verify your email instead.")


@router.post("/phone/verify-otp", status_code=status.HTTP_410_GONE)
def deprecated_verify_phone_otp():
    raise HTTPException(status_code=status.HTTP_410_GONE, detail="SMS/phone verification has been discontinued. Please verify your email instead.")


# --------------------------------------------------------------------------- #
#  Forgot password & Password recovery                                        #
# --------------------------------------------------------------------------- #

@router.post("/forgot-password", status_code=status.HTTP_200_OK)
def forgot_password(payload: ForgotPasswordIn, db: DbDep):
    """Trigger password-reset flow with safe generic response (prevents account enumeration)."""
    email = payload.email.strip().lower()
    user = db.execute(select(User).where(User.email == email)).scalar_one_or_none()

    if user and user.is_active:
        token = generate_password_reset_token(email, expires_in_minutes=15)
        _log(db, user.id, "forgot_password_requested", "user", str(user.id), "Password reset requested")
        db.commit()

        if email_service.email_configured():
            reset_url = f"{settings.frontend_origin}/#/reset-password?token={token}"
            body = (
                f"Hello {user.full_name or 'User'},\n\n"
                f"A password reset was requested for your ExpirySense AI account.\n"
                f"Click the link below to set a new password (valid for 15 minutes):\n"
                f"{reset_url}\n\n"
                f"If you did not request this, please ignore this email."
            )
            sent, detail = email_service.send_email(email, "ExpirySense AI - Password Reset Request", body)
            if not sent:
                logger.warning("Password reset email could not be sent for %s: %s", email, detail)
        else:
            logger.info("Password reset token generated for %s (SMTP not configured; valid 15m)", email)

    return {
        "message": (
            "If an account with that email exists, a password reset link has been sent. "
            "Check your inbox and spam folder."
        )
    }


@router.post("/reset-password", status_code=status.HTTP_200_OK)
def reset_password(payload: ResetPasswordIn, db: DbDep):
    """Verify recovery token and reset password with validation and session revocation."""
    if not payload.token:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="Reset token is required.",
        )

    email = verify_password_reset_token(payload.token)
    if not email:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="The password reset link is invalid or has expired. Please request a new one.",
        )

    problems = validate_password(payload.new_password)
    if problems:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail=problems[0],
        )

    user = db.execute(select(User).where(User.email == email)).scalar_one_or_none()
    if not user or not user.is_active:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="User account not found or inactive.",
        )

    user.password_hash = hash_password(payload.new_password)
    revoke_all_sessions(db, user.id)
    _log(db, user.id, "password_reset_completed", "user", str(user.id), "Password successfully reset via token")
    db.commit()

    return {"message": "Password has been successfully reset. You can now log in with your new password."}


# --------------------------------------------------------------------------- #
#  Active session endpoints                                                   #
# --------------------------------------------------------------------------- #

@router.post("/logout", status_code=status.HTTP_200_OK)
def logout(request: Request, response: Response, db: DbDep):
    """Sign out: revoke any legacy cookie session and clear cookies."""
    from .._compat import revoke_legacy_session
    revoke_legacy_session(request, db)
    _clear_session_cookies(response, request)
    return {"message": "Logged out."}


@router.get("/me", response_model=UserOut)
def me(user: CurrentUser):
    """Return current authenticated user."""
    return UserOut.model_validate(user)


@router.patch("/profile", response_model=UserOut, dependencies=[Depends(verify_csrf)])
def update_profile(payload: ProfileUpdate, user: CurrentUser, db: DbDep):
    """Update display name in the local SQLite mirror."""
    user.full_name = payload.full_name.strip()
    _log(db, user.id, "profile_update", "user", str(user.id), "Profile updated")
    db.commit()
    db.refresh(user)
    return UserOut.model_validate(user)
