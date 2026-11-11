"""SMTP email via environment configuration.

Credentials are read only from environment-backed settings. This module never
returns, logs or exposes SMTP passwords. It also never claims an email was
delivered when SMTP is unconfigured or the server rejected the message.
"""
from __future__ import annotations

import hashlib
import hmac
import logging
import secrets
import smtplib
import socket
import ssl
import string
from datetime import datetime, timedelta, timezone
from email.message import EmailMessage
from email.utils import formataddr, formatdate, make_msgid
from typing import TYPE_CHECKING

from ..config import settings

if TYPE_CHECKING:
    from ..models import Product, User

logger = logging.getLogger(__name__)


def from_address() -> str:
    """Sender address without ever exposing the SMTP password."""
    return (
        settings.smtp_from_email
        or settings.smtp_username
        or settings.notification_email
        or ""
    ).strip()


def is_local_smtp(host: str) -> bool:
    """Return True if host is local loopback test server that does not require auth."""
    return host.strip().lower() in ("localhost", "127.0.0.1", "0.0.0.0", "::1", "testserver")


def email_configured() -> bool:
    """True only when valid SMTP settings for real email delivery exist.
    For remote providers (e.g. Gmail), username and password are required.
    Simulated console delivery is not accepted as configured delivery.
    """
    if not (settings.smtp_enabled and settings.smtp_host and from_address()):
        return False
    if not is_local_smtp(settings.smtp_host):
        if not (settings.smtp_username and settings.smtp_password):
            return False
    return True


def email_status() -> dict:
    """Honest configuration status. Never includes secret values."""
    missing: list[str] = []
    if not settings.smtp_enabled:
        missing.append("SMTP_ENABLED=true")
    if not settings.smtp_host:
        missing.append("SMTP_HOST")
    if not from_address():
        missing.append("SMTP_FROM_EMAIL (or SMTP_USERNAME / NOTIFICATION_EMAIL)")
    host_lower = (settings.smtp_host or "").lower()
    if not is_local_smtp(settings.smtp_host or ""):
        if not settings.smtp_username:
            missing.append("SMTP_USERNAME (your sender email or provider login)")
        if not settings.smtp_password:
            if "gmail" in host_lower:
                missing.append("SMTP_PASSWORD (required for smtp.gmail.com - use a 16-character Google App Password)")
            elif "brevo" in host_lower:
                missing.append("SMTP_PASSWORD (required for Brevo - use your xsmtpsib-... SMTP key)")
            elif "resend" in host_lower:
                missing.append("SMTP_PASSWORD (required for Resend - use your re_... API key)")
            else:
                missing.append("SMTP_PASSWORD (required for remote SMTP provider)")

    configured = email_configured()
    if "brevo" in host_lower:
        hint = "Brevo SMTP: Use smtp-relay.brevo.com (port 587), your Brevo login, and your xsmtpsib-... SMTP key. Deactivate IP blocking in Brevo security settings."
    elif "resend" in host_lower:
        hint = "Resend SMTP: Use smtp.resend.com (port 465 or 587), username 'resend', and your re_... API key."
    elif "gmail" in host_lower:
        hint = "Gmail SMTP: Use smtp.gmail.com (port 587) with a 16-character App Password from https://myaccount.google.com/apppasswords."
    else:
        hint = (
            "Real email delivery requires SMTP_ENABLED=true, SMTP_HOST, SMTP_PORT, "
            "SMTP_USERNAME, SMTP_PASSWORD and SMTP_FROM_EMAIL set in .env."
        )

    return {
        "configured": configured,
        "status": "configured" if configured else "not_configured",
        "enabled": settings.smtp_enabled,
        "host": settings.smtp_host,
        "port": settings.smtp_port,
        "use_tls": settings.smtp_use_tls,
        "from_email_set": bool(from_address()),
        "username_set": bool(settings.smtp_username),
        "password_set": bool(settings.smtp_password),
        "test_mode": False,
        "missing": missing,
        "hint": hint,
    }


