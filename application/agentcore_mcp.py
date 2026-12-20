"""IAM (SigV4) access from ECS to MCP servers hosted on AgentCore Runtime.

The ECS task role allows ``InvokeAgentRuntime`` on configured runtimes
(``use_vault*``, ``korea_weather*``, ``last30days*``, ``youtube_advisor*``, …) and ``ListAgentRuntimes``,
so the runtime ARN can be discovered by name when it is not configured.
"""

from __future__ import annotations

import logging
import os
import threading
from typing import Any

import httpx2

logger = logging.getLogger("agentcore_mcp")

VAULT_RUNTIME_NAMES = ("use_vault",)
KOREA_WEATHER_RUNTIME_NAMES = ("korea_weather",)
LAST30DAYS_RUNTIME_NAMES = ("last30days",)
YOUTUBE_ADVISOR_RUNTIME_NAMES = ("youtube_advisor",)
_lock = threading.Lock()
_resolved: dict[str, tuple[str, str]] = {}  # key -> (url, region)


class SigV4Auth(httpx2.Auth):
    """Sign every request with the task role credentials (re-read per request)."""

    def __init__(self, region: str, service: str = "bedrock-agentcore"):
        self.region = region
        self.service = service

    def auth_flow(self, request: httpx2.Request):
        import boto3
        from botocore.auth import SigV4Auth as _Sign
        from botocore.awsrequest import AWSRequest

        credentials = boto3.Session().get_credentials().get_frozen_credentials()
        aws_request = AWSRequest(
            method=request.method,
            url=str(request.url),
            data=request.content,
            headers=dict(request.headers),
        )
        _Sign(credentials, self.service, self.region).add_auth(aws_request)
        for key, value in aws_request.prepare().headers.items():
            request.headers[key] = value
        yield request


VAULT_TOKEN_HEADER = "X-Amzn-Bedrock-AgentCore-Runtime-Custom-Vault-Token"


class VaultTokenHeaderAuth(httpx2.Auth):
    """Attach the per-user VaultUser token, then let SigV4 sign the final request.

    MCP App iframe calls (fullscreen vault_read, and the rest of the viewer)
    go through ECS, not the agent runtime. use-vault only accepts that token,
    so the proxy has to mint and forward it on every request.
    """

    def __init__(self, token: str, inner: httpx2.Auth):
        self.token = (token or "").strip()
        self.inner = inner

    def auth_flow(self, request: httpx2.Request):
        if not self.token:
            raise RuntimeError("vault token is required for use-vault MCP")
        request.headers[VAULT_TOKEN_HEADER] = self.token
        flow = self.inner.auth_flow(request)
        try:
            req = next(flow)
            while True:
                response = yield req
                req = flow.send(response)
        except StopIteration:
            return


def _config() -> dict[str, Any]:
    try:
        from application import utils

        return utils.load_config() or {}
    except Exception:  # pragma: no cover - config is optional here
        return {}


def _runtime_url(arn: str, region: str) -> str:
    encoded = arn.replace(":", "%3A").replace("/", "%2F")
    return f"https://bedrock-agentcore.{region}.amazonaws.com/runtimes/{encoded}/invocations?qualifier=DEFAULT"


def _find_runtime_arn(region: str, names: tuple[str, ...]) -> str | None:
    import boto3

    client = boto3.client("bedrock-agentcore-control", region_name=region)
    token = None
    while True:
        kwargs: dict[str, Any] = {"maxResults": 100}
        if token:
            kwargs["nextToken"] = token
        page = client.list_agent_runtimes(**kwargs)
        for item in page.get("agentRuntimes", []):
            name = item.get("agentRuntimeName", "")
            if any(name == n or name.startswith(n) for n in names):
                return item.get("agentRuntimeArn")
        token = page.get("nextToken")
        if not token:
            return None


