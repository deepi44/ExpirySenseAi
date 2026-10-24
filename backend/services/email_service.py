"""SMTP email via environment configuration.

Credentials are read only from environment-backed settings.  This module never
returns, logs or exposes SMTP passwords.  It also never claims an email was
delivered when SMTP is unconfigured or the server rejected the message.
"""
from __future__ import annotations

import logging
import smtplib
import socket
from datetime import datetime, timezone
from email.message import EmailMessage
from typing import TYPE_CHECKING

from ..config import settings

if TYPE_CHECKING:
    from ..models import Product, User

logger = logging.getLogger(__name__)

# In-memory record of the most recent explicit test.  This is deliberately not
# treated as proof of future delivery; it only powers honest UI status text.
last_test: dict = {"at": None, "recipient": "", "sent": None, "message": ""}


def from_address() -> str:
    """Sender address without ever exposing the SMTP password."""
    return (
        settings.smtp_from_email
        or settings.smtp_username
        or settings.notification_email
        or ""
    ).strip()


def email_configured() -> bool:
    """True when the minimum SMTP settings for a send attempt exist."""
    return bool(settings.smtp_enabled and settings.smtp_host and from_address())


def email_status() -> dict:
    """Honest configuration status. Never includes secret values."""
    missing: list[str] = []
    if not settings.smtp_enabled:
        missing.append("SMTP_ENABLED=false")
    if not settings.smtp_host:
        missing.append("SMTP_HOST")
    if not from_address():
        missing.append("SMTP_FROM_EMAIL (or SMTP_USERNAME / NOTIFICATION_EMAIL)")
    if not settings.smtp_username:
        missing.append("SMTP_USERNAME (optional for unauthenticated relays)")
    if not settings.smtp_password:
        missing.append("SMTP_PASSWORD (optional for unauthenticated relays)")

    configured = email_configured()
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
        "last_test": dict(last_test),
        "missing": missing,
        "hint": (
            "Email reminders are unavailable until SMTP_ENABLED=true, SMTP_HOST, "
            "SMTP_PORT, SMTP_USERNAME, SMTP_PASSWORD and SMTP_FROM_EMAIL are set "
            "in the environment/.env file. Use an app password where required."
        ),
    }


def _send(to: str, subject: str, body: str) -> tuple[bool, str]:
    """Attempt one SMTP send. Returns (sent, safe_message). Never logs secrets."""
    if not email_configured():
        st = email_status()
        return False, "Email not configured. Missing: " + ", ".join(st["missing"])
    if not to or "@" not in to:
        return False, "A valid recipient email address is required."

    msg = EmailMessage()
    msg["From"] = from_address()
    msg["To"] = to
    msg["Subject"] = subject
    msg.set_content(body)

    use_ssl = settings.smtp_port == 465
    try:
        if use_ssl:
            with smtplib.SMTP_SSL(settings.smtp_host, settings.smtp_port, timeout=15) as server:
                if settings.smtp_username:
                    server.login(settings.smtp_username, settings.smtp_password)
                server.send_message(msg)
        else:
            with smtplib.SMTP(settings.smtp_host, settings.smtp_port, timeout=15) as server:
                if settings.smtp_use_tls:
                    server.starttls()
                if settings.smtp_username:
                    server.login(settings.smtp_username, settings.smtp_password)
                server.send_message(msg)
        logger.info("Email sent to %s (subject=%s)", to, subject)
        return True, "Email sent successfully."
    except smtplib.SMTPAuthenticationError as exc:
        logger.warning("SMTP authentication failed (code=%s) for host %s",
                       getattr(exc, "smtp_code", "unknown"), settings.smtp_host)
        return False, ("SMTP authentication failed: check SMTP_USERNAME / SMTP_PASSWORD. "
                       "For Gmail use an App Password.")
    except smtplib.SMTPException as exc:
        logger.warning("SMTP error for host %s: %s", settings.smtp_host, type(exc).__name__)
        return False, f"SMTP error: {type(exc).__name__}: {exc}"
    except (socket.timeout, TimeoutError):
        logger.warning("SMTP timeout connecting to %s:%s", settings.smtp_host, settings.smtp_port)
        return False, f"Connection to {settings.smtp_host}:{settings.smtp_port} timed out."
    except OSError as exc:
        logger.warning("SMTP network error for host %s: %s", settings.smtp_host, type(exc).__name__)
        return False, f"Network error: {type(exc).__name__}: {exc}"
    except Exception as exc:
        logger.warning("SMTP send failed for host %s: %s", settings.smtp_host, type(exc).__name__)
        return False, f"{type(exc).__name__}: {exc}"


def send_email(to: str, subject: str, body: str) -> tuple[bool, str]:
    """Public generic send used by password-reset and other services."""
    return _send(to, subject, body)


def send_test_email(recipient: str | None = None) -> tuple[bool, bool, str]:
    """Send one explicit test email. Returns (sent, configured, message)."""
    configured = email_configured()
    if not configured:
        last_test.update({"at": datetime.now(timezone.utc).isoformat(),
                          "recipient": recipient or "", "sent": False,
                          "message": "Email not configured."})
        st = email_status()
        return False, False, "Email not configured. Missing: " + ", ".join(st["missing"])

    to = (recipient or from_address()).strip()
    ok, msg = _send(
        to,
        "ExpirySense AI - test email",
        "This is a test email from ExpirySense AI. If you received it, SMTP delivery "
        "is working for this server at the time of the test.\n\n"
        "This test does not imply that future reminders will be delivered.",
    )
    last_test.update({"at": datetime.now(timezone.utc).isoformat(),
                      "recipient": to, "sent": ok, "message": msg})
    return ok, configured, msg


def send_reminder_email(
    user: "User | None", product: "Product", days_left: int, offset: int
) -> tuple[bool, str]:
    """Send an expiry reminder to the user's own account email address."""
    if not email_configured():
        return False, "Email not configured."
    if user is None:
        return False, "User not found."
    to = (getattr(user, "email", "") or "").strip()
    if not to or "@" not in to:
        return False, "User has no usable account email address."
    subject = (f"[ExpirySense] {product.name} expires in {days_left} day(s)"
               if days_left >= 0 else f"[ExpirySense] {product.name} has expired")
    body = (f"Product: {product.name}\nCategory: {product.category}\n"
            f"Expiry date: {product.expiry_date}\nDays remaining: {days_left}\n"
            f"Reminder offset: {offset} day(s)\n\n"
            "The expiry date comes from the saved, user-confirmed product record. "
            "Status derives from label evidence only; verify before use.")
    return _send(to, subject, body)