def _send(to: str, subject: str, body: str) -> tuple[bool, str]:
    """Attempt one SMTP send. Returns (sent, safe_message). Never logs secrets."""
    if not email_configured():
        st = email_status()
        return False, "SMTP email provider is not fully configured. Missing: " + ", ".join(st["missing"])
    to_clean = (to or "").strip().lower().replace("\r", "").replace("\n", "")
    if not to_clean or "@" not in to_clean:
        return False, "A valid recipient email address is required."

    # Prevent header injection
    clean_subject = (subject or "").replace("\r", " ").replace("\n", " ").strip()
    from_addr = from_address().replace("\r", "").replace("\n", "").strip()
    sender_header = formataddr((getattr(settings, "app_name", "ExpirySense AI") or "ExpirySense AI", from_addr))

    msg = EmailMessage()
    msg["From"] = sender_header
    msg["To"] = to_clean
    msg["Subject"] = clean_subject
    msg["Date"] = formatdate(localtime=True)
    host_domain = (settings.smtp_host or "expirysense.ai").split(":")[0].strip()
    msg["Message-ID"] = make_msgid(domain=host_domain if "." in host_domain else "expirysense.ai")
    msg.set_content(body)

    use_ssl = settings.smtp_port == 465
    try:
        if use_ssl:
            ssl_ctx = ssl.create_default_context()
            with smtplib.SMTP_SSL(settings.smtp_host, settings.smtp_port, timeout=15, context=ssl_ctx) as server:
                if settings.smtp_username and settings.smtp_password:
                    server.login(settings.smtp_username, settings.smtp_password)
                server.send_message(msg)
        else:
            with smtplib.SMTP(settings.smtp_host, settings.smtp_port, timeout=15) as server:
                if settings.smtp_use_tls and server.has_extn("starttls"):
                    ssl_ctx = ssl.create_default_context()
                    server.starttls(context=ssl_ctx)
                if settings.smtp_username and settings.smtp_password:
                    server.login(settings.smtp_username, settings.smtp_password)
                server.send_message(msg)
        logger.info("Email sent to %s (subject=%s)", to_clean, clean_subject)
        return True, "Email sent successfully via SMTP server."
    except smtplib.SMTPAuthenticationError as exc:
        code = getattr(exc, "smtp_code", "unknown")
        logger.warning("SMTP authentication failed (code=%s) for host %s",
                       code, settings.smtp_host)
        host_lower = (settings.smtp_host or "").lower()
        if code == 525 or "unauthorized ip" in str(exc).lower():
            return False, (
                "Brevo blocked this connection because your IP address is not authorized (Error 525). "
                "In Brevo: Go to Settings > Security > Authorized IPs to add your IP (or click Deactivate for SMTP keys)."
            )
        if "gmail" in host_lower:
            return False, "SMTP authentication failed: check SMTP_USERNAME / SMTP_PASSWORD in .env. For Gmail, use a 16-character App Password."
        if "brevo" in host_lower:
            return False, "SMTP authentication failed for Brevo: check SMTP_USERNAME (check Login in Brevo SMTP settings) and SMTP_PASSWORD (SMTP key)."
        return False, f"SMTP authentication failed for {settings.smtp_host}: check SMTP_USERNAME and SMTP_PASSWORD in .env."
    except smtplib.SMTPRecipientsRefused as exc:
        logger.warning("SMTP recipient refused: %s", exc)
        return False, f"Recipient email address ({to_clean}) was refused by SMTP server: {exc}"
    except smtplib.SMTPSenderRefused as exc:
        logger.warning("SMTP sender refused: %s", exc)
        return False, f"Sender email address ({from_addr}) was refused by SMTP server: {exc}"
    except smtplib.SMTPDataError as exc:
        logger.warning("SMTP data rejected: %s", exc)
        return False, f"SMTP server rejected email data: {exc}"
    except smtplib.SMTPException as exc:
        logger.warning("SMTP error for host %s: %s", settings.smtp_host, type(exc).__name__)
        return False, f"SMTP server error: {type(exc).__name__}: {exc}"
    except (socket.timeout, TimeoutError):
        logger.warning("SMTP timeout connecting to %s:%s", settings.smtp_host, settings.smtp_port)
        return False, f"Connection to {settings.smtp_host}:{settings.smtp_port} timed out."
    except OSError as exc:
        logger.warning("SMTP network error for host %s: %s", settings.smtp_host, type(exc).__name__)
        return False, f"Network error connecting to {settings.smtp_host}:{settings.smtp_port}: {exc}"
    except Exception as exc:
        logger.warning("SMTP send failed for host %s: %s", settings.smtp_host, type(exc).__name__)
        return False, f"{type(exc).__name__}: {exc}"


def send_email(to: str, subject: str, body: str) -> tuple[bool, str]:
    """Public generic send used by password-reset and other services."""
    return _send(to, subject, body)


