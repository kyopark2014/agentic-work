import json
import logging
import sys
import utils
import os
import shutil
import boto3

logging.basicConfig(
    level=logging.INFO,  # Default to INFO level
    format='%(filename)s:%(lineno)d | %(message)s',
    handlers=[
        logging.StreamHandler(sys.stderr)
    ]
)
logger = logging.getLogger("mcp-config")

script_dir = os.path.dirname(os.path.abspath(__file__))
config_path = os.path.join(script_dir, "config.json")

config = utils.load_config()

region = config["region"] if "region" in config else "us-west-2"
projectName = config["projectName"] if "projectName" in config else "mcp"
workingDir = os.path.dirname(os.path.abspath(__file__))
# 상위 디렉토리의 contents 폴더 경로 추가
parent_dir = os.path.dirname(workingDir)
contents_dir = os.path.join(parent_dir, "contents")
# agentic-work/MCP/agentic-work-context (Skills over MCP for AWS Context)
_agentic_work_root = os.path.dirname(parent_dir)
aws_context_dir = os.path.join(_agentic_work_root, "MCP", "agentic-work-context")
aws_context_server = os.path.join(
    aws_context_dir, "mcp_server_agentic_work_context.py"
)
aws_context_local_config = os.path.join(aws_context_dir, "config.json")
_aws_context_config = os.path.join(_agentic_work_root, "aws_context_config.json")
logger.info(f"workingDir: {workingDir}")
logger.info(f"contents_dir: {contents_dir}")
logger.info(f"aws_context_dir: {aws_context_dir}")

# AgentCore forwards this header to the last30days MCP container.
LAST30DAYS_SCRAPECREATORS_HEADER = (
    "X-Amzn-Bedrock-AgentCore-Runtime-Custom-Scrapecreators-Api-Key"
)


def last30days_mcp_headers() -> dict[str, str]:
    """Forward host-loaded SCRAPECREATORS_API_KEY to the last30days MCP runtime."""
    key = (os.environ.get("SCRAPECREATORS_API_KEY") or "").strip()
    if not key:
        logger.info("last30days MCP: SCRAPECREATORS_API_KEY is not set on host")
        return {}
    logger.info("last30days MCP: forwarding host SCRAPECREATORS_API_KEY")
    return {LAST30DAYS_SCRAPECREATORS_HEADER: key}


def _resolve_aws_context_config_path() -> str | None:
    """Prefer a real Agent Context config.json for local stdio agentic-work-context."""
    env = (os.environ.get("AWS_CONTEXT_CONFIG") or "").strip()
    if env and os.path.isfile(env):
        return env
    for candidate in (
        aws_context_local_config,
        _aws_context_config,
        os.path.join(_agentic_work_root, "application", "config.json"),
        os.path.join(workingDir, "config.json"),
    ):
        if candidate and os.path.isfile(candidate):
            # langgraph/config.json alone is not enough without agent_context_id
            try:
                with open(candidate, encoding="utf-8") as f:
                    data = json.load(f)
                if data.get("agent_context_id"):
                    return candidate
            except Exception:
                continue
    return None

def get_agentcore_gateway_mcp_url(gateway_name: str, gateway_region: str) -> str | None:
    # Prefer URL already written by the root installer (avoids ListGateways on every request).
    configured_url = (
        config.get("agentcore_websearch_gateway_url")
        or os.environ.get("agentcore_websearch_gateway_url")
        or ""
    ).strip()
    if gateway_name == "agent-gateway" and configured_url:
        logger.info(f"Using configured AgentCore gateway URL for {gateway_name}")
        return configured_url.rstrip("/")

    client = boto3.client("bedrock-agentcore-control", region_name=gateway_region)
    try:
        response = client.list_gateways()
        for item in response.get("items", []):
            if item.get("name") != gateway_name:
                continue

            gateway_id = item["gatewayId"]
            gateway = client.get_gateway(gatewayIdentifier=gateway_id)
            return gateway["gatewayUrl"].rstrip("/")
    except Exception as e:
        logger.error(f"Error resolving AgentCore gateway URL for {gateway_name}: {e}")

    return None


_VAULT_RUNTIME_NAMES = ("use_vault",)
_SEARCH_NOTE_RUNTIME_NAMES = ("search_note",)
_AWS_CONTEXT_RUNTIME_NAMES = ("agentic_work_context",)
_KOREA_WEATHER_RUNTIME_NAMES = ("korea_weather",)
_LAST30DAYS_RUNTIME_NAMES = ("last30days",)
_YOUTUBE_ADVISOR_RUNTIME_NAMES = ("youtube_advisor",)
_TAVILY_SEARCH_RUNTIME_NAMES = ("tavily_search",)
_LOCAL_PROXY_RUNTIME_NAMES = ("local_proxy",)


# (region, names) -> ARN. Only successful lookups are cached, so a transient
# ListAgentRuntimes failure or a not-yet-deployed runtime is retried next request.
# Runtime ARNs do not change for the life of a deployed runtime process.
_RUNTIME_ARN_CACHE: dict[tuple[str, tuple[str, ...]], str] = {}


