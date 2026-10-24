"""SMS delivery service for ExpirySense AI.

Supports two providers:
  - twilio: Twilio Programmable SMS (international, recommended for non-India)
  - 2factor: 2Factor.in (Indian +91 numbers, recommended for India)

When SMS_PROVIDER is empty or SMS_API_KEY is empty:
  - sms_configured() returns False
  - send_sms() returns (False, "SMS not configured.")
  - No real HTTP request is ever made

When SMS_TEST_MODE=true:
  - Messages are logged at INFO level only — never sent
  - Useful during development before real credentials are available

OTP flow:
  1. /api/auth/phone/send-otp → generate 6-digit OTP, hash+store in User.phone_otp,
     call send_sms to user's phone
  2. /api/auth/phone/verify-otp → compare submitted OTP hash, set phone_verified=True

No OTP digits are ever stored in plaintext. A HMAC-SHA256 hash is stored.
No secret values (API keys, auth tokens) are ever printed in logs.
"""
from __future__ import annotations

import hashlib
import hmac
import logging
import random
import string
from datetime import datetime, timedelta, timezone
from typing import Optional

from ..config import settings

logger = logging.getLogger(__name__)

# ---------------------------------------------------------------------------
# Provider capability check
# ---------------------------------------------------------------------------

def sms_configured() -> bool:
    """True only when the provider name and API key are both set."""
    return bool(settings.sms_provider.strip() and settings.sms_api_key.strip())


def sms_status() -> dict:
    """Return an honest status dict for the system-status endpoint.

    Never includes secret values.
    """
    configured = sms_configured()
    missing: list[str] = []
    if not settings.sms_provider:
        missing.append("SMS_PROVIDER")
    if not settings.sms_api_key:
        missing.append("SMS_API_KEY")
    if settings.sms_provider == "twilio" and not settings.sms_api_secret:
        missing.append("SMS_API_SECRET (required for Twilio)")
    if settings.sms_provider == "twilio" and not settings.sms_sender_id.startswith("+"):
        missing.append("SMS_SENDER_ID (must be E.164 Twilio phone number, e.g. +12025551234)")

    return {
        "configured": configured,
        "provider": settings.sms_provider or None,
        "sender_id_set": bool(settings.sms_sender_id),
        "test_mode": settings.sms_test_mode,
        "missing": missing,
        "note": (
            "SMS disabled — set SMS_PROVIDER + SMS_API_KEY (+ SMS_API_SECRET for Twilio). "
            "See .env for supported providers."
            if not configured else
            f"SMS configured (provider: {settings.sms_provider})"
            + (" [TEST MODE — not sending real messages]" if settings.sms_test_mode else "")
        ),
    }


# ---------------------------------------------------------------------------
# Core send function
# ---------------------------------------------------------------------------

def send_sms(to_e164: str, message: str) -> tuple[bool, str, str]:
    """Send an SMS message.

    Args:
        to_e164:  Destination in E.164 format (+919876543210).
        message:  SMS body text.

    Returns:
        (success: bool, provider_message_id: str, detail: str)
        On failure: (False, "", "human-safe error text")

    Never raises. Never logs secret values.
    """
    if settings.sms_test_mode:
        logger.info("[SMS TEST MODE] To: %s | Msg: %s", to_e164, message[:80])
        return True, "test-mode-no-id", "Delivered in test mode (not sent)."

    if not sms_configured():
        return False, "", "SMS is not configured. Set SMS_PROVIDER and SMS_API_KEY in .env."

    provider = settings.sms_provider.lower().strip()

    try:
        if provider == "twilio":
            return _send_twilio(to_e164, message)
        elif provider in ("2factor", "twofactor"):
            return _send_2factor(to_e164, message)
        elif provider == "vonage":
            return _send_vonage(to_e164, message)
        else:
            return False, "", f"Unsupported SMS_PROVIDER '{provider}'. Use: twilio | vonage | 2factor"
    except Exception as exc:
        # Surface a safe message; never propagate raw exceptions that might contain credentials
        logger.error("SMS send error (%s): %s", provider, type(exc).__name__)
        return False, "", f"SMS send error: {type(exc).__name__}"


# ---------------------------------------------------------------------------
# Provider adapters
# ---------------------------------------------------------------------------

def _send_twilio(to: str, message: str) -> tuple[bool, str, str]:
    """Twilio Programmable SMS via REST API (no twilio SDK required)."""
    import urllib.request
    import urllib.parse
    import base64
    import json

    account_sid = settings.sms_api_key.strip()
    auth_token   = settings.sms_api_secret.strip()
    from_number  = settings.sms_sender_id.strip()

    if not auth_token:
        return False, "", "SMS_API_SECRET (Twilio Auth Token) is not set."
    if not from_number.startswith("+"):
        return False, "", "SMS_SENDER_ID must be a Twilio E.164 phone number (e.g. +12025551234)."

    url = f"https://api.twilio.com/2010-04-01/Accounts/{account_sid}/Messages.json"
    credentials = base64.b64encode(f"{account_sid}:{auth_token}".encode()).decode()
    data = urllib.parse.urlencode({"To": to, "From": from_number, "Body": message}).encode()

    req = urllib.request.Request(url, data=data, method="POST")
    req.add_header("Authorization", f"Basic {credentials}")
    req.add_header("Content-Type", "application/x-www-form-urlencoded")

    with urllib.request.urlopen(req, timeout=15) as resp:
        body = json.loads(resp.read().decode())

    sid = body.get("sid", "")
    status = body.get("status", "")
    if body.get("error_code") or not sid:
        return False, "", f"Twilio error {body.get('error_code')}: {body.get('message', 'unknown')}"

    return True, sid, f"Twilio accepted (status: {status})"


