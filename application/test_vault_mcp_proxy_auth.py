"""MCP App proxy must forward a VaultUser token to use-vault."""

import httpx2

from application.agentcore_mcp import VAULT_TOKEN_HEADER, VaultTokenHeaderAuth


class _CaptureAuth(httpx2.Auth):
    def __init__(self):
        self.seen = None

    def auth_flow(self, request: httpx2.Request):
        self.seen = request.headers.get(VAULT_TOKEN_HEADER)
        yield request


def test_vault_token_header_is_attached_before_inner_auth():
    inner = _CaptureAuth()
    auth = VaultTokenHeaderAuth("v1.payload.sig", inner)
    request = httpx2.Request("POST", "https://example.test/mcp")
    flow = auth.auth_flow(request)
    signed = next(flow)
    assert signed.headers[VAULT_TOKEN_HEADER] == "v1.payload.sig"
    assert inner.seen == "v1.payload.sig"


def test_empty_vault_token_is_rejected():
    auth = VaultTokenHeaderAuth("  ", _CaptureAuth())
    request = httpx2.Request("POST", "https://example.test/mcp")
    try:
        next(auth.auth_flow(request))
    except RuntimeError as exc:
        assert "vault token" in str(exc)
    else:
        raise AssertionError("empty vault token must fail closed")