def _find_agent_runtime_arn(vault_region: str, names: tuple[str, ...]) -> str | None:
    """Discover an AgentCore Runtime ARN by exact name or name prefix (cached)."""
    cache_key = (vault_region, tuple(names))
    cached = _RUNTIME_ARN_CACHE.get(cache_key)
    if cached:
        return cached
    try:
        client = boto3.client("bedrock-agentcore-control", region_name=vault_region)
        token = None
        while True:
            kwargs: dict = {"maxResults": 100}
            if token:
                kwargs["nextToken"] = token
            page = client.list_agent_runtimes(**kwargs)
            for item in page.get("agentRuntimes", []):
                name = item.get("agentRuntimeName", "")
                if any(name == n or name.startswith(n) for n in names):
                    arn = (item.get("agentRuntimeArn") or "").strip()
                    if arn:
                        _RUNTIME_ARN_CACHE[cache_key] = arn
                        return arn
            token = page.get("nextToken")
            if not token:
                return None
    except Exception as e:
        logger.error(f"Error discovering AgentCore runtime {names}: {e}")
        return None


def _find_use_vault_runtime_arn(vault_region: str) -> str | None:
    """Discover the ob-note use-vault AgentCore Runtime ARN by name prefix."""
    return _find_agent_runtime_arn(vault_region, _VAULT_RUNTIME_NAMES)


def _find_search_note_runtime_arn(vault_region: str) -> str | None:
    """Discover the ob-note search-note AgentCore Runtime ARN by name prefix."""
    return _find_agent_runtime_arn(vault_region, _SEARCH_NOTE_RUNTIME_NAMES)


def _find_aws_context_runtime_arn(vault_region: str) -> str | None:
    """Discover the agentic-work-context AgentCore Runtime ARN by name prefix."""
    return _find_agent_runtime_arn(vault_region, _AWS_CONTEXT_RUNTIME_NAMES)


def _runtime_mcp_url_from_arn(arn: str, vault_region: str) -> str:
    encoded = arn.replace(":", "%3A").replace("/", "%2F")
    return (
        f"https://bedrock-agentcore.{vault_region}.amazonaws.com/runtimes/"
        f"{encoded}/invocations?qualifier=DEFAULT"
    )


def get_use_vault_mcp_url() -> str | None:
    """Streamable-HTTP URL for ob-note use-vault AgentCore Runtime MCP (IAM SigV4).

    Resolution order: config/env URL → config/env ARN → ListAgentRuntimes discovery
    (same fallback as application/agentcore_mcp.py for ECS MCP Apps).
    """
    configured = (
        config.get("use_vault_mcp_url")
        or os.environ.get("use_vault_mcp_url")
        or os.environ.get("USE_VAULT_MCP_URL")
        or ""
    ).strip()
    if configured:
        return configured

    r = (
        config.get("use_vault_mcp_region")
        or config.get("region")
        or region
        or "us-west-2"
    )
    arn = (
        config.get("use_vault_mcp_runtime_arn")
        or os.environ.get("use_vault_mcp_runtime_arn")
        or os.environ.get("USE_VAULT_MCP_RUNTIME_ARN")
        or ""
    ).strip()
    if not arn:
        arn = _find_use_vault_runtime_arn(r) or ""
        if arn:
            logger.info(f"Discovered use-vault runtime: {arn}")
            # Keep process-local config in sync so later loads skip ListAgentRuntimes.
            config["use_vault_mcp_runtime_arn"] = arn
            config["use_vault_mcp_region"] = r
    if not arn:
        return None
    return _runtime_mcp_url_from_arn(arn, r)


def get_search_note_mcp_url() -> str | None:
    """Streamable-HTTP URL for ob-note search-note AgentCore Runtime MCP (Cognito JWT inbound)."""
    configured = (
        config.get("search_note_mcp_url")
        or os.environ.get("search_note_mcp_url")
        or os.environ.get("SEARCH_NOTE_MCP_URL")
        or ""
    ).strip()
    if configured:
        return configured

    r = (
        config.get("search_note_mcp_region")
        or config.get("use_vault_mcp_region")
        or config.get("region")
        or region
        or "us-west-2"
    )
    arn = (
        config.get("search_note_mcp_runtime_arn")
        or os.environ.get("search_note_mcp_runtime_arn")
        or os.environ.get("SEARCH_NOTE_MCP_RUNTIME_ARN")
        or ""
    ).strip()
    if not arn:
        arn = _find_search_note_runtime_arn(r) or ""
        if arn:
            logger.info(f"Discovered search-note runtime: {arn}")
            config["search_note_mcp_runtime_arn"] = arn
            config["search_note_mcp_region"] = r
    if not arn:
        return None
    return _runtime_mcp_url_from_arn(arn, r)


