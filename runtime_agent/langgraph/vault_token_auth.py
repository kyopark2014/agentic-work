"""httpx2 Auth that forwards the per-user ob-note vault token to MCP servers.

The ECS app mints the token (Ed25519, ``application/runtime_identity.py``) and
hands it to the runtime in the invoke payload (``vault_token``). The runtime
never holds a signing key: it only forwards the token in a custom header that
the use-vault / search-note AgentCore runtimes allow-list, and ob-note verifies
it with the public key. The header is read on every request so a new turn's
token applies without rebuilding the agent.
"""

from __future__ import annotations

import contextvars
import os

import httpx2

HEADER_NAME = "X-Amzn-Bedrock-AgentCore-Runtime-Custom-Vault-Token"
_vault_token: contextvars.ContextVar[str] = contextvars.ContextVar(
    "vault_user_token", default=""
)


def set_vault_token(token: str | None) -> None:
    """Per-request (ContextVar): concurrent users never see each other's token."""
    _vault_token.set((token or "").strip())


def get_vault_token() -> str:
    return _vault_token.get() or (os.environ.get("VAULT_USER_TOKEN") or "").strip()


class VaultTokenAuth(httpx2.Auth):
    """Compose with SigV4: add the header first, SigV4 then signs the final request."""

    def __init__(self, inner: httpx2.Auth | None = None):
        self.inner = inner

    def auth_flow(self, request: httpx2.Request):
        token = get_vault_token()
        if token:
            request.headers[HEADER_NAME] = token
        else:
            request.headers.pop(HEADER_NAME, None)
        if self.inner is None:
            yield request
            return
        flow = self.inner.auth_flow(request)
        try:
            req = next(flow)
            while True:
                response = yield req
                req = flow.send(response)
        except StopIteration:
            return
