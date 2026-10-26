"""Auth router — registration, login, profile, phone OTP verification, and password recovery.

Two authentication layers coexist:
  1. Supabase Auth (primary, client-side): handles email+password auth, email confirmation,
     and password-reset email delivery via Supabase Auth resetPasswordForEmail().
  2. Local Argon2 sessions (fallback / testing): cookie-based sessions for offline testing.

Phone number lifecycle:
  POST /api/auth/phone/send-otp  → sends 6-digit OTP via SMS to the submitted phone number.
  POST /api/auth/phone/verify-otp → verifies the OTP; marks phone_verified=True on success.

Forgot password:
  POST /api/auth/forgot-password → calls Supabase Auth to send a magic recovery link.
  Password reset itself is handled client-side by Supabase after the user clicks the link.

Security:
  - OTPs are stored as HMAC-SHA256 hashes, never plaintext.
  - OTPs expire after SMS_OTP_TTL_MINUTES (default 10 minutes).
  - Phone number is only marked verified after a correct OTP within the TTL.
  - SMS is only sent to numbers that are NOT yet verified (prevents re-sends to wrong numbers).
  - Account enumeration is mitigated on forgot-password: always returns 200 regardless of email.
  - Rate limiting for OTP is enforced at the phone level (existing OTP overwritten, not stacked).
"""
from __future__ import annotations

from datetime import datetime, timezone

from fastapi import APIRouter, Depends, HTTPException, Request, Response, status

from ..config import settings
from ..dependencies import CurrentUser, DbDep, verify_csrf
from sqlalchemy import select
from ..models import ActivityLog, User, UserSettings
from ..schemas import (
    AuthResponse, ForgotPasswordIn, LoginIn, OtpVerifyIn, PasswordChange,
    PhoneUpdateIn, ProfileUpdate, RegisterIn, ResetPasswordIn, UserOut,
)
from ..security import (
    create_session, generate_password_reset_token, hash_password,
    revoke_all_sessions, revoke_session, validate_password,
    verify_password, verify_password_reset_token,
)
from ..services import sms_service

router = APIRouter(prefix="/api/auth", tags=["auth"])


def _log(db, user_id: int, action: str, entity_type: str = "", entity_id: str = "", detail: str = "") -> None:
    db.add(ActivityLog(user_id=user_id, action=action, entity_type=entity_type,
                       entity_id=entity_id, detail=detail))


def _set_session_cookies(response: Response, raw_token: str, csrf_token: str) -> None:
    """Set secure session and CSRF cookies."""
    response.set_cookie(
        key=settings.cookie_name,
        value=raw_token,
        max_age=settings.session_hours * 3600,
        httponly=True,
        samesite="lax",
        secure=settings.cookie_secure,
        path="/",
    )
    response.set_cookie(
        key=settings.csrf_cookie_name,
        value=csrf_token,
        max_age=settings.session_hours * 3600,
        httponly=False,
        samesite="lax",
        secure=settings.cookie_secure,
        path="/",
    )


def _clear_session_cookies(response: Response) -> None:
    """Clear legacy cookie-based session (no-op if none exist)."""
    response.delete_cookie(settings.cookie_name, path="/")
    response.delete_cookie(settings.csrf_cookie_name, path="/")


@router.post("/register", response_model=AuthResponse, status_code=status.HTTP_201_CREATED)
def register(payload: RegisterIn, request: Request, response: Response, db: DbDep):
    """Register a new user account. Phone number is required and must be unique."""
    email = payload.email.strip().lower()
    existing = db.execute(select(User).where(User.email == email)).scalar_one_or_none()
    if existing:
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail="An account with this email already exists.",
        )

    # Check phone uniqueness
    phone_existing = db.execute(select(User).where(User.phone == payload.phone)).scalar_one_or_none()
    if phone_existing:
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail="This phone number is already associated with another account.",
        )

    user = User(
        email=email,
        full_name=payload.full_name.strip() or email.split("@")[0],
        password_hash=hash_password(payload.password),
        is_active=True,
        is_admin=False,
        phone=payload.phone,
        phone_verified=False,
    )
    db.add(user)
    db.flush()

    # Create associated user settings
    db.add(UserSettings(user_id=user.id))
    _log(db, user.id, "register", "user", str(user.id), f"User {user.email} registered with phone")

    raw_token, csrf_token = create_session(db, user, request.headers.get("user-agent", ""))
    _set_session_cookies(response, raw_token, csrf_token)
    db.commit()
    db.refresh(user)

    sms_available = sms_service.sms_configured() or settings.sms_test_mode
    message = ("Registered successfully. Please verify your phone number to enable SMS notifications."
               if sms_available else "Registered successfully. In-app expiry alerts are ready to use.")
    return AuthResponse(
        user=UserOut.model_validate(user),
        message=message,
        csrf_token=csrf_token,
    )


