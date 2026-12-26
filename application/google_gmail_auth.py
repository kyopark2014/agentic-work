"""Per-user Gmail OAuth access tokens for Gmail MCP.

Stores tokens under ``{SESSION_STORAGE_DIR}/{user}/google_gmail_oauth.json``.
AgentCore Runtime receives the access token via the invoke payload (same pattern
as ``llm_gateway_key``); the Runtime cannot read this app-local file.
"""

from __future__ import annotations

import json
import logging
import os
import time
from datetime import datetime, timezone
from typing import Any, Optional

logger = logging.getLogger("google_gmail_auth")

try:
    from application import oauth_token_store
except ImportError:  # pragma: no cover
    import oauth_token_store  # type: ignore

GMAIL_SCOPES = (
    "https://www.googleapis.com/auth/gmail.readonly",
    "https://www.googleapis.com/auth/gmail.compose",
    "https://www.googleapis.com/auth/gmail.modify",
)
GMAIL_SCOPE_STRING = " ".join(GMAIL_SCOPES)
# Re-auth a bit before Google's typical 3600s expiry.
EXPIRY_SKEW_SECONDS = 120


def _utils():
    try:
        from application import utils
    except ImportError:
        import utils  # type: ignore
    return utils


def token_path(user_id: str) -> str:
    utils = _utils()
    segment = utils.sanitize_user_path_segment(user_id) or "default"
    return os.path.join(utils.SESSION_STORAGE_DIR, segment, "google_gmail_oauth.json")


def _now() -> float:
    return time.time()


_PROVIDER = "google_gmail"


def _read(user_id: str) -> dict[str, Any] | None:
    try:
        raw = oauth_token_store.get(user_id, _PROVIDER)
        if not raw:
            raw = oauth_token_store.migrate_legacy_file(
                user_id, _PROVIDER, token_path(user_id)
            )
    except Exception as e:
        logger.warning("Failed to read Gmail token for %s: %s", user_id, e)
        return None
    if isinstance(raw, dict) and (raw.get("access_token") or "").strip():
        return raw
    return None


def _remove_legacy_file(user_id: str) -> None:
    path = token_path(user_id)
    try:
        if os.path.isfile(path):
            os.remove(path)
    except OSError as e:
        logger.warning("Failed to remove legacy Gmail token file: %s", e)


def _write(user_id: str, data: dict[str, Any]) -> dict[str, Any]:
    if not _utils().sanitize_user_path_segment(user_id):
        raise ValueError("Invalid user_id for Gmail token")
    oauth_token_store.put(user_id, _PROVIDER, data)
    _remove_legacy_file(user_id)
    return data


def save_access_token(
    user_id: str,
    access_token: str,
    *,
    expires_in: int | None = None,
    scope: str | None = None,
    token_type: str | None = None,
) -> dict[str, Any]:
    token = (access_token or "").strip()
    if not token:
        raise ValueError("access_token is required")
    ttl = int(expires_in) if expires_in and int(expires_in) > 0 else 3600
    expires_at = _now() + ttl
    data = {
        "access_token": token,
        "expires_at": expires_at,
        "expires_in": ttl,
        "scope": (scope or GMAIL_SCOPE_STRING).strip(),
        "token_type": (token_type or "Bearer").strip() or "Bearer",
        "updated_at": datetime.now(timezone.utc).isoformat(),
    }
    _write(user_id, data)
    logger.info(
        "Saved Gmail access token for %s (expires_in=%ss)",
        user_id,
        ttl,
    )
    return status_for_user(user_id)


def clear_token(user_id: str) -> None:
    try:
        oauth_token_store.delete(user_id, _PROVIDER)
        logger.info("Cleared Gmail token for %s", user_id)
    except Exception as e:
        logger.warning("Failed to clear Gmail token for %s: %s", user_id, e)
    _remove_legacy_file(user_id)


def is_token_fresh(record: dict[str, Any] | None, *, skew: int = EXPIRY_SKEW_SECONDS) -> bool:
    if not record:
        return False
    token = (record.get("access_token") or "").strip()
    if not token:
        return False
    expires_at = record.get("expires_at")
    try:
        exp = float(expires_at)
    except (TypeError, ValueError):
        return False
    return exp > (_now() + max(0, skew))


def get_access_token(user_id: str | None, *, allow_expired: bool = False) -> Optional[str]:
    if not user_id or not str(user_id).strip():
        return None
    record = _read(str(user_id).strip())
    if not record:
        return None
    if not allow_expired and not is_token_fresh(record):
        return None
    return (record.get("access_token") or "").strip() or None


def status_for_user(user_id: str | None) -> dict[str, Any]:
    if not user_id or not str(user_id).strip():
        return {
            "connected": False,
            "fresh": False,
            "expires_at": None,
            "scope": None,
            "scopes": list(GMAIL_SCOPES),
        }
    record = _read(str(user_id).strip())
    if not record:
        return {
            "connected": False,
            "fresh": False,
            "expires_at": None,
            "scope": None,
            "scopes": list(GMAIL_SCOPES),
        }
    expires_at = record.get("expires_at")
    try:
        exp = float(expires_at) if expires_at is not None else None
    except (TypeError, ValueError):
        exp = None
    fresh = is_token_fresh(record)
    return {
        "connected": True,
        "fresh": fresh,
        "expires_at": exp,
        "scope": record.get("scope"),
        "scopes": list(GMAIL_SCOPES),
        "updated_at": record.get("updated_at"),
    }


def mcp_selected(mcp_servers: list | None) -> bool:
    if not mcp_servers:
        return False
    names = {str(s).strip().lower() for s in mcp_servers if str(s).strip()}
    return bool(names & {"gmail", "google-gmail", "google gmail", "google_gmail"})