def get_llm_wiki_mcp_url() -> str | None:
    """Streamable-HTTP URL for llm-wiki AgentCore Runtime MCP (IAM SigV4)."""
    configured = (
        config.get("llm_wiki_mcp_url")
        or os.environ.get("llm_wiki_mcp_url")
        or os.environ.get("LLM_WIKI_MCP_URL")
        or ""
    ).strip()
    if configured:
        return configured

    r = (
        config.get("llm_wiki_mcp_region")
        or config.get("region")
        or region
        or "us-west-2"
    )
    arn = (
        config.get("llm_wiki_mcp_runtime_arn")
        or os.environ.get("llm_wiki_mcp_runtime_arn")
        or os.environ.get("LLM_WIKI_MCP_RUNTIME_ARN")
        or ""
    ).strip()
    if not arn:
        arn = _find_agent_runtime_arn(r, ("llm_wiki",)) or ""
        if arn:
            logger.info(f"Discovered llm-wiki runtime: {arn}")
            config["llm_wiki_mcp_runtime_arn"] = arn
            config["llm_wiki_mcp_region"] = r
    if arn:
        return _runtime_mcp_url_from_arn(arn, r)

    # Local development: start MCP/llm-wiki on :8012.
    if (os.environ.get("LLM_WIKI_LOCAL") or "").strip().lower() in {
        "1", "true", "yes", "on",
    } or bool(config.get("llm_wiki_local")):
        return "http://127.0.0.1:8012/mcp"
    return None


def get_knowledge_wiki_mcp_url() -> str | None:
    """Streamable-HTTP URL for knowledge-wiki MCP (AgentCore Runtime or local)."""
    configured = (
        config.get("knowledge_wiki_mcp_url")
        or os.environ.get("knowledge_wiki_mcp_url")
        or os.environ.get("KNOWLEDGE_WIKI_MCP_URL")
        or ""
    ).strip()
    if configured:
        return configured

    arn = (
        config.get("knowledge_wiki_mcp_runtime_arn")
        or os.environ.get("knowledge_wiki_mcp_runtime_arn")
        or ""
    ).strip()
    r = (
        config.get("knowledge_wiki_mcp_region")
        or config.get("region")
        or region
        or "us-west-2"
    )
    if not arn:
        arn = _find_agent_runtime_arn(r, ("knowledge_wiki",)) or ""
        if arn:
            config["knowledge_wiki_mcp_runtime_arn"] = arn
    if arn:
        return _runtime_mcp_url_from_arn(arn, r)

    # Local development: start MCP/knowledge-wiki on :8011.
    if (os.environ.get("KNOWLEDGE_WIKI_LOCAL") or "").strip().lower() in {
        "1", "true", "yes", "on",
    } or bool(config.get("knowledge_wiki_local")):
        return "http://127.0.0.1:8011/mcp"
    return None


def _mcp_cfg_value(data: dict, *keys: str) -> str:
    for key in keys:
        value = (data.get(key) or "").strip() if isinstance(data.get(key), str) else data.get(key)
        if isinstance(value, str) and value.strip():
            return value.strip()
    return ""


def get_aws_context_mcp_url() -> str | None:
    """Streamable-HTTP URL for agentic-work-context AgentCore Runtime MCP."""
    configured = (
        config.get("agentic_work_context_mcp_url")
        or config.get("aws_context_mcp_url")
        or os.environ.get("agentic_work_context_mcp_url")
        or os.environ.get("aws_context_mcp_url")
        or os.environ.get("AWS_CONTEXT_MCP_URL")
        or ""
    ).strip()
    if configured:
        return configured

    # Prefer agentic-work aws_context_config.json
    for aws_ctx_cfg in (
        _aws_context_config,
        os.path.join(_agentic_work_root, "aws_context_config.json"),
    ):
        if not aws_ctx_cfg or not os.path.isfile(aws_ctx_cfg):
            continue
        try:
            with open(aws_ctx_cfg, encoding="utf-8") as f:
                data = json.load(f)
            url = _mcp_cfg_value(
                data,
                "agentic_work_context_mcp_url",
                "aws_context_mcp_url",
                "mcp_url",
            )
            if url:
                return url
            arn = _mcp_cfg_value(
                data,
                "agentic_work_context_mcp_runtime_arn",
                "aws_context_mcp_runtime_arn",
            )
            r = (
                data.get("agentic_work_context_mcp_region")
                or data.get("aws_context_mcp_region")
                or data.get("region")
                or region
            )
            if arn:
                return _runtime_mcp_url_from_arn(arn, r or "us-west-2")
        except Exception as e:
            logger.warning(
                "Failed reading aws_context_config for agentic-work-context: %s", e
            )

    r = (
        config.get("agentic_work_context_mcp_region")
        or config.get("aws_context_mcp_region")
        or config.get("region")
        or region
        or "us-west-2"
    )
    arn = (
        config.get("agentic_work_context_mcp_runtime_arn")
        or config.get("aws_context_mcp_runtime_arn")
        or os.environ.get("agentic_work_context_mcp_runtime_arn")
        or os.environ.get("aws_context_mcp_runtime_arn")
        or os.environ.get("AWS_CONTEXT_MCP_RUNTIME_ARN")
        or ""
    ).strip()
    if not arn:
        arn = _find_aws_context_runtime_arn(r) or ""
        if arn:
            logger.info(f"Discovered agentic-work-context runtime: {arn}")
            config["agentic_work_context_mcp_runtime_arn"] = arn
            config["agentic_work_context_mcp_region"] = r
    if not arn:
        return None
    return _runtime_mcp_url_from_arn(arn, r)