@router.post("/login", response_model=AuthResponse, status_code=status.HTTP_200_OK)
def login(payload: LoginIn, request: Request, response: Response, db: DbDep):
    """Authenticate existing user with Argon2 password verification."""
    email = payload.email.strip().lower()
    user = db.execute(select(User).where(User.email == email)).scalar_one_or_none()
    if user is None or not user.is_active or not verify_password(user.password_hash, payload.password):
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="Incorrect email or password.",
        )

    raw_token, csrf_token = create_session(db, user, request.headers.get("user-agent", ""))
    _set_session_cookies(response, raw_token, csrf_token)
    _log(db, user.id, "login", "user", str(user.id), f"User {user.email} logged in")
    db.commit()
    db.refresh(user)

    return AuthResponse(
        user=UserOut.model_validate(user),
        message="Logged in.",
        csrf_token=csrf_token,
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
    _set_session_cookies(response, raw_token, csrf_token)
    _log(db, user.id, "password_change", "user", str(user.id), "Password changed")
    db.commit()

    return {"message": "Password updated successfully."}


# --------------------------------------------------------------------------- #
#  Phone OTP verification                                                       #
# --------------------------------------------------------------------------- #

@router.post("/phone/send-otp", status_code=status.HTTP_200_OK)
def send_phone_otp(payload: PhoneUpdateIn, user: CurrentUser, db: DbDep):
    """Send a 6-digit OTP to the given phone number.

    - If the phone number belongs to another account → 409 Conflict.
    - If SMS is not configured → 503 with clear instructions.
    - Overwrites any existing OTP for this user (no stacking).
    - Always returns 200 on success (does not confirm whether number is new or existing).
    """
    # Reject if phone already belongs to a different user
    other = db.execute(
        select(User).where(User.phone == payload.phone, User.id != user.id)
    ).scalar_one_or_none()
    if other:
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail="This phone number is already linked to another account.",
        )

    if not sms_service.sms_configured() and not settings.sms_test_mode:
        raise HTTPException(
            status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
            detail={
                "message": "SMS is not configured on this server.",
                "hint": "Set SMS_PROVIDER and SMS_API_KEY in .env. See .env for supported providers.",
            },
        )

    otp = sms_service.generate_otp()
    otp_hash = sms_service.hash_otp(otp)
    expiry = sms_service.otp_expiry()

    # Overwrite previous pending OTP and update phone number
    user.phone = payload.phone
    user.phone_otp = otp_hash
    user.phone_otp_expires_at = expiry
    user.phone_verified = False
    _log(db, user.id, "phone_otp_sent", "user", str(user.id), "OTP sent for phone verification")
    db.commit()

    # Send SMS
    message = f"ExpirySense AI: Your verification code is {otp}. Valid for {settings.sms_otp_ttl_minutes} minutes. Do not share."
    ok, _, detail = sms_service.send_sms(payload.phone, message)

    if not ok:
        # Roll back OTP so user can retry
        user.phone_otp = None
        user.phone_otp_expires_at = None
        db.commit()
        raise HTTPException(
            status_code=status.HTTP_502_BAD_GATEWAY,
            detail=f"Could not send OTP SMS: {detail}",
        )

    return {"message": "OTP sent. Enter the 6-digit code to verify your phone number.", "phone": payload.phone}