def get_action_guidance(category: str, days_left: int) -> str:
    """Action guidance tailored to product category and remaining shelf life."""
    cat = (category or "Other").strip().capitalize()
    if days_left < 0:
        if cat == "Medicine":
            return (
                "EXPIRED MEDICATION — DO NOT CONSUME OR ADMINISTER.\n"
                "• Chemical degradation or loss of potency can make expired medication ineffective or toxic.\n"
                "• Return to a local pharmacy take-back program or follow medical disposal guidelines.\n"
                "• Never flush medications down household drains unless specifically instructed."
            )
        elif cat == "Food":
            return (
                "EXPIRED FOOD PRODUCT — DO NOT CONSUME.\n"
                "• Bacterial growth and foodborne pathogens multiply rapidly past expiry dates.\n"
                "• Safely dispose of this item in organic/household waste immediately."
            )
        elif cat in ("Cosmetic", "Cosmetics"):
            return (
                "EXPIRED COSMETIC PRODUCT — DO NOT USE ON SKIN, HAIR, OR EYES.\n"
                "• Preservatives break down, increasing risks of microbial contamination and skin irritation.\n"
                "• Discard product safely."
            )
        else:
            return (
                "PRODUCT HAS EXPIRED.\n"
                "• This item is past its designated expiry date. Review label warnings and safely dispose or replace."
            )
    elif days_left == 0:
        if cat == "Medicine":
            return (
                "ACTION REQUIRED: Medication expires TODAY.\n"
                "• Do not use after today as chemical stability and therapeutic dosage cannot be guaranteed.\n"
                "• Contact your doctor or pharmacist today for a renewal if ongoing treatment is required."
            )
        elif cat == "Food":
            return (
                "ACTION REQUIRED: Food item expires TODAY.\n"
                "• Consume today after inspecting color, smell, and packaging integrity.\n"
                "• Cook thoroughly or freeze immediately if suitable."
            )
        elif cat in ("Cosmetic", "Cosmetics"):
            return (
                "ACTION REQUIRED: Cosmetic item expires TODAY.\n"
                "• Check for changes in consistency, color, or scent before any final use."
            )
        else:
            return (
                "ACTION REQUIRED: Product expires TODAY.\n"
                "• Today is the final recommended date of use."
            )
    elif days_left == 1:
        if cat == "Medicine":
            return (
                "URGENT: Medication expires TOMORROW.\n"
                "• Arrange for a refill or replacement today to prevent interruption of active prescription supply."
            )
        elif cat == "Food":
            return (
                "URGENT: Food item expires TOMORROW.\n"
                "• Plan meals to prioritize consuming this product today or tomorrow."
            )
        elif cat in ("Cosmetic", "Cosmetics"):
            return (
                "URGENT: Cosmetic item expires TOMORROW.\n"
                "• Prepare replacement product."
            )
        else:
            return "URGENT: Product expires tomorrow. Please plan for immediate use or replacement."
    elif days_left <= 7:
        if cat == "Medicine":
            return (
                f"EXPIRING SOON: {days_left} days remaining.\n"
                "• Check current supply against prescribed duration.\n"
                "• Store in a cool, dry place away from heat and direct sunlight."
            )
        elif cat == "Food":
            return (
                f"EXPIRING SOON: {days_left} days remaining.\n"
                "• Keep refrigerated if required and consume before the expiration date."
            )
        elif cat in ("Cosmetic", "Cosmetics"):
            return (
                f"EXPIRING SOON: {days_left} days remaining.\n"
                "• Keep tightly closed to prevent premature drying and contamination."
            )
        else:
            return f"EXPIRING SOON: {days_left} days remaining. Plan utilization accordingly."
    else:  # e.g. 30 days
        if cat == "Medicine":
            return (
                f"UPCOMING EXPIRY: {days_left} days remaining.\n"
                "• Routine reminder to track medicine inventory and verify storage requirements."
            )
        elif cat == "Food":
            return (
                f"UPCOMING EXPIRY: {days_left} days remaining.\n"
                "• Integrate into your upcoming meal plan to avoid unnecessary food waste."
            )
        else:
            return f"UPCOMING EXPIRY: {days_left} days remaining. Item is safe to monitor."


