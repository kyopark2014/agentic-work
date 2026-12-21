"""Signed identity token the ECS app hands to the AgentCore runtime.

The runtime executes LLM-controlled code, so ``user_id`` / ``runtime_session_id``
in the invoke payload cannot be trusted by themselves. The ECS app signs
``{uid, sid, tid, exp}`` with an Ed25519 private key; the runtime only holds the
public key (``RUNTIME_IDENTITY_PUBKEY``) and so can verify but never mint.

The private seed is derived from ``session-signing-key`` (readable by the ECS
task role only), so no extra secret is needed. ``derive_seed`` must stay in sync
with ``runtime_agent/langgraph/installer.py`` which publishes the public key.

Token: ``v1.<payload_b64>.<sig_b64>``.
"""

from __future__ import annotations

import base64
import hashlib
import hmac
import json
import time

from cryptography.hazmat.primitives import serialization
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey

VERSION = "v1"
LABEL = b"runtime-identity/ed25519/v1"
MAX_AGE_SECONDS = 2 * 60 * 60


def _b64e(raw: bytes) -> str:
    return base64.urlsafe_b64encode(raw).decode("ascii").rstrip("=")


def derive_seed(session_key: bytes) -> bytes:
    return hmac.new(session_key, LABEL, hashlib.sha256).digest()


def _private_key() -> Ed25519PrivateKey:
    try:
        from application import session_cookie
    except ImportError:
        import session_cookie  # type: ignore

    return Ed25519PrivateKey.from_private_bytes(
        derive_seed(session_cookie.get_signing_key())
    )


def public_key_b64() -> str:
    raw = _private_key().public_key().public_bytes(
        serialization.Encoding.Raw, serialization.PublicFormat.Raw
    )
    return _b64e(raw)


def mint(
    user_id: str,
    runtime_session_id: str,
    task_id: str = "",
    *,
    workspace_session_id: str = "",
    max_age_seconds: int = MAX_AGE_SECONDS,
) -> str:
    uid = (user_id or "").strip()
    sid = (runtime_session_id or "").strip()
    if not uid or not sid:
        raise ValueError("user_id and runtime_session_id required")
    payload = json.dumps(
        {
            "uid": uid,
            "sid": sid,
            "tid": (task_id or "").strip(),
            "wsid": (workspace_session_id or "").strip(),
            "exp": int(time.time()) + int(max_age_seconds),
        },
        separators=(",", ":"),
        ensure_ascii=False,
    )
    payload_b64 = _b64e(payload.encode("utf-8"))
    sig = _private_key().sign(payload_b64.encode("ascii"))
    return f"{VERSION}.{payload_b64}.{_b64e(sig)}"


VAULT_TOKEN_AUDIENCE = "ob-note-vault"
VAULT_TOKEN_MAX_AGE_SECONDS = 15 * 60


def mint_vault_token(
    user_id: str, *, max_age_seconds: int = VAULT_TOKEN_MAX_AGE_SECONDS
) -> str:
    """Short-lived per-user token ob-note verifies with this key's PUBLIC half.

    The runtime and MCP servers only forward it; none of them can mint one.
    Same wire format as ``mint`` (``v1.<payload>.<sig>``) but payload is
    ``{uid, aud, exp}`` and ``aud`` pins it to ob-note, so a runtime-identity
    token can never be replayed against the vault API (and vice versa).
    """
    uid = (user_id or "").strip()
    if not uid:
        raise ValueError("user_id required")
    payload = json.dumps(
        {
            "uid": uid,
            "aud": VAULT_TOKEN_AUDIENCE,
            "exp": int(time.time()) + int(max_age_seconds),
        },
        separators=(",", ":"),
        ensure_ascii=False,
    )
    payload_b64 = _b64e(payload.encode("utf-8"))
    sig = _private_key().sign(payload_b64.encode("ascii"))
    return f"{VERSION}.{payload_b64}.{_b64e(sig)}"