def get_korea_weather_mcp_url() -> str | None:
    """Streamable-HTTP URL for korea-weather AgentCore Runtime MCP (IAM SigV4).

    Resolution order: config/env URL → config/env ARN → ListAgentRuntimes discovery
    (agent-runtime/runtime_mcp/iam_auth/korea-weather).
    """
    configured = (
        config.get("korea_weather_mcp_url")
        or os.environ.get("korea_weather_mcp_url")
        or os.environ.get("KOREA_WEATHER_MCP_URL")
        or ""
    ).strip()
    if configured:
        return configured

    r = (
        config.get("korea_weather_mcp_region")
        or config.get("region")
        or region
        or "us-west-2"
    )
    arn = (
        config.get("korea_weather_mcp_runtime_arn")
        or os.environ.get("korea_weather_mcp_runtime_arn")
        or os.environ.get("KOREA_WEATHER_MCP_RUNTIME_ARN")
        or ""
    ).strip()
    if not arn:
        arn = _find_korea_weather_runtime_arn(r) or ""
        if arn:
            logger.info(f"Discovered korea-weather runtime: {arn}")
            config["korea_weather_mcp_runtime_arn"] = arn
            config["korea_weather_mcp_region"] = r
    if not arn:
        return None
    return _runtime_mcp_url_from_arn(arn, r)


def _find_last30days_runtime_arn(mcp_region: str) -> str | None:
    """Discover the last30days AgentCore Runtime ARN by name prefix."""
    return _find_agent_runtime_arn(mcp_region, _LAST30DAYS_RUNTIME_NAMES)


def get_last30days_mcp_url() -> str | None:
    """Streamable-HTTP URL for last30days AgentCore Runtime MCP (IAM SigV4).

    Resolution order: config/env URL → config/env ARN → ListAgentRuntimes discovery
    (agent-runtime/runtime_mcp/iam_auth/last30days).
    """
    configured = (
        config.get("last30days_mcp_url")
        or os.environ.get("last30days_mcp_url")
        or os.environ.get("LAST30DAYS_MCP_URL")
        or ""
    ).strip()
    if configured:
        return configured

    r = (
        config.get("last30days_mcp_region")
        or config.get("region")
        or region
        or "us-west-2"
    )
    arn = (
        config.get("last30days_mcp_runtime_arn")
        or os.environ.get("last30days_mcp_runtime_arn")
        or os.environ.get("LAST30DAYS_MCP_RUNTIME_ARN")
        or ""
    ).strip()
    if not arn:
        arn = _find_last30days_runtime_arn(r) or ""
        if arn:
            logger.info(f"Discovered last30days runtime: {arn}")
            config["last30days_mcp_runtime_arn"] = arn
            config["last30days_mcp_region"] = r
    if not arn:
        return None
    return _runtime_mcp_url_from_arn(arn, r)


def _find_youtube_advisor_runtime_arn(mcp_region: str) -> str | None:
    """Discover the youtube-advisor AgentCore Runtime ARN by name prefix."""
    return _find_agent_runtime_arn(mcp_region, _YOUTUBE_ADVISOR_RUNTIME_NAMES)


def get_youtube_advisor_mcp_url() -> str | None:
    """Streamable-HTTP URL for youtube-advisor AgentCore Runtime MCP (IAM SigV4).

    Resolution order: config/env URL → config/env ARN → ListAgentRuntimes discovery
    (agent-runtime/runtime_mcp/iam_auth/youtube-advisor).
    """
    configured = (
        config.get("youtube_advisor_mcp_url")
        or os.environ.get("youtube_advisor_mcp_url")
        or os.environ.get("YOUTUBE_ADVISOR_MCP_URL")
        or ""
    ).strip()
    if configured:
        return configured

    r = (
        config.get("youtube_advisor_mcp_region")
        or config.get("region")
        or region
        or "us-west-2"
    )
    arn = (
        config.get("youtube_advisor_mcp_runtime_arn")
        or os.environ.get("youtube_advisor_mcp_runtime_arn")
        or os.environ.get("YOUTUBE_ADVISOR_MCP_RUNTIME_ARN")
        or ""
    ).strip()
    if not arn:
        arn = _find_youtube_advisor_runtime_arn(r) or ""
        if arn:
            logger.info(f"Discovered youtube-advisor runtime: {arn}")
            config["youtube_advisor_mcp_runtime_arn"] = arn
            config["youtube_advisor_mcp_region"] = r
    if not arn:
        return None
    return _runtime_mcp_url_from_arn(arn, r)


