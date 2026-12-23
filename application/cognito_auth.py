"""Cognito (Google federation) login + per-user JWT for agent-gateway.

Flow (Authorization Code + PKCE, public app client, no secret):
  /api/session/cognito/login    -> redirect to Cognito Hosted UI (identity_provider=Google)
  /api/session/cognito/callback -> exchange code, verify ID token (JWKS), start the
                                   normal HMAC session cookie, keep the Cognito tokens
                                   server-side (DynamoDB, ECS task role only).

The Cognito *access token* is what agent-gateway (CUSTOM_JWT) validates. ECS refreshes
it when needed and hands it to the runtime in the invoke payload; the runtime only
forwards it.

Config keys (application/config.json, written by scripts/setup_cognito_gateway.py):
  cognito_user_pool_id, cognito_region, cognito_domain, cognito_client_id
"""

from __future__ import annotations

import base64
import hashlib
import json
import logging
import secrets
import time
import urllib.error
import urllib.parse
import urllib.request
from typing import Any, Optional

import jwt  # PyJWT[crypto]

try:
    from application import oauth_token_store, utils
except ImportError:  # pragma: no cover
    import oauth_token_store  # type: ignore
    import utils  # type: ignore

logger = logging.getLogger("cognito_auth")

PROVIDER = "cognito"  # per-user token record in oauth_token_store
PENDING_PROVIDER = "cognito-login"  # in-flight PKCE state
EXPIRY_SKEW_SECONDS = 120
SCOPES = "openid email profile"

_jwks_clients: dict[str, jwt.PyJWKClient] = {}


def _cfg() -> dict[str, Any]:
    cfg = utils.load_config()
    return {
        "pool": (cfg.get("cognito_user_pool_id") or "").strip(),
        "region": (cfg.get("cognito_region") or cfg.get("region") or "us-west-2").strip(),
        "domain": (cfg.get("cognito_domain") or "").strip().removeprefix("https://").rstrip("/"),
        "client_id": (cfg.get("cognito_client_id") or "").strip(),
    }


def is_configured() -> bool:
    c = _cfg()
    return bool(c["pool"] and c["domain"] and c["client_id"])


def issuer() -> str:
    c = _cfg()
    return f"https://cognito-idp.{c['region']}.amazonaws.com/{c['pool']}"


def _b64url(raw: bytes) -> str:
    return base64.urlsafe_b64encode(raw).decode("ascii").rstrip("=")


def build_login_url(redirect_uri: str) -> str:
    """Create PKCE state and return the Cognito Hosted UI URL (Google only)."""
    c = _cfg()
    state = secrets.token_urlsafe(32)
    verifier = _b64url(secrets.token_bytes(48))
    challenge = _b64url(hashlib.sha256(verifier.encode("ascii")).digest())
    oauth_token_store.put_pending(
        PENDING_PROVIDER, state, {"verifier": verifier, "redirect_uri": redirect_uri}
    )
    query = urllib.parse.urlencode(
        {
            "response_type": "code",
            "client_id": c["client_id"],
            "redirect_uri": redirect_uri,
            "scope": SCOPES,
            "state": state,
            "code_challenge": challenge,
            "code_challenge_method": "S256",
            "identity_provider": "Google",
        }
    )
    return f"https://{c['domain']}/oauth2/authorize?{query}"


def build_logout_url(logout_uri: str) -> str:
    """Cognito Hosted UI /logout URL: clears the Cognito session cookie in the browser.

    Without this the Hosted UI keeps its own session, so the next login silently
    reuses the previous Google account instead of letting the user pick another.
    ``logout_uri`` must be one of the app client's registered LogoutURLs.
    """
    c = _cfg()
    query = urllib.parse.urlencode({"client_id": c["client_id"], "logout_uri": logout_uri})
    return f"https://{c['domain']}/logout?{query}"


