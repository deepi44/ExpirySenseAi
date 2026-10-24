"""Supabase JWT verification and authentication module for ExpirySense AI.

Validates RS256/ES256/HS256 tokens issued by Supabase Auth using the project's JWKS.
Extracts user identity (UUID, email, role, metadata) securely on the server side.
"""
from __future__ import annotations

import logging
from typing import Any, Optional
from pydantic import BaseModel
import jwt
from jwt import PyJWKClient

from .config import settings

logger = logging.getLogger("expirysense.auth")

# Lazy-initialized JWK client for Supabase project
_jwk_client: Optional[PyJWKClient] = None


def get_jwk_client() -> PyJWKClient:
    global _jwk_client
    if _jwk_client is None:
        supabase_url = (settings.supabase_url or "").rstrip("/")
        jwks_url = f"{supabase_url}/auth/v1/.well-known/jwks.json"
        _jwk_client = PyJWKClient(jwks_url, cache_jwk_set=True, lifespan=3600)
    return _jwk_client


class SupabaseUser(BaseModel):
    id: str  # Supabase UUID
    email: str
    full_name: str = ""
    is_admin: bool = False
    role: str = "authenticated"


def verify_supabase_token(token: str) -> Optional[SupabaseUser]:
    """Verify a Supabase JWT Bearer token and return the authenticated SupabaseUser.

    Returns None if verification fails.
    """
    if not token or not token.strip():
        return None

    clean_token = token.strip()
    if clean_token.lower().startswith("bearer "):
        clean_token = clean_token[7:].strip()

    try:
        # First attempt: Verify using Supabase project JWKS (standard for RS256/ES256 tokens)
        client = get_jwk_client()
        signing_key = client.get_signing_key_from_jwt(clean_token)
        payload = jwt.decode(
            clean_token,
            signing_key.key,
            algorithms=["RS256", "ES256", "HS256"],
            audience="authenticated",
            options={"verify_aud": True},
        )
    except Exception as jwks_err:
        # Second attempt: If project uses legacy HS256 with JWT secret
        if settings.supabase_jwt_secret:
            try:
                payload = jwt.decode(
                    clean_token,
                    settings.supabase_jwt_secret,
                    algorithms=["HS256"],
                    audience="authenticated",
                    options={"verify_aud": True},
                )
            except Exception as hs_err:
                logger.warning("Supabase token verification failed (HS256 fallback also failed: %s)", hs_err)
                return None
        else:
            logger.debug("Supabase token verification failed: %s", jwks_err)
            return None

    sub = payload.get("sub")
    if not sub:
        return None

    email = (payload.get("email") or "").lower()
    user_metadata = payload.get("user_metadata") or {}
    full_name = user_metadata.get("full_name") or payload.get("name") or ""
    role = payload.get("role") or "authenticated"

    # Admin check: check app_metadata or is_admin claim
    app_metadata = payload.get("app_metadata") or {}
    is_admin = bool(app_metadata.get("is_admin") or app_metadata.get("claims_admin") or False)

    return SupabaseUser(
        id=str(sub),
        email=email,
        full_name=str(full_name).strip(),
        is_admin=is_admin,
        role=str(role),
    )