def get_local_proxy_mcp_url() -> str | None:
    """Streamable-HTTP URL for local-proxy AgentCore Runtime MCP (IAM SigV4).

    Resolution order: config/env URL → config/env ARN → ListAgentRuntimes discovery
    (agent-runtime/runtime_mcp/iam_auth/local-proxy).
    """
    configured = (
        config.get("local_proxy_mcp_url")
        or os.environ.get("local_proxy_mcp_url")
        or os.environ.get("LOCAL_PROXY_MCP_URL")
        or ""
    ).strip()
    if configured:
        return configured

    r = (
        config.get("local_proxy_mcp_region")
        or config.get("region")
        or region
        or "us-west-2"
    )
    arn = (
        config.get("local_proxy_mcp_runtime_arn")
        or os.environ.get("local_proxy_mcp_runtime_arn")
        or os.environ.get("LOCAL_PROXY_MCP_RUNTIME_ARN")
        or ""
    ).strip()
    if not arn:
        arn = _find_agent_runtime_arn(r, _LOCAL_PROXY_RUNTIME_NAMES) or ""
        if arn:
            logger.info(f"Discovered local-proxy runtime: {arn}")
            config["local_proxy_mcp_runtime_arn"] = arn
            config["local_proxy_mcp_region"] = r
    if not arn:
        return None
    return _runtime_mcp_url_from_arn(arn, r)


def _find_tavily_search_runtime_arn(mcp_region: str) -> str | None:
    """Discover the tavily-search AgentCore Runtime ARN by name prefix."""
    return _find_agent_runtime_arn(mcp_region, _TAVILY_SEARCH_RUNTIME_NAMES)


def get_tavily_search_mcp_url() -> str | None:
    """Streamable-HTTP URL for tavily-search AgentCore Runtime MCP (IAM SigV4).

    Resolution order: config/env URL → config/env ARN → ListAgentRuntimes discovery
    (agent-runtime/runtime_mcp/iam_auth/tavily-search).
    """
    configured = (
        config.get("tavily_search_mcp_url")
        or os.environ.get("tavily_search_mcp_url")
        or os.environ.get("TAVILY_SEARCH_MCP_URL")
        or ""
    ).strip()
    if configured:
        return configured

    r = (
        config.get("tavily_search_mcp_region")
        or config.get("region")
        or region
        or "us-west-2"
    )
    arn = (
        config.get("tavily_search_mcp_runtime_arn")
        or os.environ.get("tavily_search_mcp_runtime_arn")
        or os.environ.get("TAVILY_SEARCH_MCP_RUNTIME_ARN")
        or ""
    ).strip()
    if not arn:
        arn = _find_tavily_search_runtime_arn(r) or ""
        if arn:
            logger.info(f"Discovered tavily-search runtime: {arn}")
            config["tavily_search_mcp_runtime_arn"] = arn
            config["tavily_search_mcp_region"] = r
    if not arn:
        return None
    return _runtime_mcp_url_from_arn(arn, r)


