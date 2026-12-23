"""httpx2 Auth for use-vault (AgentCore Runtime with CUSTOM_JWT inbound auth).

ECS refreshes the user's agentic-work Cognito access token and passes it in the
invoke payload (``cognito_jwt``). The runtime only forwards it as
``Authorization: Bearer``; it cannot mint one. AgentCore validates the token
(issuer, signature, expiry, client) before use-vault sees the request.
"""

from __future__ import annotations

import contextvars
import os

import httpx2

_cognito_jwt: contextvars.ContextVar[str] = contextvars.ContextVar(
    "cognito_jwt", default=""
)


def set_cognito_jwt(token: str | None) -> None:
    """Per-request (ContextVar): concurrent users never see each other's token."""
    _cognito_jwt.set((token or "").strip())


def get_cognito_jwt() -> str:
    return _cognito_jwt.get() or (os.environ.get("COGNITO_USER_JWT") or "").strip()


class CognitoJwtAuth(httpx2.Auth):
    def auth_flow(self, request: httpx2.Request):
        token = get_cognito_jwt()
        if token:
            request.headers["Authorization"] = f"Bearer {token}"
        else:
            request.headers.pop("Authorization", None)
        yield request
