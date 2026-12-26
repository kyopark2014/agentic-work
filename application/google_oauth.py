"""Server-side Google OAuth 2.0 (authorization code + PKCE) with refresh tokens.

The browser-only GSI token client yields a ~1h access token that nothing can renew.
This module runs the authorization-code flow on the server instead, so a refresh
token is stored and access tokens are renewed transparently (``get_access_token``).

It is shared by the Gmail and Drive MCP integrations. Each is described by a
:class:`GoogleProvider` (name, scopes, token provider key). Tokens live in the DynamoDB
table of ``oauth_token_store``; the AgentCore Runtime only ever sees the short-lived
access token via the invoke payload (it can read neither the table nor the secret).

The OAuth client (id + secret) comes from Secrets Manager ``{project}/google-oauth-client``
(or the ``GOOGLE_OAUTH_CLIENT_ID`` / ``GOOGLE_OAUTH_CLIENT_SECRET`` env for local runs).
When the secret is unreadable the flow reports itself as unavailable and callers keep
using the browser token path, so a missing secret never breaks an existing connection.
"""

from __future__ import annotations

import base64
import hashlib
import json
import logging
import os
import secrets
import threading
import time
import urllib.error
import urllib.parse
import urllib.request
from dataclasses import dataclass
from datetime import datetime, timezone
from typing import Any, Optional

logger = logging.getLogger("google_oauth")

try:
    from application import oauth_token_store
except ImportError:  # pragma: no cover
    import oauth_token_store  # type: ignore

AUTH_ENDPOINT = "https://accounts.google.com/o/oauth2/v2/auth"
TOKEN_ENDPOINT = "https://oauth2.googleapis.com/token"
# Renew well before expiry: a single agent run can take minutes, and the token is
# fixed for the whole run (the runtime cannot refresh it). 10 minutes of headroom
# means a run that starts now will not hit an expired token halfway through.
EXPIRY_SKEW_SECONDS = 600
PENDING_TTL_SECONDS = 600
HTTP_TIMEOUT = 20
# Always ask for the email scope so the callback can prove whose mailbox this is.
IDENTITY_SCOPES = ("openid", "email")


@dataclass(frozen=True)
class GoogleProvider:
    name: str  # token-store provider key, e.g. "google_gmail"
    label: str  # for logs / messages
    scopes: tuple[str, ...]
    selected_names: frozenset[str]


class GoogleOAuthUnavailable(RuntimeError):
    """The OAuth client id/secret could not be loaded (flow cannot run)."""


def _now() -> float:
    return time.time()


def _b64url(raw: bytes) -> str:
    return base64.urlsafe_b64encode(raw).decode("ascii").rstrip("=")


def _form(**fields: str) -> bytes:
    return urllib.parse.urlencode(fields).encode("utf-8")


def _utils():
    try:
        from application import utils
    except ImportError:
        import utils  # type: ignore
    return utils


# ------------------------------------------------------------------ OAuth client
_client_lock = threading.Lock()
_client_cache: tuple[float, dict[str, str]] | None = None
_CLIENT_CACHE_TTL = 300


def _project_name() -> str:
    try:
        name = (_utils().load_config().get("projectName") or "").strip()
        if name:
            return name
    except Exception:
        pass
    return (os.environ.get("TASK_DB_PROJECT") or "agentic-work").strip() or "agentic-work"


def _load_client() -> dict[str, str] | None:
    env_id = (os.environ.get("GOOGLE_OAUTH_CLIENT_ID") or "").strip()
    env_secret = (os.environ.get("GOOGLE_OAUTH_CLIENT_SECRET") or "").strip()
    if env_id and env_secret:
        return {"client_id": env_id, "client_secret": env_secret}
    try:
        import boto3

        region = (
            os.environ.get("AWS_REGION") or os.environ.get("AWS_DEFAULT_REGION") or "us-west-2"
        )
        raw = boto3.client("secretsmanager", region_name=region).get_secret_value(
            SecretId=f"{_project_name()}/google-oauth-client"
        ).get("SecretString")
        data = json.loads(raw or "{}")
        cid = (data.get("client_id") or "").strip()
        secret = (data.get("client_secret") or "").strip()
        if cid and secret:
            return {"client_id": cid, "client_secret": secret}
    except Exception as e:
        # Never log the secret; the exception text names the missing permission/secret.
        logger.warning("Google OAuth client secret not available: %s", type(e).__name__)
    return None


def get_client() -> dict[str, str] | None:
    """Return ``{client_id, client_secret}`` or None when not configured/readable."""
    global _client_cache
    with _client_lock:
        if _client_cache and _now() - _client_cache[0] < _CLIENT_CACHE_TTL:
            return _client_cache[1] or None
        client = _load_client()
        # Cache failures briefly too, so a missing secret does not hit AWS per request.
        _client_cache = (_now(), client or {})
        return client


