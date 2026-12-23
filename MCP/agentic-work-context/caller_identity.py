"""Bind the MCP caller's identity from a Cognito ID token, never from tool arguments.

The model controls every tool argument, so ``user_id`` can be anything a prompt
injection says. The runtime's inbound auth is CUSTOM_JWT (agentic-work's Cognito
user pool, Google federation): AgentCore rejects requests without a valid token,
and this server verifies the forwarded ``Authorization: Bearer <ID token>`` again
(JWKS, issuer, audience, ``token_use=id``, verified email) and uses the token's
email as the only identity. The caller-supplied ``user_id`` is ignored.
"""

from __future__ import annotations

import contextvars
import logging
import os
from typing import Any, Optional

logger = logging.getLogger("caller-identity")

HEADER = "authorization"

_caller_uid: contextvars.ContextVar[str] = contextvars.ContextVar("caller_uid", default="")
_jwks_client: Any = None
_jwks_url: str = ""


def _settings() -> tuple[str, str, list[str]]:
    pool = (os.environ.get("COGNITO_USER_POOL_ID") or "").strip()
    region = (os.environ.get("COGNITO_REGION") or "us-west-2").strip()
    audiences = [
        a.strip()
        for a in (os.environ.get("COGNITO_ALLOWED_CLIENT_IDS") or "").split(",")
        if a.strip()
    ]
    return pool, region, audiences


def _issuer(pool: str, region: str) -> str:
    return f"https://cognito-idp.{region}.amazonaws.com/{pool}"


def _client(pool: str, region: str):
    global _jwks_client, _jwks_url
    import jwt

    url = f"{_issuer(pool, region)}/.well-known/jwks.json"
    if _jwks_client is None or _jwks_url != url:
        _jwks_client = jwt.PyJWKClient(url, cache_keys=True, lifespan=3600)
        _jwks_url = url
    return _jwks_client


def verify_token(token: str) -> Optional[str]:
    """Return the verified lowercase email of a Cognito ID token, else None (never raises)."""
    token = (token or "").strip()
    pool, region, audiences = _settings()
    if not pool or not audiences or token.count(".") != 2:
        return None
    try:
        import jwt

        key = _client(pool, region).get_signing_key_from_jwt(token).key
        claims = jwt.decode(
            token,
            key,
            algorithms=["RS256"],
            issuer=_issuer(pool, region),
            audience=audiences,
            options={"require": ["exp", "iat", "iss", "aud"]},
        )
    except Exception as exc:
        logger.warning("caller token rejected: %s", exc)
        return None
    if claims.get("token_use") != "id":
        logger.warning("caller token rejected: token_use=%r (ID token required)", claims.get("token_use"))
        return None
    email = str(claims.get("email") or "").strip().lower()
    if not email or claims.get("email_verified") is False:
        return None
    return email


def set_from_headers(headers: Any) -> None:
    """Record the verified caller for this request (cleared when absent/invalid)."""
    uid = ""
    try:
        raw = (headers.get(HEADER) or "") if headers is not None else ""
        parts = raw.strip().split(None, 1)
        if len(parts) == 2 and parts[0].lower() == "bearer":
            uid = verify_token(parts[1]) or ""
    except Exception:
        uid = ""
    _caller_uid.set(uid)


def bind_actor(actor_id: str) -> str:
    """Return the identity this request may act as: the token's email, always.

    No valid token -> PermissionError. The supplied ``actor_id`` is never trusted.
    """
    verified = _caller_uid.get()
    if not verified:
        raise PermissionError("no valid caller identity token; refusing.")
    supplied = (actor_id or "").strip()
    if supplied and supplied.lower() != verified:
        logger.warning("overriding caller-supplied user_id=%r with token email", supplied)
    return verified