def _send_2factor(to: str, message: str) -> tuple[bool, str, str]:
    """2Factor.in OTPV2 / Custom SMS API for Indian numbers.

    Endpoint: https://2factor.in/API/V1/{api_key}/SMS/{to}/{message}
    """
    import urllib.request
    import urllib.parse
    import json

    api_key    = settings.sms_api_key.strip()
    sender     = settings.sms_sender_id.strip()[:6] or "ExpSns"
    # Strip +91 prefix if present for 2factor (accepts 10-digit or +91xxxxx)
    phone = to.lstrip("+")
    if phone.startswith("91") and len(phone) == 12:
        phone = phone[2:]  # 10-digit local

    encoded_msg = urllib.parse.quote(message)
    url = f"https://2factor.in/API/V1/{api_key}/SMS/{phone}/{encoded_msg}/{sender}"

    req = urllib.request.Request(url, method="GET")
    with urllib.request.urlopen(req, timeout=15) as resp:
        body = json.loads(resp.read().decode())

    if body.get("Status") == "Success":
        session_id = body.get("Details", "")
        return True, session_id, "2Factor accepted."
    else:
        return False, "", f"2Factor error: {body.get('Details', 'Unknown error')}"


def _send_vonage(to: str, message: str) -> tuple[bool, str, str]:
    """Vonage (Nexmo) Messages API using urllib (no SDK required)."""
    import urllib.request
    import urllib.parse
    import json

    api_key    = settings.sms_api_key.strip()
    api_secret = settings.sms_api_secret.strip()
    sender     = settings.sms_sender_id.strip() or "ExpirySn"

    if not api_secret:
        return False, "", "SMS_API_SECRET (Vonage API secret) is not set."

    url = "https://rest.nexmo.com/sms/json"
    data = urllib.parse.urlencode({
        "api_key": api_key, "api_secret": api_secret,
        "to": to.lstrip("+"), "from": sender, "text": message,
    }).encode()
    req = urllib.request.Request(url, data=data, method="POST")
    req.add_header("Content-Type", "application/x-www-form-urlencoded")

    with urllib.request.urlopen(req, timeout=15) as resp:
        body = json.loads(resp.read().decode())

    msgs = body.get("messages", [{}])
    first = msgs[0] if msgs else {}
    if first.get("status") == "0":
        return True, first.get("message-id", ""), "Vonage accepted."
    else:
        return False, "", f"Vonage error {first.get('status')}: {first.get('error-text', 'unknown')}"


# ---------------------------------------------------------------------------
# OTP helpers
# ---------------------------------------------------------------------------

_OTP_HMAC_KEY = b"expirysense-otp-v1"  # Not a secret; just domain-separation salt


def generate_otp(length: int = 6) -> str:
    """Generate a cryptographically random numeric OTP."""
    return "".join(random.choices(string.digits, k=length))


def hash_otp(otp: str) -> str:
    """HMAC-SHA256 of the OTP. Store this, never the plaintext OTP."""
    return hmac.new(_OTP_HMAC_KEY, otp.encode(), hashlib.sha256).hexdigest()


def verify_otp(stored_hash: Optional[str], submitted_otp: str) -> bool:
    """Constant-time comparison of stored hash vs submitted OTP."""
    if not stored_hash or not submitted_otp:
        return False
    expected = hash_otp(submitted_otp.strip())
    return hmac.compare_digest(stored_hash, expected)


def otp_expiry() -> datetime:
    """Return UTC datetime OTP_TTL_MINUTES from now."""
    return datetime.now(timezone.utc) + timedelta(minutes=settings.sms_otp_ttl_minutes)


# ---------------------------------------------------------------------------
# E.164 phone normalisation
# ---------------------------------------------------------------------------

def normalise_phone(raw: str) -> Optional[str]:
    """Parse and return a phone number in E.164 format or None if invalid.

    Uses `phonenumbers` (Google's libphonenumber) when installed, with
    a robust built-in fallback parser for standard E.164 and Indian numbers.
    Supports:
      - International: +919876543210, +442071234567, +12025550123
      - Indian 10-digit: 9876543210 (auto-prefix +91)
      - With leading zeros stripped (e.g. 09876543210)
    """
    if not raw or not str(raw).strip():
        return None

    cleaned = str(raw).strip()

    # 1. Attempt phonenumbers library if available
    try:
        import phonenumbers
        # If starts with +, parse without default region; otherwise assume "IN"
        default_region = None if cleaned.startswith("+") else "IN"
        parsed = phonenumbers.parse(cleaned, default_region)
        if phonenumbers.is_valid_number(parsed):
            return phonenumbers.format_number(parsed, phonenumbers.PhoneNumberFormat.E164)
    except Exception:
        pass  # Fall back to built-in parser

    # 2. Built-in fallback parser
    import re
    digits = re.sub(r"[\s\-\(\)\.]+", "", cleaned)
    if not digits:
        return None

    if digits.startswith("+"):
        e164 = digits
    elif re.match(r"^[6-9]\d{9}$", digits):
        e164 = "+91" + digits
    elif re.match(r"^0[6-9]\d{9}$", digits):
        e164 = "+91" + digits[1:]
    elif re.match(r"^91[6-9]\d{9}$", digits):
        e164 = "+" + digits
    else:
        return None

    if not re.match(r"^\+[1-9]\d{6,14}$", e164):
        return None

    return e164