def is_available() -> bool:
    return get_client() is not None


def _http_json(url: str, data: bytes) -> dict[str, Any]:
    req = urllib.request.Request(
        url,
        data=data,
        headers={"Content-Type": "application/x-www-form-urlencoded"},
        method="POST",
    )
    try:
        with urllib.request.urlopen(req, timeout=HTTP_TIMEOUT) as resp:
            return json.loads(resp.read().decode("utf-8") or "{}")
    except urllib.error.HTTPError as e:
        body = e.read().decode("utf-8", "replace")[:300]
        # Google error bodies carry an error code only; never tokens or secrets.
        raise RuntimeError(f"Google token endpoint HTTP {e.code}: {body}") from e


def _id_token_email(id_token: str) -> str:
    """Email claim of an ID token received directly from Google's token endpoint."""
    try:
        payload = id_token.split(".")[1]
        payload += "=" * (-len(payload) % 4)
        claims = json.loads(base64.urlsafe_b64decode(payload))
        if claims.get("email_verified") is False:
            return ""
        return str(claims.get("email") or "").strip().lower()
    except Exception:
        return ""


# --------------------------------------------------------------------- the flow
class GoogleOAuth:
    def __init__(self, provider: GoogleProvider):
        self.p = provider

    @property
    def scope_string(self) -> str:
        return " ".join((*IDENTITY_SCOPES, *self.p.scopes))

    # ------------------------------------------------------------ storage
    def _read(self, user_id: str) -> dict[str, Any] | None:
        try:
            raw = oauth_token_store.get(user_id, self.p.name)
        except Exception as e:
            logger.warning("Failed to read %s token for %s: %s", self.p.label, user_id, e)
            return None
        if isinstance(raw, dict) and (raw.get("access_token") or "").strip():
            return raw
        return None

    def _write(self, user_id: str, data: dict[str, Any]) -> None:
        if not _utils().sanitize_user_path_segment(user_id):
            raise ValueError(f"Invalid user_id for {self.p.label} token")
        oauth_token_store.put(user_id, self.p.name, data)

    def clear_token(self, user_id: str) -> None:
        try:
            oauth_token_store.delete(user_id, self.p.name)
            logger.info("Cleared %s token for %s", self.p.label, user_id)
        except Exception as e:
            logger.warning("Failed to clear %s token for %s: %s", self.p.label, user_id, e)

    def save_access_token(
        self,
        user_id: str,
        access_token: str,
        *,
        expires_in: int | None = None,
        scope: str | None = None,
        token_type: str | None = None,
        refresh_token: str | None = None,
    ) -> None:
        token = (access_token or "").strip()
        if not token:
            raise ValueError("access_token is required")
        previous = self._read(user_id) or {}
        ttl = int(expires_in) if expires_in and int(expires_in) > 0 else 3600
        self._write(
            user_id,
            {
                "access_token": token,
                # Keep an earlier refresh token when Google does not send a new one.
                "refresh_token": (refresh_token or previous.get("refresh_token") or "").strip(),
                "expires_at": _now() + ttl,
                "expires_in": ttl,
                "scope": (scope or previous.get("scope") or self.scope_string).strip(),
                "token_type": (token_type or "Bearer").strip() or "Bearer",
                "updated_at": datetime.now(timezone.utc).isoformat(),
            },
        )
        logger.info(
            "Saved %s token for %s (expires_in=%ss, refresh=%s)",
            self.p.label,
            user_id,
            ttl,
            bool((refresh_token or previous.get("refresh_token") or "").strip()),
        )

    # -------------------------------------------------------------- start
    def start(self, user_id: str, redirect_uri: str) -> str:
        """Begin the flow; returns the Google URL the browser must open."""
        client = get_client()
        if not client:
            raise GoogleOAuthUnavailable("Google OAuth client is not configured")
        verifier = _b64url(secrets.token_bytes(48))
        challenge = _b64url(hashlib.sha256(verifier.encode("ascii")).digest())
        state = _b64url(secrets.token_bytes(24))
        oauth_token_store.put_pending(
            self.p.name,
            state,
            {
                "user_id": user_id,
                "verifier": verifier,
                "redirect_uri": redirect_uri,
                "created_at": _now(),
            },
        )
        query = urllib.parse.urlencode(
            {
                "response_type": "code",
                "client_id": client["client_id"],
                "redirect_uri": redirect_uri,
                "scope": self.scope_string,
                "state": state,
                "code_challenge": challenge,
                "code_challenge_method": "S256",
                # offline + consent => Google returns a refresh token every time.
                "access_type": "offline",
                "prompt": "consent",
                "include_granted_scopes": "true",
                # Hint the signed-in account; the callback still enforces it.
                "login_hint": user_id if "@" in user_id else "",
            }
        )
        return f"{AUTH_ENDPOINT}?{query}"

    # ------------------------------------------------------------- finish
    def finish(self, state: str, code: str) -> str:
        """Exchange the code, store tokens, return the user_id they belong to.

        The connected Google account must be the signed-in user's own account, the same
        rule the browser path enforces, so nobody can attach another user's mailbox.
        """
        if not state or not code:
            raise ValueError("state and code are required")
        pending = oauth_token_store.pop_pending(self.p.name, state)  # single use
        if not pending:
            raise ValueError("Unknown or expired OAuth state")
        if _now() - float(pending.get("created_at", 0)) > PENDING_TTL_SECONDS:
            raise ValueError("OAuth state expired")
        client = get_client()
        if not client:
            raise GoogleOAuthUnavailable("Google OAuth client is not configured")

        token = _http_json(
            TOKEN_ENDPOINT,
            _form(
                grant_type="authorization_code",
                code=code,
                redirect_uri=pending["redirect_uri"],
                client_id=client["client_id"],
                client_secret=client["client_secret"],
                code_verifier=pending["verifier"],
            ),
        )
        user_id = str(pending["user_id"])
        if "@" in user_id:
            email = _id_token_email(token.get("id_token") or "")
            if email != user_id.strip().lower():
                logger.warning(
                    "%s connect rejected: account %s != signed-in user %s",
                    self.p.label,
                    email or "<unknown>",
                    user_id,
                )
                raise ValueError("로그인한 계정과 같은 Google 계정으로 연결하세요.")
        self.save_access_token(
            user_id,
            token.get("access_token") or "",
            expires_in=token.get("expires_in"),
            scope=token.get("scope"),
            token_type=token.get("token_type"),
            refresh_token=token.get("refresh_token"),
        )
        return user_id

    # ------------------------------------------------------------ read side
    @staticmethod
    def is_token_fresh(record: dict[str, Any] | None, *, skew: int = EXPIRY_SKEW_SECONDS) -> bool:
        if not record or not (record.get("access_token") or "").strip():
            return False
        try:
            exp = float(record.get("expires_at"))
        except (TypeError, ValueError):
            return False
        return exp > (_now() + max(0, skew))

    def _refresh(self, user_id: str, record: dict[str, Any]) -> dict[str, Any] | None:
        refresh = (record.get("refresh_token") or "").strip()
        client = get_client()
        if not refresh or not client:
            return None
        try:
            token = _http_json(
                TOKEN_ENDPOINT,
                _form(
                    grant_type="refresh_token",
                    refresh_token=refresh,
                    client_id=client["client_id"],
                    client_secret=client["client_secret"],
                ),
            )
            self.save_access_token(
                user_id,
                token.get("access_token") or "",
                expires_in=token.get("expires_in"),
                scope=token.get("scope"),
                token_type=token.get("token_type"),
                refresh_token=token.get("refresh_token"),
            )
            return self._read(user_id)
        except Exception as e:
            # invalid_grant means the user revoked access or the refresh token expired.
            logger.warning("%s token refresh failed for %s: %s", self.p.label, user_id, e)
            return None

    def get_access_token(
        self, user_id: str | None, *, allow_expired: bool = False
    ) -> Optional[str]:
        """Return a usable access token, refreshing it when it is near expiry."""
        if not user_id or not str(user_id).strip():
            return None
        uid = str(user_id).strip()
        record = self._read(uid)
        if not record:
            return None
        if not self.is_token_fresh(record):
            refreshed = self._refresh(uid, record)
            if refreshed:
                record = refreshed
            elif not allow_expired:
                return None
        return (record.get("access_token") or "").strip() or None

    def status_for_user(self, user_id: str | None) -> dict[str, Any]:
        base = {
            "connected": False,
            "fresh": False,
            "expires_at": None,
            "scope": None,
            "scopes": list(self.p.scopes),
            "refreshable": False,
            "server_oauth": is_available(),
        }
        if not user_id or not str(user_id).strip():
            return base
        record = self._read(str(user_id).strip())
        if not record:
            return base
        try:
            exp = float(record.get("expires_at")) if record.get("expires_at") is not None else None
        except (TypeError, ValueError):
            exp = None
        refreshable = bool((record.get("refresh_token") or "").strip()) and is_available()
        return {
            **base,
            "connected": True,
            # A refreshable token is renewed transparently on use, so report it fresh.
            "fresh": self.is_token_fresh(record) or refreshable,
            "expires_at": exp,
            "scope": record.get("scope"),
            "refreshable": refreshable,
            "updated_at": record.get("updated_at"),
        }

    def mcp_selected(self, mcp_servers: list | None) -> bool:
        if not mcp_servers:
            return False
        names = {str(s).strip().lower() for s in mcp_servers if str(s).strip()}
        return bool(names & self.p.selected_names)