def _endpoint(
    key: str,
    *,
    url_keys: tuple[str, ...],
    arn_keys: tuple[str, ...],
    region_keys: tuple[str, ...],
    runtime_names: tuple[str, ...],
    missing_hint: str,
) -> tuple[str, str]:
    with _lock:
        if key in _resolved:
            return _resolved[key]
    cfg = _config()
    region = "us-west-2"
    for rk in region_keys:
        value = (cfg.get(rk) or os.environ.get(rk) or "").strip()
        if value:
            region = value
            break
    else:
        region = (
            cfg.get("region") or os.environ.get("AWS_REGION") or "us-west-2"
        )

    url = ""
    for uk in url_keys:
        url = (cfg.get(uk) or os.environ.get(uk) or "").strip()
        if url:
            break
    if not url:
        arn = ""
        for ak in arn_keys:
            arn = (cfg.get(ak) or os.environ.get(ak) or "").strip()
            if arn:
                break
        if not arn:
            arn = _find_runtime_arn(region, runtime_names) or ""
            if arn:
                logger.info("Discovered %s runtime: %s", key, arn)
        if not arn:
            raise ValueError(missing_hint)
        url = _runtime_url(arn, region)
    with _lock:
        _resolved[key] = (url, region)
    return url, region


def use_vault_endpoint() -> tuple[str, str]:
    """``(streamable-http URL, region)`` of the use-vault MCP runtime (cached)."""
    return _endpoint(
        "use-vault",
        url_keys=("use_vault_mcp_url", "USE_VAULT_MCP_URL"),
        arn_keys=("use_vault_mcp_runtime_arn", "USE_VAULT_MCP_RUNTIME_ARN"),
        region_keys=("use_vault_mcp_region",),
        runtime_names=VAULT_RUNTIME_NAMES,
        missing_hint="use-vault MCP runtime was not found (set use_vault_mcp_runtime_arn)",
    )


def korea_weather_endpoint() -> tuple[str, str]:
    """``(streamable-http URL, region)`` of the korea-weather MCP runtime (cached)."""
    return _endpoint(
        "korea-weather",
        url_keys=("korea_weather_mcp_url", "KOREA_WEATHER_MCP_URL"),
        arn_keys=("korea_weather_mcp_runtime_arn", "KOREA_WEATHER_MCP_RUNTIME_ARN"),
        region_keys=("korea_weather_mcp_region",),
        runtime_names=KOREA_WEATHER_RUNTIME_NAMES,
        missing_hint=(
            "korea-weather MCP runtime was not found "
            "(set korea_weather_mcp_runtime_arn)"
        ),
    )


def last30days_endpoint() -> tuple[str, str]:
    """``(streamable-http URL, region)`` of the last30days MCP runtime (cached)."""
    return _endpoint(
        "last30days",
        url_keys=("last30days_mcp_url", "LAST30DAYS_MCP_URL"),
        arn_keys=("last30days_mcp_runtime_arn", "LAST30DAYS_MCP_RUNTIME_ARN"),
        region_keys=("last30days_mcp_region",),
        runtime_names=LAST30DAYS_RUNTIME_NAMES,
        missing_hint=(
            "last30days MCP runtime was not found "
            "(set last30days_mcp_runtime_arn)"
        ),
    )


def youtube_advisor_endpoint() -> tuple[str, str]:
    """``(streamable-http URL, region)`` of the youtube-advisor MCP runtime (cached)."""
    return _endpoint(
        "youtube-advisor",
        url_keys=("youtube_advisor_mcp_url", "YOUTUBE_ADVISOR_MCP_URL"),
        arn_keys=("youtube_advisor_mcp_runtime_arn", "YOUTUBE_ADVISOR_MCP_RUNTIME_ARN"),
        region_keys=("youtube_advisor_mcp_region",),
        runtime_names=YOUTUBE_ADVISOR_RUNTIME_NAMES,
        missing_hint=(
            "youtube-advisor MCP runtime was not found "
            "(set youtube_advisor_mcp_runtime_arn)"
        ),
    )