def _token_request(fields: dict[str, str]) -> dict[str, Any]:
    c = _cfg()
    req = urllib.request.Request(
        f"https://{c['domain']}/oauth2/token",
        data=urllib.parse.urlencode(fields).encode("utf-8"),
        headers={"Content-Type": "application/x-www-form-urlencoded"},
        method="POST",
    )
    try:
        with urllib.request.urlopen(req, timeout=10) as resp:
            return json.loads(resp.read().decode("utf-8"))
    except urllib.error.HTTPError as e:
        body = e.read().decode("utf-8", errors="replace")
        raise ValueError(f"Cognito token request failed ({e.code}): {body}") from e
    except Exception as e:
        raise ValueError(f"Cognito token request failed: {e}") from e


def verify_id_token(id_token: str) -> dict[str, Any]:
    c = _cfg()
    iss = issuer()
    client = _jwks_clients.get(iss)
    if client is None:
        client = jwt.PyJWKClient(f"{iss}/.well-known/jwks.json")
        _jwks_clients[iss] = client
    key = client.get_signing_key_from_jwt(id_token).key
    try:
        claims = jwt.decode(
            id_token,
            key,
            algorithms=["RS256"],
            audience=c["client_id"],
            issuer=iss,
            options={"require": ["exp", "iat", "iss", "aud", "sub"]},
        )
    except jwt.PyJWTError as e:
        raise ValueError(f"Invalid Cognito ID token: {e}") from e
    if claims.get("token_use") != "id":
        raise ValueError("Not an ID token")
    email = (claims.get("email") or "").strip()
    if not email:
        raise ValueError("Token does not contain email")
    if claims.get("email_verified") in ("false", False):
        raise ValueError("Email is not verified")
    return claims


def _record(tokens: dict[str, Any], previous: Optional[dict[str, Any]] = None) -> dict[str, Any]:
    now = int(time.time())
    return {
        "access_token": tokens.get("access_token", ""),
        "id_token": tokens.get("id_token", ""),
        # Refresh grants do not return a new refresh token; keep the old one.
        "refresh_token": tokens.get("refresh_token")
        or (previous or {}).get("refresh_token", ""),
        "expires_at": now + int(tokens.get("expires_in") or 3600),
    }


def finish_login(state: str, code: str) -> dict[str, Any]:
    """Complete the callback. Returns verified ID-token claims (email, name, ...)."""
    pending = oauth_token_store.pop_pending(PENDING_PROVIDER, state)
    if not pending:
        raise ValueError("Unknown or expired login state")
    tokens = _token_request(
        {
            "grant_type": "authorization_code",
            "client_id": _cfg()["client_id"],
            "code": code,
            "redirect_uri": pending["redirect_uri"],
            "code_verifier": pending["verifier"],
        }
    )
    claims = verify_id_token(tokens.get("id_token", ""))
    email = claims["email"].strip().lower()
    oauth_token_store.put(email, PROVIDER, _record(tokens))
    return claims


def _fresh_record(user_id: str) -> Optional[dict[str, Any]]:
    """The user's Cognito token record, refreshed when near expiry (None if none)."""
    if not is_configured() or not user_id:
        return None
    try:
        record = oauth_token_store.get(user_id, PROVIDER)
    except Exception:
        logger.exception("cognito token read failed")
        return None
    if not record:
        return None
    if record.get("expires_at", 0) - EXPIRY_SKEW_SECONDS > time.time():
        return record
    refresh = record.get("refresh_token")
    if not refresh:
        return None
    try:
        tokens = _token_request(
            {
                "grant_type": "refresh_token",
                "client_id": _cfg()["client_id"],
                "refresh_token": refresh,
            }
        )
    except ValueError as e:
        logger.warning("cognito refresh failed for %s: %s", user_id, e)
        return None
    record = _record(tokens, record)
    oauth_token_store.put(user_id, PROVIDER, record)
    return record


def get_id_token(user_id: str) -> str:
    """Fresh Cognito ID token (carries the email claim) for ``user_id``.

    use-vault authenticates with this. Returns "" when the user has no Cognito
    session (e.g. local bypass login).
    """
    record = _fresh_record(user_id)
    return (record or {}).get("id_token", "")


def get_access_token(user_id: str) -> str:
    record = _fresh_record(user_id)
    return (record or {}).get("access_token", "")


def clear(user_id: str) -> None:
    try:
        oauth_token_store.delete(user_id, PROVIDER)
    except Exception:
        logger.exception("cognito token delete failed")
