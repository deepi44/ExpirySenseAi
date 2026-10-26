"""Short-lived signed tokens for authenticated image URLs.

Supabase-authenticated browsers send a Bearer token on API calls, but plain
``<img src="...">`` requests cannot attach that header.  These HMAC-signed
tokens let the image endpoint authorise the request without weakening
per-user ownership checks or exposing filesystem paths.
"""
from __future__ import annotations

import hashlib
import hmac
import time

from ..config import settings

DEFAULT_TTL_SECONDS = 7 * 24 * 60 * 60  # seven days


def _signature(user_id: int, image_id: int, expires_at: int) -> str:
    message = f"{user_id}:{image_id}:{expires_at}".encode("utf-8")
    return hmac.new(settings.secret_key.encode("utf-8"), message, hashlib.sha256).hexdigest()


def make_image_token(user_id: int, image_id: int, ttl_seconds: int = DEFAULT_TTL_SECONDS) -> str:
    expires_at = int(time.time()) + max(60, int(ttl_seconds))
    return f"{expires_at}.{_signature(user_id, image_id, expires_at)}"


def verify_image_token(token: str | None, user_id: int, image_id: int) -> bool:
    if not token:
        return False
    try:
        expires_raw, signature = token.split(".", 1)
        expires_at = int(expires_raw)
    except (ValueError, TypeError):
        return False
    if expires_at < int(time.time()):
        return False
    return hmac.compare_digest(signature, _signature(user_id, image_id, expires_at))
