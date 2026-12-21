"""Verify the ECS-signed identity token carried in the invoke payload.

The runtime only holds the public key (``RUNTIME_IDENTITY_PUBKEY``), so code
running inside it cannot mint a token for another user. See
``application/runtime_identity.py`` for the signer.

``RUNTIME_IDENTITY_MODE``:
* ``enforce`` (default): reject requests without a valid, matching token.
* ``observe``: log failures but trust the payload (rollout only).
* ``off``: skip verification (local development only).
"""

from __future__ import annotations

import base64
import json
import logging
import os
import time
from typing import Optional

from cryptography.exceptions import InvalidSignature
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PublicKey

logger = logging.getLogger(__name__)

VERSION = "v1"


class IdentityError(Exception):
    pass


def mode() -> str:
    value = (os.environ.get("RUNTIME_IDENTITY_MODE") or "enforce").strip().lower()
    return value if value in ("enforce", "observe", "off") else "enforce"


def _b64d(value: str) -> bytes:
    return base64.urlsafe_b64decode(value + "=" * (-len(value) % 4))


def verify_token(token: str) -> dict:
    """Return the verified claims ``{uid, sid, tid, exp}`` or raise IdentityError."""
    pub_b64 = (os.environ.get("RUNTIME_IDENTITY_PUBKEY") or "").strip()
    if not pub_b64:
        raise IdentityError("RUNTIME_IDENTITY_PUBKEY is not configured")
    parts = (token or "").strip().split(".")
    if len(parts) != 3 or parts[0] != VERSION:
        raise IdentityError("missing or malformed identity token")
    _, payload_b64, sig_b64 = parts
    try:
        Ed25519PublicKey.from_public_bytes(_b64d(pub_b64)).verify(
            _b64d(sig_b64), payload_b64.encode("ascii")
        )
        claims = json.loads(_b64d(payload_b64).decode("utf-8"))
    except (InvalidSignature, ValueError, TypeError):
        raise IdentityError("invalid identity token signature")
    uid = str(claims.get("uid") or "").strip()
    sid = str(claims.get("sid") or "").strip()
    exp = claims.get("exp")
    if not uid or not sid or not isinstance(exp, int):
        raise IdentityError("identity token claims incomplete")
    if exp < int(time.time()):
        raise IdentityError("identity token expired")
    return {"uid": uid, "sid": sid, "tid": str(claims.get("tid") or ""),
            "wsid": str(claims.get("wsid") or ""), "exp": exp}


def authenticate(
    payload: dict, header_session_id: Optional[str]
) -> tuple[Optional[dict], Optional[str]]:
    """Check the payload against its token.

    Returns ``(claims, error)``. ``claims`` is set when verification passed.
    ``error`` is set when the request must be rejected (enforce mode) – in
    observe mode failures are only logged and ``(None, None)`` is returned.
    """
    current = mode()
    if current == "off":
        return None, None
    try:
        claims = verify_token(str(payload.get("identity_token") or ""))
        if str(payload.get("user_id") or "").strip() != claims["uid"]:
            raise IdentityError("user_id does not match identity token")
        if str(payload.get("runtime_session_id") or "").strip() != claims["sid"]:
            raise IdentityError("runtime_session_id does not match identity token")
        header = (header_session_id or "").strip()
        # The AgentCore session header is the per-user workspace session
        # (it scopes the s3BucketMount prefix); the signed claim pins it.
        expected_header = claims["wsid"] or claims["sid"]
        if header and header != expected_header:
            raise IdentityError("session header does not match identity token")
        return claims, None
    except IdentityError as exc:
        logger.warning("runtime identity check failed (%s mode): %s", current, exc)
        if current == "observe":
            return None, None
        return None, str(exc)