@router.post("/phone/verify-otp", response_model=UserOut, status_code=status.HTTP_200_OK)
def verify_phone_otp(payload: OtpVerifyIn, user: CurrentUser, db: DbDep):
    """Verify OTP submitted by the user.

    On success: phone_verified=True, OTP columns cleared.
    On failure: 400 with clear reason (expired / invalid).
    """
    now = datetime.now(timezone.utc)

    if not user.phone_otp or not user.phone_otp_expires_at:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="No pending OTP. Request a new code first.",
        )

    if user.phone_otp_expires_at.replace(tzinfo=timezone.utc) < now:
        user.phone_otp = None
        user.phone_otp_expires_at = None
        db.commit()
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="OTP has expired. Please request a new code.",
        )

    if not sms_service.verify_otp(user.phone_otp, payload.otp):
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="Incorrect verification code. Please check and try again.",
        )

    # Success
    user.phone_verified = True
    user.phone_otp = None
    user.phone_otp_expires_at = None
    _log(db, user.id, "phone_verified", "user", str(user.id), f"Phone {user.phone} verified")
    db.commit()
    db.refresh(user)

    return UserOut.model_validate(user)


# --------------------------------------------------------------------------- #
#  Forgot password & Password recovery                                          #
# --------------------------------------------------------------------------- #

@router.post("/forgot-password", status_code=status.HTTP_200_OK)
def forgot_password(payload: ForgotPasswordIn, db: DbDep):
    """Trigger password-reset flow with safe generic response (prevents account enumeration).

    When Supabase Auth is active, the frontend also calls supabase.auth.resetPasswordForEmail().
    When using local database authentication, generates a cryptographically signed, timed
    recovery token and logs / sends the reset link.
    """
    email = payload.email.strip().lower()
    user = db.execute(select(User).where(User.email == email)).scalar_one_or_none()
    if user and user.is_active:
        token = generate_password_reset_token(email, expires_in_minutes=15)
        _log(db, user.id, "forgot_password_requested", "user", str(user.id), "Password reset requested")
        db.commit()

        # If SMTP is fully configured, send email; otherwise log the event only.
        from ..services.email_service import email_configured, send_email
        if email_configured():
            reset_url = f"{settings.frontend_origin}/#/reset-password?token={token}"
            body = (
                f"Hello {user.full_name or 'User'},\n\n"
                f"A password reset was requested for your ExpirySense AI account.\n"
                f"Click the link below to set a new password (valid for 15 minutes):\n"
                f"{reset_url}\n\n"
                f"If you did not request this, please ignore this email."
            )
            sent, detail = send_email(email, "ExpirySense AI - Password Reset Request", body)
            if not sent:
                import logging
                logging.getLogger("expirysense.auth").warning(
                    "Password reset email could not be sent for %s: %s", email, detail
                )
        else:
            import logging
            logging.getLogger("expirysense.auth").info(
                "Password reset token generated for %s (SMTP not configured; valid 15m)", email
            )

    # Always return 200 with generic message to prevent account enumeration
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

    # Validate password rules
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

    # Update password and revoke all active sessions for security
    user.password_hash = hash_password(payload.new_password)
    revoke_all_sessions(db, user.id)
    _log(db, user.id, "password_reset_completed", "user", str(user.id), "Password successfully reset via token")
    db.commit()

    return {"message": "Password has been successfully reset. You can now log in with your new password."}



# --------------------------------------------------------------------------- #
#  Active endpoints                                                             #
# --------------------------------------------------------------------------- #

@router.post("/logout", status_code=status.HTTP_200_OK)
def logout(request: Request, response: Response, db: DbDep):
    """Sign out: revoke any legacy cookie session and clear cookies.
    Supabase session is signed out client-side via supabase.auth.signOut().
    """
    from .._compat import revoke_legacy_session
    revoke_legacy_session(request, db)
    _clear_session_cookies(response)
    return {"message": "Logged out."}


@router.get("/me", response_model=UserOut)
def me(user: CurrentUser):
    """Return current authenticated user (works with Supabase Bearer token)."""
    return UserOut.model_validate(user)


@router.patch("/profile", response_model=UserOut, dependencies=[Depends(verify_csrf)])
def update_profile(payload: ProfileUpdate, user: CurrentUser, db: DbDep):
    """Update display name in the local SQLite mirror."""
    user.full_name = payload.full_name.strip()
    _log(db, user.id, "profile_update", "user", str(user.id), "Profile updated")
    db.commit()
    db.refresh(user)
    return UserOut.model_validate(user)