def send_reminder_email(
    user: "User | None", product: "Product", days_left: int, offset: int
) -> tuple[bool, str]:
    """Send an automated real-time expiry reminder directly to the registered user's email address."""
    if not email_configured():
        return False, "SMTP email provider is not configured."
    if user is None:
        return False, "User not found."
    to = (getattr(user, "email", "") or "").strip().lower()
    if not to or "@" not in to:
        return False, f"User #{getattr(user, 'id', '?')} has no usable registered email address."

    product_name = product.name or "Unnamed Product"
    category = product.category or "Other"
    brand_info = f" (Brand: {product.brand})" if getattr(product, "brand", "") else ""
    batch_info = f" | Batch: {product.batch_number}" if getattr(product, "batch_number", "") else ""

    if days_left < 0:
        subject = f"[EXPIRED ALERT] {product_name} has expired ({-days_left}d ago)"
        status_label = f"EXPIRED ({-days_left} days ago)"
    elif days_left == 0:
        subject = f"[URGENT] {product_name} expires TODAY"
        status_label = "EXPIRES TODAY (0 days remaining)"
    elif days_left == 1:
        subject = f"[URGENT] {product_name} expires TOMORROW (1 day left)"
        status_label = "EXPIRES TOMORROW (1 day remaining)"
    elif days_left <= 7:
        subject = f"[EXPIRING SOON] {product_name} expires in {days_left} days"
        status_label = f"EXPIRING SOON ({days_left} days remaining)"
    else:
        subject = f"[Expiry Reminder] {product_name} expires in {days_left} days"
        status_label = f"SAFE - MONITORING ({days_left} days remaining)"

    action_guidance = get_action_guidance(category, days_left)
    exp_date_str = str(product.expiry_date)
    user_name = (getattr(user, "full_name", "") or "").strip() or to.split("@")[0]

    body = (
        f"Hello {user_name},\n\n"
        f"This is an automated real-time expiry notification from ExpirySense AI.\n\n"
        f"----------------------------------------------------------------------\n"
        f"PRODUCT SUMMARY\n"
        f"----------------------------------------------------------------------\n"
        f"Product Name:   {product_name}{brand_info}\n"
        f"Category:       {category}\n"
        f"Expiry Date:    {exp_date_str}\n"
        f"Status:         {status_label}{batch_info}\n\n"
        f"----------------------------------------------------------------------\n"
        f"ACTION GUIDANCE\n"
        f"----------------------------------------------------------------------\n"
        f"{action_guidance}\n\n"
        f"----------------------------------------------------------------------\n"
        f"This alert was automatically sent to your registered account ({to}) based on\n"
        f"your notification preferences.\n\n"
        f"Manage alerts & inventory: {settings.frontend_origin}/index.html#/products\n\n"
        f"— ExpirySense AI Automated Expiry Monitoring System"
    )

    return _send(to, subject, body)


# ---------------------------------------------------------------------------
# Email OTP generation, hashing, and delivery
# ---------------------------------------------------------------------------

def generate_otp(length: int = 6) -> str:
    """Generate a cryptographically secure numeric OTP using secrets."""
    return "".join(secrets.choice(string.digits) for _ in range(length))


def hash_otp(otp: str) -> str:
    """HMAC-SHA256 of the OTP using SECRET_KEY. Store this, never the plaintext OTP."""
    salt = settings.secret_key.encode("utf-8")
    return hmac.new(salt, otp.strip().encode("utf-8"), hashlib.sha256).hexdigest()


def verify_otp(stored_hash: str | None, submitted_otp: str) -> bool:
    """Constant-time comparison of stored hash vs submitted OTP."""
    if not stored_hash or not submitted_otp:
        return False
    expected = hash_otp(submitted_otp.strip())
    return hmac.compare_digest(stored_hash, expected)


def otp_expiry(ttl_minutes: int | None = None) -> datetime:
    """Return UTC datetime ttl_minutes from now."""
    ttl = ttl_minutes or getattr(settings, "email_otp_ttl_minutes", 5) or 5
    return datetime.now(timezone.utc) + timedelta(minutes=max(1, ttl))


def send_otp_email(to: str, otp_code: str) -> tuple[bool, str]:
    """Send an OTP code for email verification."""
    subject = "ExpirySense AI — Email Verification Code"
    ttl = getattr(settings, "email_otp_ttl_minutes", 5) or 5
    body = (
        f"Your ExpirySense AI email verification code is: {otp_code}\n\n"
        f"This code will expire in {ttl} minutes.\n"
        "Do not share this code with anyone.\n\n"
        "If you did not request this verification code, please ignore this email.\n\n"
        "— ExpirySense AI Automated Security System"
    )
    return _send(to, subject, body)
