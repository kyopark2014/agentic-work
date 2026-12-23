"""MCP App proxy must authenticate to use-vault with the user's Cognito JWT."""

import httpx2
import pytest

from application.agentcore_mcp import BearerAuth


def test_bearer_header_is_attached():
    request = httpx2.Request("POST", "https://example.test/mcp")
    signed = next(BearerAuth("tok.en.value").auth_flow(request))
    assert signed.headers["Authorization"] == "Bearer tok.en.value"


def test_empty_token_fails_closed():
    request = httpx2.Request("POST", "https://example.test/mcp")
    with pytest.raises(RuntimeError):
        next(BearerAuth("  ").auth_flow(request))