def load_config(mcp_type):
    if mcp_type == "aws-document":
        mcp_type = "aws_documentation"
    elif mcp_type == "trade info":
        mcp_type = "trade_info"
    
    if mcp_type in ("tavily", "tavily-search", "tavily_search"):
        # Remote AgentCore Runtime (agent-runtime/.../tavily-search). Replaces the
        # old stdio mcp_server_tavily.py child process (slow cold start).
        mcp_url = get_tavily_search_mcp_url()
        if not mcp_url:
            logger.info(
                "tavily MCP skipped: could not resolve tavily_search_mcp_url "
                "(config/env ARN/URL missing and ListAgentRuntimes discovery failed)."
            )
            return {}
        auth_region = (
            config.get("tavily_search_mcp_region")
            or config.get("region")
            or region
            or "us-west-2"
        )
        return {
            "mcpServers": {
                "tavily-search": {
                    "type": "streamable_http",
                    "url": mcp_url,
                    "auth_type": "aws_sigv4",
                    "auth_region": auth_region,
                    "auth_service": "bedrock-agentcore",
                }
            }
        }

    elif mcp_type == "aws_documentation":
        # Prefer preinstalled binary (pip / uv tool install) over uvx so
        # each agent init does not re-resolve and install 40+ packages.
        env = {"FASTMCP_LOG_LEVEL": "ERROR"}
        command = shutil.which("awslabs.aws-documentation-mcp-server")
        args: list[str] = []
        if not command:
            logger.warning(
                "awslabs.aws-documentation-mcp-server is not preinstalled; "
                "falling back to uvx (install once with: "
                "uv tool install awslabs.aws-documentation-mcp-server)"
            )
            command = "uvx"
            args = ["awslabs.aws-documentation-mcp-server"]
        return {
            "mcpServers": {
                "awslabs.aws-documentation-mcp-server": {
                    "command": command,
                    "args": args,
                    "env": env,
                }
            }
        }

    elif mcp_type == "trade_info":
        return {
            "mcpServers": {
                "trade-info": {
                    "command": "python",
                    "args": [
                        f"{workingDir}/mcp_server_trade_info.py"
                    ]
                }
            }
        }    
    
    elif mcp_type == "web_fetch":
        # Now an in-process tool set (web_fetch_tools.py), attached by chat.py when
        # "web_fetch" is selected. The old stdio mcp-server-fetch-typescript needed
        # Playwright/Chromium, which the runtime image does not ship.
        return {}

    elif mcp_type == "notion":
        return {
            "mcpServers": {
                "notionApi": {
                    "command": "npx",
                    "args": ["-y", "@notionhq/notion-mcp-server"],
                    "env": {
                        "NOTION_TOKEN": utils.notion_api_key
                    }
                }
            }
        }

    elif mcp_type == "websearch":
        gateway_region = (
            config.get("agentcore_websearch_gateway_region")
            or os.environ.get("agentcore_websearch_gateway_region")
            or "us-west-2"
        )
        gateway_url = get_agentcore_gateway_mcp_url(
            "agent-gateway", gateway_region
        )
        if not gateway_url:
            logger.info(
                "AgentCore gateway websearch MCP skipped: "
                f"agent-gateway not found in {gateway_region}."
            )
            return {}
        return {
            "mcpServers": {
                "agent-gateway": {
                    "type": "streamable_http",
                    "url": gateway_url,
                    "auth_type": "aws_sigv4",
                    "auth_region": gateway_region,
                    "auth_service": "bedrock-agentcore",
                }
            }
        }

    elif mcp_type == "use-vault":
        mcp_url = get_use_vault_mcp_url()
        if not mcp_url:
            logger.info(
                "use-vault MCP skipped: could not resolve use_vault_mcp_url "
                "(config/env ARN/URL missing and ListAgentRuntimes discovery failed)."
            )
            return {}
        auth_region = (
            config.get("use_vault_mcp_region")
            or config.get("region")
            or region
            or "us-west-2"
        )
        return {
            "mcpServers": {
                "use-vault": {
                    "type": "streamable_http",
                    "url": mcp_url,
                    # Runtime inbound auth is CUSTOM_JWT (agentic-work Cognito).
                    "auth_type": "cognito_jwt",
                }
            }
        }

    elif mcp_type == "search-note":
        mcp_url = get_search_note_mcp_url()
        if not mcp_url:
            logger.info(
                "search-note MCP skipped: could not resolve search_note_mcp_url "
                "(config/env ARN/URL missing and ListAgentRuntimes discovery failed)."
            )
            return {}
        return {
            "mcpServers": {
                "search-note": {
                    "type": "streamable_http",
                    "url": mcp_url,
                    # Runtime inbound auth is CUSTOM_JWT (agentic-work Cognito).
                    "auth_type": "cognito_jwt",
                }
            }
        }

    elif mcp_type in (
        "agentic-work-context",
        "agentic_work_context",
        "aws-context",
        "aws_context",
        "search-context",
        "search_context",
        "context",
    ):
        # Canonical name is agentic-work-context; keep old aliases for saved tasks.
        mcp_url = get_aws_context_mcp_url()
        if mcp_url:
            logger.info("Using agentic-work-context AgentCore Runtime: %s", mcp_url)
            return {
                "mcpServers": {
                    "agentic-work-context": {
                        "type": "streamable_http",
                        "url": mcp_url,
                        # Runtime inbound auth is CUSTOM_JWT (agentic-work Cognito).
                        "auth_type": "cognito_jwt",
                    }
                }
            }
        if not os.path.isfile(aws_context_server):
            logger.error(
                "agentic-work-context MCP skipped: AgentCore URL missing and local "
                "server not found at %s",
                aws_context_server,
            )
            return {}
        cfg_path = _resolve_aws_context_config_path()
        if not cfg_path:
            logger.error(
                "agentic-work-context MCP skipped: Agent Context config.json not found. "
                "Run installer.py --aws-context-only or set AWS_CONTEXT_CONFIG."
            )
            return {}
        env = {
            "AWS_CONTEXT_CONFIG": cfg_path,
            "PYTHONPATH": aws_context_dir,
            "MCP_TRANSPORT": "stdio",
        }
        existing = os.environ.get("PYTHONPATH")
        if existing:
            env["PYTHONPATH"] = f"{aws_context_dir}{os.pathsep}{existing}"
        logger.info(
            "Using local agentic-work-context stdio MCP (AgentCore not installed) cfg=%s",
            cfg_path,
        )
        return {
            "mcpServers": {
                "agentic-work-context": {
                    "command": sys.executable or "python3",
                    "args": [aws_context_server],
                    "env": env,
                }
            }
        }

    elif mcp_type in ("knowledge-wiki", "knowledge_wiki"):
        mcp_url = get_knowledge_wiki_mcp_url()
        if not mcp_url:
            logger.warning(
                "knowledge-wiki MCP skipped: deploy MCP/knowledge-wiki/installer.py "
                "or set knowledge_wiki_mcp_url / KNOWLEDGE_WIKI_LOCAL. "
                "UI selection alone does not attach tools."
            )
            return {}
        entry: dict = {"type": "streamable_http", "url": mcp_url}
        # Runtime inbound auth is CUSTOM_JWT (agentic-work Cognito); local http needs none.
        if "127.0.0.1" not in mcp_url and "localhost" not in mcp_url:
            entry["auth_type"] = "cognito_jwt"
        return {"mcpServers": {"knowledge-wiki": entry}}

    elif mcp_type == "noaa":
        return {
            "mcpServers": {
                "noaa-energy-news": {
                    "command": "python",
                    "args": [f"{workingDir}/mcp_server_noaa.py"],
                }
            }
        }

    elif mcp_type == "conversation-map":
        return {
            "mcpServers": {
                "conversation-map": {
                    "command": "python",
                    "args": [f"{workingDir}/mcp_server_conversation_map.py"],
                    "env": {
                        "PYTHONPATH": workingDir,
                        # AGENTCORE_USER_ID is injected at runtime in chat.create_agent()
                    },
                }
            }
        }


    elif mcp_type in ("wiki", "llm-wiki", "llm_wiki"):
        # LLM Wiki graph search (recall_wiki) runs as an AgentCore Runtime MCP.
        mcp_url = get_llm_wiki_mcp_url()
        if not mcp_url:
            logger.info(
                "llm-wiki MCP skipped: deploy MCP/llm-wiki/installer.py "
                "or set llm_wiki_mcp_url / LLM_WIKI_LOCAL."
            )
            return {}
        entry: dict = {"type": "streamable_http", "url": mcp_url}
        # Runtime inbound auth is CUSTOM_JWT (agentic-work Cognito); local http needs none.
        if "127.0.0.1" not in mcp_url and "localhost" not in mcp_url:
            entry["auth_type"] = "cognito_jwt"
        return {"mcpServers": {"llm-wiki": entry}}

    elif mcp_type == "pubmed":
        return {
            "mcpServers": {
                "pubmed": {
                    "command": "python",
                    "args": [
                        f"{workingDir}/mcp_server_pubmed.py"
                    ]
                }
            }
        }

    elif mcp_type == "chembl":
        return {
            "mcpServers": {
                "chembl": {
                    "command": "python",
                    "args": [
                        f"{workingDir}/mcp_server_chembl.py"
                    ]
                }
            }
        }

    elif mcp_type == "clinicaltrial":
        return {
            "mcpServers": {
                "clinicaltrial": {
                    "command": "python",
                    "args": [
                        f"{workingDir}/mcp_server_clinicaltrial.py"
                    ]
                }
            }
        }

    elif mcp_type == "arxiv-manual":
        return {
            "mcpServers": {
                "arxiv-manual": {
                    "command": "python",
                    "args": [
                        f"{workingDir}/mcp_server_arxiv.py"
                    ]
                }
            }
        }

    elif mcp_type in ("korea-weather", "weather"):
        # Remote AgentCore Runtime (agent-runtime/.../korea-weather). Legacy UI
        # name "weather" maps to the same endpoint.
        mcp_url = get_korea_weather_mcp_url()
        if not mcp_url:
            logger.info(
                "korea-weather MCP skipped: could not resolve korea_weather_mcp_url "
                "(config/env ARN/URL missing and ListAgentRuntimes discovery failed)."
            )
            return {}
        auth_region = (
            config.get("korea_weather_mcp_region")
            or config.get("region")
            or region
            or "us-west-2"
        )
        return {
            "mcpServers": {
                "korea-weather": {
                    "type": "streamable_http",
                    "url": mcp_url,
                    "auth_type": "aws_sigv4",
                    "auth_region": auth_region,
                    "auth_service": "bedrock-agentcore",
                }
            }
        }

    elif mcp_type in ("local-proxy", "local_proxy"):
        # Remote AgentCore Runtime (agent-runtime/.../local-proxy).
        mcp_url = get_local_proxy_mcp_url()
        if not mcp_url:
            logger.info(
                "local-proxy MCP skipped: could not resolve local_proxy_mcp_url "
                "(config/env ARN/URL missing and ListAgentRuntimes discovery failed)."
            )
            return {}
        auth_region = (
            config.get("local_proxy_mcp_region")
            or config.get("region")
            or region
            or "us-west-2"
        )
        return {
            "mcpServers": {
                "local-proxy": {
                    "type": "streamable_http",
                    "url": mcp_url,
                    "auth_type": "aws_sigv4",
                    "auth_region": auth_region,
                    "auth_service": "bedrock-agentcore",
                }
            }
        }

    elif mcp_type in ("youtube-advisor", "youtube_advisor"):
        # Remote AgentCore Runtime (agent-runtime/.../youtube-advisor).
        mcp_url = get_youtube_advisor_mcp_url()
        if not mcp_url:
            logger.info(
                "youtube-advisor MCP skipped: could not resolve youtube_advisor_mcp_url "
                "(config/env ARN/URL missing and ListAgentRuntimes discovery failed)."
            )
            return {}
        auth_region = (
            config.get("youtube_advisor_mcp_region")
            or config.get("region")
            or region
            or "us-west-2"
        )
        return {
            "mcpServers": {
                "youtube-advisor": {
                    "type": "streamable_http",
                    "url": mcp_url,
                    "auth_type": "aws_sigv4",
                    "auth_region": auth_region,
                    "auth_service": "bedrock-agentcore",
                }
            }
        }

    elif mcp_type in ("last30days", "last-30-days", "last_30_days"):
        # Remote AgentCore Runtime (agent-runtime/.../last30days).
        mcp_url = get_last30days_mcp_url()
        if not mcp_url:
            logger.info(
                "last30days MCP skipped: could not resolve last30days_mcp_url "
                "(config/env ARN/URL missing and ListAgentRuntimes discovery failed)."
            )
            return {}
        auth_region = (
            config.get("last30days_mcp_region")
            or config.get("region")
            or region
            or "us-west-2"
        )
        return {
            "mcpServers": {
                "last30days": {
                    "type": "streamable_http",
                    "url": mcp_url,
                    "auth_type": "aws_sigv4",
                    "auth_region": auth_region,
                    "auth_service": "bedrock-agentcore",
                    "headers": last30days_mcp_headers(),
                }
            }
        }

    elif mcp_type == "canva":
        # Disabled: Canva DCR only allows localhost redirects (paste-back UX). See canva-mcp.md.
        logger.warning("canva MCP is disabled (localhost OAuth redirect constraint)")
        return None

    elif mcp_type in ("notion-remote", "notion remote", "notion_remote"):
        # Notion hosted MCP (OAuth bearer injected per request; see notion_bearer_auth.py).
        return {
            "mcpServers": {
                "notion-remote": {
                    "type": "streamable_http",
                    "url": "https://mcp.notion.com/mcp",
                    "auth_type": "notion_bearer",
                }
            }
        }

    elif mcp_type in ("gdrive", "drive", "google-drive", "google drive", "google_drive"):
        # Google remote Drive MCP (OAuth bearer injected at create_agent time).
        # https://developers.google.com/workspace/drive/api/guides/configure-mcp-server
        return {
            "mcpServers": {
                "gdrive": {
                    "type": "streamable_http",
                    "url": "https://drivemcp.googleapis.com/mcp/v1",
                    "auth_type": "google_drive_bearer",
                }
            }
        }

    elif mcp_type in ("gmail", "google-gmail", "google gmail", "google_gmail"):
        # Google remote Gmail MCP (OAuth bearer injected at create_agent time).
        # https://developers.google.com/workspace/gmail/api/guides/configure-mcp-server
        return {
            "mcpServers": {
                "gmail": {
                    "type": "streamable_http",
                    "url": "https://gmailmcp.googleapis.com/mcp/v1",
                    "auth_type": "google_gmail_bearer",
                }
            }
        }

    elif mcp_type in ("gcalendar", "calendar", "google-calendar", "google calendar", "google_calendar"):
        # Google remote Calendar MCP (OAuth bearer injected at create_agent time).
        # https://developers.google.com/workspace/calendar/api/guides/configure-mcp-server
        return {
            "mcpServers": {
                "gcalendar": {
                    "type": "streamable_http",
                    # /mcp/v1 asks for confirmation (MCP elicitation) on some tools; the web UI answers
                    # deletions and agent.py auto-approves the rest. /mcp/v1self has no delete_event.
                    "url": "https://calendarmcp.googleapis.com/mcp/v1",
                    "auth_type": "google_calendar_bearer",
                }
            }
        }

    elif mcp_type in ("agent-gateway", "managed_agent_gateway"):
        # AgentCore Gateway (IAM / SigV4), us-west-2.
        return {
            "mcpServers": {
                "agent-gateway": {
                    "type": "streamable_http",
                    "url": "https://agent-gateway-ijrghlyzdu.gateway.bedrock-agentcore.us-west-2.amazonaws.com/mcp",
                    "auth_type": "aws_sigv4",
                    "auth_region": "us-west-2",
                    "auth_service": "bedrock-agentcore",
                }
            }
        }

    elif mcp_type in ("excalidraw", "excalidraw-mcp", "excalidraw mcp"):
        # Open-source Excalidraw MCP Apps (no auth). Diagram UI via ui://excalidraw/...
        # https://mcp.excalidraw.com/mcp — Plus workspace MCP is a different endpoint.
        return {
            "mcpServers": {
                "excalidraw": {
                    "type": "streamable_http",
                    "url": "https://mcp.excalidraw.com/mcp",
                }
            }
        }

def load_selected_config(mcp_servers: dict):
    logger.info(f"mcp_servers: {mcp_servers}")
    
    loaded_config = {}
    for server in mcp_servers:
        config = load_config(server)
        if config:
            loaded_config.update(config["mcpServers"])
    return {
        "mcpServers": loaded_config
    }
