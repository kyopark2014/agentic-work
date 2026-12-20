"""Bind the MCP caller's identity from a signed token, never from tool arguments.

The model controls every tool argument, so ``actor_id`` can be anything a
prompt injection says. The host (agentic-work ECS) signs a short-lived token for
the signed-in user (Ed25519); the runtime only forwards it in a custom header.
This server holds just the PUBLIC key (``USER_TOKEN_PUBKEY``), so it can verify
but nobody in the chain can mint a token for another user.

``USER_TOKEN_MODE``:
* ``enforce``: a valid token is required; its uid replaces ``actor_id``.
* ``observe`` (default until the public key is rolled out): trust ``actor_id``
  like before, but log when it disagrees with a valid token.
"""

from __future__ import annotations

import base64
import contextvars
import json
import logging
import os
import time
from typing import Any, Optional

logger = logging.getLogger("caller-identity")

HEADER = "x-amzn-bedrock-agentcore-runtime-custom-vault-token"
AUDIENCE = "ob-note-vault"
MAX_LIFETIME_SECONDS = 12 * 60 * 60

_caller_uid: contextvars.ContextVar[str] = contextvars.ContextVar("caller_uid", default="")
_caller_checked: contextvars.ContextVar[bool] = contextvars.ContextVar(
    "caller_checked", default=False
)


def mode() -> str:
    value = (os.environ.get("USER_TOKEN_MODE") or "").strip().lower()
    if value in ("enforce", "observe"):
        return value
    # Secure once a key is configured; permissive only while rolling out.
    return "enforce" if (os.environ.get("USER_TOKEN_PUBKEY") or "").strip() else "observe"


def _b64d(value: str) -> bytes:
    return base64.urlsafe_b64decode(value + "=" * (-len(value) % 4))


def verify_token(token: str) -> Optional[str]:
    """Return the uid of a valid token, else None (never raises)."""
    parts = (token or "").strip().split(".")
    pub = (os.environ.get("USER_TOKEN_PUBKEY") or "").strip()
    if len(parts) != 3 or parts[0] != "v1" or not pub:
        return None
    try:
        from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PublicKey

        Ed25519PublicKey.from_public_bytes(_b64d(pub)).verify(
            _b64d(parts[2]), parts[1].encode("ascii")
        )
        claims = json.loads(_b64d(parts[1]).decode("utf-8"))
    except Exception:
        return None
    uid = str(claims.get("uid") or "").strip()
    exp = claims.get("exp")
    now = int(time.time())
    if (
        not uid
        or claims.get("aud") != AUDIENCE
        or not isinstance(exp, int)
        or exp < now
        or exp > now + MAX_LIFETIME_SECONDS
    ):
        return None
    return uid


def set_from_headers(headers: Any) -> None:
    """Record the verified caller for this request (cleared when absent/invalid)."""
    uid = ""
    try:
        raw = (headers.get(HEADER) or "") if headers is not None else ""
        uid = verify_token(raw) or ""
    except Exception:
        uid = ""
    _caller_uid.set(uid)
    _caller_checked.set(True)


def bind_actor(actor_id: str) -> str:
    """Return the actor id this request may act as.

    enforce: the token's uid (the supplied ``actor_id`` is ignored); no valid
    token -> PermissionError. observe: ``actor_id`` as before.
    """
    verified = _caller_uid.get()
    supplied = (actor_id or "").strip()
    if mode() == "enforce":
        if not verified:
            raise PermissionError("no valid caller identity token; refusing.")
        if supplied and supplied.lower() != verified.lower():
            logger.warning(
                "overriding caller-supplied actor_id=%r with token uid", supplied
            )
        return verified
    if verified and supplied and supplied.lower() != verified.lower():
        logger.warning(
            "observe: actor_id=%r differs from token uid (would be overridden)", supplied
        )
    return supplied or verified
