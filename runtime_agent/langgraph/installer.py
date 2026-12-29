#!/usr/bin/env python3
"""
Unified installation script
Sequentially executes: IAM policy creation -> Bedrock Guardrail creation ->
Docker image build and ECR push -> AgentCore runtime creation/update
All functionality integrated into a single file
"""

import subprocess
import sys
import os
import json
import shutil
import time
from datetime import datetime
import boto3
from botocore.exceptions import ClientError, NoCredentialsError

script_dir = os.path.dirname(os.path.abspath(__file__))
config_path = os.path.join(script_dir, "config.json")
RUNTIME_TYPE = "langgraph"


def runtime_build_context() -> str:
    """Agentic-work repo root (Dockerfile copies runtime_agent/langgraph + graph/lib)."""
    return os.path.dirname(os.path.dirname(script_dir))


def ecr_repository_name(config: dict) -> str:
    """ECR repo name must not depend on the shell cwd."""
    project_name = config.get("projectName", "agent")
    return f"{project_name}_{RUNTIME_TYPE}"

def load_config():
    """Load config.json file and merge S3 Files settings from application config."""
    try:
        with open(config_path, "r", encoding="utf-8") as f:
            config = json.load(f)
    except Exception as e:
        print(f"Failed to parse config.json file: {e}")
        config = {}
        config["region"] = boto3.Session().region_name or "us-west-2"
        config["projectName"] = "agentic-work"

        sts = boto3.client("sts")
        response = sts.get_caller_identity()
        config["accountId"] = response["Account"]

        with open(config_path, "w", encoding="utf-8") as f:
            json.dump(config, f, indent=2)
        return _merge_application_config(config)

    if not config.get("region"):
        config["region"] = boto3.Session().region_name or "us-west-2"
        with open(config_path, "w", encoding="utf-8") as f:
            json.dump(config, f, indent=2)

    return _merge_application_config(config)


def _discover_ob_note_mcp_runtime(
    region: str, names: tuple[str, ...]
) -> tuple[str, str] | tuple[None, None]:
    """Return ``(arn, streamable-http url)`` for an ob-note MCP runtime, if present."""
    try:
        client = boto3.client("bedrock-agentcore-control", region_name=region)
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
                    if not arn:
                        continue
                    encoded = arn.replace(":", "%3A").replace("/", "%2F")
                    url = (
                        f"https://bedrock-agentcore.{region}.amazonaws.com/runtimes/"
                        f"{encoded}/invocations?qualifier=DEFAULT"
                    )
                    return arn, url
            token = page.get("nextToken")
            if not token:
                break
    except Exception as e:
        print(f"Warning: MCP runtime discovery failed for {names}: {e}")
    return None, None


def _discover_use_vault_runtime(region: str) -> tuple[str, str] | tuple[None, None]:
    """Return ``(arn, streamable-http url)`` for ob-note use-vault MCP, if present."""
    return _discover_ob_note_mcp_runtime(region, ("use_vault",))


def _discover_search_note_runtime(region: str) -> tuple[str, str] | tuple[None, None]:
    """Return ``(arn, streamable-http url)`` for ob-note search-note MCP, if present."""
    return _discover_ob_note_mcp_runtime(region, ("search_note",))


def _discover_korea_weather_runtime(region: str) -> tuple[str, str] | tuple[None, None]:
    """Return ``(arn, streamable-http url)`` for korea-weather MCP, if present."""
    return _discover_ob_note_mcp_runtime(region, ("korea_weather",))


def _discover_last30days_runtime(region: str) -> tuple[str, str] | tuple[None, None]:
    """Return ``(arn, streamable-http url)`` for last30days MCP, if present."""
    return _discover_ob_note_mcp_runtime(region, ("last30days",))


def _discover_youtube_advisor_runtime(region: str) -> tuple[str, str] | tuple[None, None]:
    """Return ``(arn, streamable-http url)`` for youtube-advisor MCP, if present."""
    return _discover_ob_note_mcp_runtime(region, ("youtube_advisor",))


def _discover_local_proxy_runtime(region: str) -> tuple[str, str] | tuple[None, None]:
    """Return ``(arn, streamable-http url)`` for local-proxy MCP, if present."""
    return _discover_ob_note_mcp_runtime(region, ("local_proxy",))


def _discover_tavily_search_runtime(region: str) -> tuple[str, str] | tuple[None, None]:
    """Return ``(arn, streamable-http url)`` for tavily-search MCP, if present."""
    return _discover_ob_note_mcp_runtime(region, ("tavily_search",))


def _discover_aws_context_runtime(region: str) -> tuple[str, str] | tuple[None, None]:
    """Return ``(arn, streamable-http url)`` for agentic-work-context MCP."""
    return _discover_ob_note_mcp_runtime(region, ("agentic_work_context",))


def _discover_llm_wiki_runtime(region: str) -> tuple[str, str] | tuple[None, None]:
    """Return ``(arn, streamable-http url)`` for agentic-work llm-wiki MCP."""
    return _discover_ob_note_mcp_runtime(region, ("llm_wiki",))


def _discover_knowledge_wiki_runtime(region: str) -> tuple[str, str] | tuple[None, None]:
    """Return ``(arn, streamable-http url)`` for agentic-work knowledge-wiki MCP."""
    return _discover_ob_note_mcp_runtime(region, ("knowledge_wiki",))


def _persist_app_mcp_keys(keys: dict[str, str]) -> None:
    try:
        app_path = os.path.join(_repo_root(), "application", "config.json")
        if not os.path.isfile(app_path):
            return
        with open(app_path, "r", encoding="utf-8") as f:
            app_data = json.load(f)
        app_data.update(keys)
        with open(app_path, "w", encoding="utf-8") as f:
            json.dump(app_data, f, indent=2)
            f.write("\n")
    except Exception as e:
        print(f"Warning: failed to sync MCP keys to application/config.json: {e}")


def _merge_application_config(config: dict) -> dict:
    """Pull S3 Files / use-vault / search-note keys from application/config.json."""
    app_config = _load_application_config()
    updated = dict(config)
    changed = False
    for key in (
        "s3_files_access_point_arn",
        "s3_files_file_system_id",
        "s3_session_bucket",
        "agent_runtime_vpc_subnets",
        "agent_runtime_security_groups",
        "use_vault_mcp_url",
        "use_vault_mcp_runtime_arn",
        "use_vault_mcp_region",
        "search_note_mcp_url",
        "search_note_mcp_runtime_arn",
        "search_note_mcp_region",
        "korea_weather_mcp_url",
        "korea_weather_mcp_runtime_arn",
        "korea_weather_mcp_region",
        "last30days_mcp_url",
        "last30days_mcp_runtime_arn",
        "last30days_mcp_region",
        "youtube_advisor_mcp_url",
        "youtube_advisor_mcp_runtime_arn",
        "youtube_advisor_mcp_region",
        "local_proxy_mcp_url",
        "local_proxy_mcp_runtime_arn",
        "local_proxy_mcp_region",
        "tavily_search_mcp_url",
        "tavily_search_mcp_runtime_arn",
        "tavily_search_mcp_region",
        "agentic_work_context_mcp_url",
        "agentic_work_context_mcp_runtime_arn",
        "agentic_work_context_mcp_region",
        "llm_wiki_mcp_url",
        "llm_wiki_mcp_runtime_arn",
        "llm_wiki_mcp_region",
        "knowledge_wiki_mcp_url",
        "knowledge_wiki_mcp_runtime_arn",
        "knowledge_wiki_mcp_region",
        "agentcore_websearch_gateway_url",
    ):
        app_value = app_config.get(key)
        if app_value and updated.get(key) != app_value:
            updated[key] = app_value
            changed = True

    vault_region = (
        updated.get("use_vault_mcp_region")
        or updated.get("search_note_mcp_region")
        or updated.get("region")
        or "us-west-2"
    )

    # Ensure use-vault MCP endpoint is present for the agent runtime image.
    if not (updated.get("use_vault_mcp_url") or updated.get("use_vault_mcp_runtime_arn")):
        arn, url = _discover_use_vault_runtime(vault_region)
        if arn and url:
            updated["use_vault_mcp_runtime_arn"] = arn
            updated["use_vault_mcp_url"] = url
            updated["use_vault_mcp_region"] = vault_region
            changed = True
            print(f"✓ Discovered use-vault MCP runtime: {arn}")
            _persist_app_mcp_keys(
                {
                    "use_vault_mcp_runtime_arn": arn,
                    "use_vault_mcp_url": url,
                    "use_vault_mcp_region": vault_region,
                }
            )

    # Ensure search-note MCP endpoint is present for the agent runtime image.
    if not (
        updated.get("search_note_mcp_url") or updated.get("search_note_mcp_runtime_arn")
    ):
        arn, url = _discover_search_note_runtime(vault_region)
        if arn and url:
            updated["search_note_mcp_runtime_arn"] = arn
            updated["search_note_mcp_url"] = url
            updated["search_note_mcp_region"] = vault_region
            changed = True
            print(f"✓ Discovered search-note MCP runtime: {arn}")
            _persist_app_mcp_keys(
                {
                    "search_note_mcp_runtime_arn": arn,
                    "search_note_mcp_url": url,
                    "search_note_mcp_region": vault_region,
                }
            )

    weather_region = (
        updated.get("korea_weather_mcp_region")
        or updated.get("region")
        or vault_region
        or "us-west-2"
    )
    # Ensure korea-weather MCP endpoint is present for the agent runtime image.
    if not (
        updated.get("korea_weather_mcp_url")
        or updated.get("korea_weather_mcp_runtime_arn")
    ):
        arn, url = _discover_korea_weather_runtime(weather_region)
        if arn and url:
            updated["korea_weather_mcp_runtime_arn"] = arn
            updated["korea_weather_mcp_url"] = url
            updated["korea_weather_mcp_region"] = weather_region
            changed = True
            print(f"✓ Discovered korea-weather MCP runtime: {arn}")
            _persist_app_mcp_keys(
                {
                    "korea_weather_mcp_runtime_arn": arn,
                    "korea_weather_mcp_url": url,
                    "korea_weather_mcp_region": weather_region,
                }
            )

    last30days_region = (
        updated.get("last30days_mcp_region")
        or updated.get("region")
        or vault_region
        or "us-west-2"
    )
    # Ensure last30days MCP endpoint is present for the agent runtime image.
    if not (
        updated.get("last30days_mcp_url")
        or updated.get("last30days_mcp_runtime_arn")
    ):
        arn, url = _discover_last30days_runtime(last30days_region)
        if arn and url:
            updated["last30days_mcp_runtime_arn"] = arn
            updated["last30days_mcp_url"] = url
            updated["last30days_mcp_region"] = last30days_region
            changed = True
            print(f"✓ Discovered last30days MCP runtime: {arn}")
            _persist_app_mcp_keys(
                {
                    "last30days_mcp_runtime_arn": arn,
                    "last30days_mcp_url": url,
                    "last30days_mcp_region": last30days_region,
                }
            )

    youtube_advisor_region = (
        updated.get("youtube_advisor_mcp_region")
        or updated.get("region")
        or vault_region
        or "us-west-2"
    )
    # Ensure youtube-advisor MCP endpoint is present for the agent runtime image.
    if not (
        updated.get("youtube_advisor_mcp_url")
        or updated.get("youtube_advisor_mcp_runtime_arn")
    ):
        arn, url = _discover_youtube_advisor_runtime(youtube_advisor_region)
        if arn and url:
            updated["youtube_advisor_mcp_runtime_arn"] = arn
            updated["youtube_advisor_mcp_url"] = url
            updated["youtube_advisor_mcp_region"] = youtube_advisor_region
            changed = True
            print(f"✓ Discovered youtube-advisor MCP runtime: {arn}")
            _persist_app_mcp_keys(
                {
                    "youtube_advisor_mcp_runtime_arn": arn,
                    "youtube_advisor_mcp_url": url,
                    "youtube_advisor_mcp_region": youtube_advisor_region,
                }
            )

    local_proxy_region = (
        updated.get("local_proxy_mcp_region")
        or updated.get("region")
        or vault_region
        or "us-west-2"
    )
    # Ensure local-proxy MCP endpoint is present for the agent runtime image.
    if not (
        updated.get("local_proxy_mcp_url")
        or updated.get("local_proxy_mcp_runtime_arn")
    ):
        arn, url = _discover_local_proxy_runtime(local_proxy_region)
        if arn and url:
            updated["local_proxy_mcp_runtime_arn"] = arn
            updated["local_proxy_mcp_url"] = url
            updated["local_proxy_mcp_region"] = local_proxy_region
            changed = True
            print(f"✓ Discovered local-proxy MCP runtime: {arn}")
            _persist_app_mcp_keys(
                {
                    "local_proxy_mcp_runtime_arn": arn,
                    "local_proxy_mcp_url": url,
                    "local_proxy_mcp_region": local_proxy_region,
                }
            )

    tavily_search_region = (
        updated.get("tavily_search_mcp_region")
        or updated.get("region")
        or vault_region
        or "us-west-2"
    )
    # Ensure tavily-search MCP endpoint is present for the agent runtime image.
    if not (
        updated.get("tavily_search_mcp_url")
        or updated.get("tavily_search_mcp_runtime_arn")
    ):
        arn, url = _discover_tavily_search_runtime(tavily_search_region)
        if arn and url:
            updated["tavily_search_mcp_runtime_arn"] = arn
            updated["tavily_search_mcp_url"] = url
            updated["tavily_search_mcp_region"] = tavily_search_region
            changed = True
            print(f"✓ Discovered tavily-search MCP runtime: {arn}")
            _persist_app_mcp_keys(
                {
                    "tavily_search_mcp_runtime_arn": arn,
                    "tavily_search_mcp_url": url,
                    "tavily_search_mcp_region": tavily_search_region,
                }
            )

    aws_context_region = (
        updated.get("agentic_work_context_mcp_region")
        or updated.get("aws_context_mcp_region")
        or updated.get("region")
        or vault_region
        or "us-west-2"
    )
    # Ensure agentic-work-context MCP endpoint is present for the agent runtime image.
    if not (
        updated.get("agentic_work_context_mcp_url")
        or updated.get("agentic_work_context_mcp_runtime_arn")
    ):
        # Prefer agentic-work aws_context_config.json (local install sync).
        aws_ctx_cfg = os.path.normpath(
            os.path.join(_repo_root(), "aws_context_config.json")
        )
        if os.path.isfile(aws_ctx_cfg):
            try:
                with open(aws_ctx_cfg, encoding="utf-8") as f:
                    aws_data = json.load(f)
                url = (
                    aws_data.get("agentic_work_context_mcp_url")
                    or aws_data.get("aws_context_mcp_url")
                    or aws_data.get("mcp_url")
                    or ""
                ).strip()
                arn = (
                    aws_data.get("agentic_work_context_mcp_runtime_arn")
                    or aws_data.get("aws_context_mcp_runtime_arn")
                    or ""
                ).strip()
                if url or arn:
                    if not url and arn:
                        encoded = arn.replace(":", "%3A").replace("/", "%2F")
                        url = (
                            f"https://bedrock-agentcore.{aws_context_region}"
                            f".amazonaws.com/runtimes/{encoded}/invocations"
                            f"?qualifier=DEFAULT"
                        )
                    updated["agentic_work_context_mcp_runtime_arn"] = arn or updated.get(
                        "agentic_work_context_mcp_runtime_arn", ""
                    )
                    updated["agentic_work_context_mcp_url"] = url
                    updated["agentic_work_context_mcp_region"] = (
                        aws_data.get("agentic_work_context_mcp_region")
                        or aws_data.get("aws_context_mcp_region")
                        or aws_data.get("region")
                        or aws_context_region
                    )
                    changed = True
                    print(f"✓ Loaded agentic-work-context MCP from {aws_ctx_cfg}")
                    _persist_app_mcp_keys(
                        {
                            "agentic_work_context_mcp_runtime_arn": updated[
                                "agentic_work_context_mcp_runtime_arn"
                            ],
                            "agentic_work_context_mcp_url": url,
                            "agentic_work_context_mcp_region": updated[
                                "agentic_work_context_mcp_region"
                            ],
                        }
                    )
            except Exception as e:
                print(f"Warning: failed reading agentic-work-context config: {e}")

    if not (
        updated.get("agentic_work_context_mcp_url")
        or updated.get("agentic_work_context_mcp_runtime_arn")
    ):
        arn, url = _discover_aws_context_runtime(aws_context_region)
        if arn and url:
            updated["agentic_work_context_mcp_runtime_arn"] = arn
            updated["agentic_work_context_mcp_url"] = url
            updated["agentic_work_context_mcp_region"] = aws_context_region
            changed = True
            print(f"✓ Discovered agentic-work-context MCP runtime: {arn}")
            _persist_app_mcp_keys(
                {
                    "agentic_work_context_mcp_runtime_arn": arn,
                    "agentic_work_context_mcp_url": url,
                    "agentic_work_context_mcp_region": aws_context_region,
                }
            )

    llm_wiki_region = (
        updated.get("llm_wiki_mcp_region")
        or updated.get("region")
        or vault_region
        or "us-west-2"
    )
    if not (
        updated.get("llm_wiki_mcp_url") or updated.get("llm_wiki_mcp_runtime_arn")
    ):
        arn, url = _discover_llm_wiki_runtime(llm_wiki_region)
        if arn and url:
            updated["llm_wiki_mcp_runtime_arn"] = arn
            updated["llm_wiki_mcp_url"] = url
            updated["llm_wiki_mcp_region"] = llm_wiki_region
            changed = True
            print(f"✓ Discovered llm-wiki MCP runtime: {arn}")
            _persist_app_mcp_keys(
                {
                    "llm_wiki_mcp_runtime_arn": arn,
                    "llm_wiki_mcp_url": url,
                    "llm_wiki_mcp_region": llm_wiki_region,
                }
            )

    knowledge_wiki_region = (
        updated.get("knowledge_wiki_mcp_region")
        or updated.get("region")
        or vault_region
        or "us-west-2"
    )
    if not (
        updated.get("knowledge_wiki_mcp_url")
        or updated.get("knowledge_wiki_mcp_runtime_arn")
    ):
        arn, url = _discover_knowledge_wiki_runtime(knowledge_wiki_region)
        if arn and url:
            updated["knowledge_wiki_mcp_runtime_arn"] = arn
            updated["knowledge_wiki_mcp_url"] = url
            updated["knowledge_wiki_mcp_region"] = knowledge_wiki_region
            changed = True
            print(f"✓ Discovered knowledge-wiki MCP runtime: {arn}")
            _persist_app_mcp_keys(
                {
                    "knowledge_wiki_mcp_runtime_arn": arn,
                    "knowledge_wiki_mcp_url": url,
                    "knowledge_wiki_mcp_region": knowledge_wiki_region,
                }
            )

    if changed:
        with open(config_path, "w", encoding="utf-8") as f:
            json.dump(updated, f, indent=2)
            f.write("\n")
    return updated

def update_config(key, value):
    """Update config.json with a key-value pair."""
    try:
        config = load_config()
        config[key] = value
        with open(config_path, "w", encoding="utf-8") as f:
            json.dump(config, f, indent=2)
        return True
    except Exception as e:
        print(f"Error updating config: {e}")
        return False


def _repo_root() -> str:
    return os.path.normpath(os.path.join(script_dir, "..", ".."))


def get_knowledge_base_name() -> str:
    """Return Managed KB name (agentic-work-managed-kb), falling back to config / legacy names."""
    for rel in (
        os.path.join("aws_context_config.json"),
        os.path.join("application", "config.json"),
        os.path.join("runtime_agent", "langgraph", "config.json"),
    ):
        path = os.path.join(_repo_root(), rel)
        try:
            with open(path, "r", encoding="utf-8") as f:
                cfg = json.load(f)
            name = (cfg.get("knowledge_base_name") or "").strip()
            if name:
                return name
        except (OSError, json.JSONDecodeError):
            pass

    # Preferred Managed KB name after OpenSearch customer KB retirement.
    return "agentic-work-managed-kb"

    return "langgraph-runtime"


def _load_application_config() -> dict:
    """Load application/config.json when available."""
    app_config_path = os.path.join(_repo_root(), "application", "config.json")
    try:
        with open(app_config_path, "r", encoding="utf-8") as f:
            return json.load(f)
    except (OSError, json.JSONDecodeError):
        return {}


def _opensearch_endpoint_from_collection_arn(collection_arn: str, region: str) -> str:
    """Best-effort OpenSearch Serverless endpoint from collection ARN."""
    # arn:aws:aoss:region:account:collection/collection-id
    if not collection_arn or ":collection/" not in collection_arn:
        return ""
    collection_id = collection_arn.rsplit(":collection/", 1)[1]
    if not collection_id:
        return ""
    return f"https://{collection_id}.{region}.aoss.amazonaws.com"


def _find_data_source_id(bedrock_agent_client, knowledge_base_id: str, s3_bucket_name: str = "") -> str:
    """Return matching data source ID for the Knowledge Base."""
    try:
        response = bedrock_agent_client.list_data_sources(
            knowledgeBaseId=knowledge_base_id,
            maxResults=100,
        )
        data_sources = response.get("dataSourceSummaries", [])
        if not data_sources:
            return ""

        if s3_bucket_name:
            for data_source in data_sources:
                if data_source.get("name") == s3_bucket_name:
                    return data_source.get("dataSourceId", "")

        return data_sources[0].get("dataSourceId", "")
    except ClientError as e:
        print(f"Warning: Could not list data sources: {e}")
        return ""


def update_knowledge_base_config() -> bool:
    """Look up Knowledge Base by root installer project_name and update config.json."""
    print(f"\n{'='*60}")
    print("Updating Knowledge Base configuration")
    print(f"{'='*60}")

    try:
        config = load_config()
        region = config.get("region")
        if not region:
            print("Error: region not found in config.json")
            return False

        knowledge_base_name = get_knowledge_base_name()
        print(f"Knowledge Base name (from root installer.py): {knowledge_base_name}")

        app_config = _load_application_config()
        bedrock_agent_client = boto3.client("bedrock-agent", region_name=region)
        kb_list = bedrock_agent_client.list_knowledge_bases()
        knowledge_base_id = None
        for kb in kb_list.get("knowledgeBaseSummaries", []):
            if kb.get("name") == knowledge_base_name:
                knowledge_base_id = kb.get("knowledgeBaseId")
                break

        if not knowledge_base_id:
            print(f"Warning: Knowledge Base '{knowledge_base_name}' not found in {region}")
            updates = {
                "knowledge_base_name": knowledge_base_name,
                "collectionArn": "",
                "opensearch_url": "",
            }
            for key in (
                "knowledge_base_id",
                "knowledge_base_role",
                "data_source_id",
                "s3_bucket",
                "s3_arn",
                "sharing_url",
                "artifact_download_expires_seconds",
                "collectionArn",
                "opensearch_url",
                "s3_files_access_point_arn",
                "s3_files_file_system_id",
                "agent_runtime_vpc_subnets",
                "agent_runtime_security_groups",
                "agentcore_memory_role",
                "memory_id",
            ):
                if app_config.get(key):
                    updates[key] = app_config[key]
            config.update(updates)
            with open(config_path, "w", encoding="utf-8") as f:
                json.dump(config, f, indent=2)
            if updates.get("knowledge_base_id"):
                print(f"? config.json updated from application/config.json")
                print(f"  - knowledge_base_id: {updates['knowledge_base_id']}")
            else:
                print("? config.json updated with knowledge_base_name only")
            return True

        kb_details = bedrock_agent_client.get_knowledge_base(knowledgeBaseId=knowledge_base_id)
        knowledge_base = kb_details.get("knowledgeBase", {})

        updates = {
            "knowledge_base_name": knowledge_base_name,
            "knowledge_base_id": knowledge_base_id,
            "knowledge_base_role": knowledge_base.get("roleArn", ""),
            "collectionArn": "",
            "opensearch_url": "",
        }
 
        storage = knowledge_base.get("storageConfiguration", {})
        storage_type = storage.get("type", "")
        if storage_type == "OPENSEARCH_SERVERLESS":
            opensearch_cfg = storage.get("opensearchServerlessConfiguration", {})
            collection_arn = opensearch_cfg.get("collectionArn", "")
            updates["collectionArn"] = collection_arn
            updates["opensearch_url"] = (
                app_config.get("opensearch_url")
                or _opensearch_endpoint_from_collection_arn(collection_arn, region)
            )

        for key in (
            "s3_bucket",
            "s3_arn",
            "sharing_url",
            "artifact_download_expires_seconds",
            "data_source_id",
            "collectionArn",
            "opensearch_url",
            "s3_files_access_point_arn",
            "s3_files_file_system_id",
            "agent_runtime_vpc_subnets",
            "agent_runtime_security_groups",
            "agentcore_memory_role",
            "memory_id",
        ):
            if app_config.get(key) and not updates.get(key):
                updates[key] = app_config[key]

        s3_bucket_name = updates.get("s3_bucket") or app_config.get("s3_bucket", "")
        if not updates.get("data_source_id"):
            updates["data_source_id"] = _find_data_source_id(
                bedrock_agent_client,
                knowledge_base_id,
                s3_bucket_name,
            )

        config.update(updates)
        with open(config_path, "w", encoding="utf-8") as f:
            json.dump(config, f, indent=2)

        print(f"? config.json updated for Knowledge Base: {knowledge_base_name}")
        print(f"  - knowledge_base_id: {updates.get('knowledge_base_id', '')}")
        if updates.get("data_source_id"):
            print(f"  - data_source_id: {updates['data_source_id']}")
        if updates.get("collectionArn"):
            print(f"  - collectionArn: {updates['collectionArn']}")
        if updates.get("opensearch_url"):
            print(f"  - opensearch_url: {updates['opensearch_url']}")
        return True
    except Exception as e:
        print(f"Error updating Knowledge Base configuration: {e}")
        return False

# ============================================================================
# IAM Policy and Role Creation Functions
# ============================================================================

def agent_runtime_name(project_name: str) -> str:
    """Return Bedrock AgentCore runtime name (e.g. strands_runtime)."""
    return project_name.replace("-", "_")


def _self_runtime_resource_arns(config) -> list:
    """This project's own agent runtime (+ endpoints), which only ECS may invoke."""
    base = (
        f"arn:aws:bedrock-agentcore:{config['region']}:{config['accountId']}:"
        f"runtime/{agent_runtime_name(config.get('projectName', 'agentcore'))}"
    )
    return [f"{base}*", f"{base}*/runtime-endpoint/*"]


def _project_agent_runtime_resource_arns(config) -> list:
    """IAM Resource ARNs limited to this project's AgentCore runtime (+ endpoints).

    ``{name}*`` covers the unsuffixed name and ``{name}-{id}``. Endpoint ARNs
    stay separate because IAM ``*`` does not need to span the slash. This keeps
    the managed policy under the 6144-byte PolicySize quota.
    Also includes remote MCP Runtimes (use-vault / search-note / korea-weather /
    last30days / youtube-advisor / agentic-work-context) when configured.
    """
    region = config["region"]
    account_id = config["accountId"]
    project_name = config.get("projectName", "agentcore")
    runtime_name = agent_runtime_name(project_name)

    def _runtime_arns(name: str) -> list[str]:
        base = f"arn:aws:bedrock-agentcore:{region}:{account_id}:runtime/{name}"
        return [f"{base}*", f"{base}*/runtime-endpoint/*"]

    # The runtime's own ARN is deliberately NOT granted: tenant code running in
    # the runtime could otherwise invoke it with a spoofed user_id. Only the ECS
    # task role invokes it (see also the explicit Deny in the storage policy).
    arns: list[str] = []

    # Remote use-vault MCP (ob-note AgentCore Runtime; use_vault* covers legacy names)
    vault_arn = (config.get("use_vault_mcp_runtime_arn") or "").strip()
    for vault_name in ("use_vault",):
        arns.extend(_runtime_arns(vault_name))
    if vault_arn and vault_arn not in arns:
        arns.append(vault_arn)
        endpoint = f"{vault_arn}/runtime-endpoint/*"
        if endpoint not in arns:
            arns.append(endpoint)

    # Remote search-note MCP (Notes graph query)
    search_arn = (config.get("search_note_mcp_runtime_arn") or "").strip()
    for search_name in ("search_note",):
        arns.extend(_runtime_arns(search_name))
    if search_arn and search_arn not in arns:
        arns.append(search_arn)
        endpoint = f"{search_arn}/runtime-endpoint/*"
        if endpoint not in arns:
            arns.append(endpoint)

    # Remote korea-weather MCP (agent-runtime IAM MCP)
    weather_arn = (config.get("korea_weather_mcp_runtime_arn") or "").strip()
    for weather_name in ("korea_weather",):
        arns.extend(_runtime_arns(weather_name))
    if weather_arn and weather_arn not in arns:
        arns.append(weather_arn)
        endpoint = f"{weather_arn}/runtime-endpoint/*"
        if endpoint not in arns:
            arns.append(endpoint)

    # Remote last30days MCP (agent-runtime IAM MCP)
    last30days_arn = (config.get("last30days_mcp_runtime_arn") or "").strip()
    for last30days_name in ("last30days",):
        arns.extend(_runtime_arns(last30days_name))
    if last30days_arn and last30days_arn not in arns:
        arns.append(last30days_arn)
        endpoint = f"{last30days_arn}/runtime-endpoint/*"
        if endpoint not in arns:
            arns.append(endpoint)

    # Remote youtube-advisor MCP (agent-runtime IAM MCP)
    youtube_advisor_arn = (config.get("youtube_advisor_mcp_runtime_arn") or "").strip()
    for youtube_advisor_name in ("youtube_advisor",):
        arns.extend(_runtime_arns(youtube_advisor_name))
    if youtube_advisor_arn and youtube_advisor_arn not in arns:
        arns.append(youtube_advisor_arn)
        endpoint = f"{youtube_advisor_arn}/runtime-endpoint/*"
        if endpoint not in arns:
            arns.append(endpoint)

    # Remote local-proxy MCP (agent-runtime IAM MCP)
    local_proxy_arn = (config.get("local_proxy_mcp_runtime_arn") or "").strip()
    for local_proxy_name in ("local_proxy",):
        arns.extend(_runtime_arns(local_proxy_name))
    if local_proxy_arn and local_proxy_arn not in arns:
        arns.append(local_proxy_arn)
        endpoint = f"{local_proxy_arn}/runtime-endpoint/*"
        if endpoint not in arns:
            arns.append(endpoint)

    # Remote tavily-search MCP (agent-runtime IAM MCP)
    tavily_search_arn = (config.get("tavily_search_mcp_runtime_arn") or "").strip()
    for tavily_search_name in ("tavily_search",):
        arns.extend(_runtime_arns(tavily_search_name))
    if tavily_search_arn and tavily_search_arn not in arns:
        arns.append(tavily_search_arn)
        endpoint = f"{tavily_search_arn}/runtime-endpoint/*"
        if endpoint not in arns:
            arns.append(endpoint)

    # Remote agentic-work-context MCP (agentic-work Agent Context)
    search_context_arn = (
        config.get("agentic_work_context_mcp_runtime_arn")
        or config.get("aws_context_mcp_runtime_arn")
        or ""
    ).strip()
    for search_context_name in ("agentic_work_context",):
        arns.extend(_runtime_arns(search_context_name))
    if search_context_arn and search_context_arn not in arns:
        arns.append(search_context_arn)
        endpoint = f"{search_context_arn}/runtime-endpoint/*"
        if endpoint not in arns:
            arns.append(endpoint)

    # Remote llm-wiki MCP (recall_wiki graph search)
    llm_wiki_arn = (config.get("llm_wiki_mcp_runtime_arn") or "").strip()
    arns.extend(_runtime_arns("llm_wiki"))
    if llm_wiki_arn and llm_wiki_arn not in arns:
        arns.append(llm_wiki_arn)
        endpoint = f"{llm_wiki_arn}/runtime-endpoint/*"
        if endpoint not in arns:
            arns.append(endpoint)

    # Remote knowledge-wiki MCP (wiki_search / wiki_read …)
    knowledge_wiki_arn = (config.get("knowledge_wiki_mcp_runtime_arn") or "").strip()
    arns.extend(_runtime_arns("knowledge_wiki"))
    if knowledge_wiki_arn and knowledge_wiki_arn not in arns:
        arns.append(knowledge_wiki_arn)
        endpoint = f"{knowledge_wiki_arn}/runtime-endpoint/*"
        if endpoint not in arns:
            arns.append(endpoint)
    return arns


def _compact_policy_json(policy_document: dict) -> str:
    """Serialize IAM policy JSON without whitespace (PolicySize quota is 6144)."""
    return json.dumps(policy_document, separators=(",", ":"))


def _upsert_managed_policy(
    account_id: str,
    policy_name: str,
    policy_document: dict,
    description: str,
) -> str | None:
    """Create or update a customer managed policy with compact JSON."""
    compact = _compact_policy_json(policy_document)
    size = len(compact.encode("utf-8"))
    if size > 6144:
        print(
            f"Policy document too large for {policy_name}: {size} bytes "
            f"(quota 6144). Split or trim statements before retrying."
        )
        return None

    try:
        iam_client = boto3.client("iam")
        policy_arn = f"arn:aws:iam::{account_id}:policy/{policy_name}"
        try:
            existing = iam_client.get_policy(PolicyArn=policy_arn)
            print(f"Existing policy found: {existing['Policy']['Arn']}")
            versions = iam_client.list_policy_versions(PolicyArn=policy_arn)[
                "Versions"
            ]
            if len(versions) >= 5:
                print(
                    f"Policy has {len(versions)} versions, cleaning up old versions..."
                )
                non_default = [v for v in versions if not v["IsDefaultVersion"]]
                if non_default:
                    oldest = non_default[0]
                    iam_client.delete_policy_version(
                        PolicyArn=policy_arn,
                        VersionId=oldest["VersionId"],
                    )
                    print(f"? Deleted old policy version: {oldest['VersionId']}")
                else:
                    for version in versions[1:]:
                        try:
                            iam_client.set_default_policy_version(
                                PolicyArn=policy_arn,
                                VersionId=version["VersionId"],
                            )
                            iam_client.delete_policy_version(
                                PolicyArn=policy_arn,
                                VersionId=versions[0]["VersionId"],
                            )
                            print(
                                f"? Switched default version and deleted old "
                                f"version: {versions[0]['VersionId']}"
                            )
                            break
                        except Exception as e:
                            print(
                                f"Failed to switch version "
                                f"{version['VersionId']}: {e}"
                            )
                            continue

            response = iam_client.create_policy_version(
                PolicyArn=policy_arn,
                PolicyDocument=compact,
                SetAsDefault=True,
            )
            print(
                f"? Policy update completed: "
                f"{response['PolicyVersion']['VersionId']} ({size} bytes)"
            )
            return existing["Policy"]["Arn"]
        except iam_client.exceptions.NoSuchEntityException:
            response = iam_client.create_policy(
                PolicyName=policy_name,
                PolicyDocument=compact,
                Description=description,
            )
            print(
                f"? New policy created: {response['Policy']['Arn']} ({size} bytes)"
            )
            return response["Policy"]["Arn"]
    except Exception as e:
        print(f"Policy creation failed: {e}")
        return None


# Runtime tools only touch CF-shared prefixes (upload/read artifacts, images, docs).
# tasks.db and virtual keys now live at the bucket root because both mounts
# use S3 /. Deny the S3 API paths anyway; NFS mount is a separate control.
RUNTIME_S3_OBJECT_PREFIXES = ("artifacts/", "*/artifacts/", "images/", "docs/")

# S3 API Deny even if Allow is later widened.
RUNTIME_S3_DENY_OBJECT_PREFIXES = (
    "app-data/",
    "sessions/",
    "agentcore-sessions/",
    "application-database/",
    "litellm/",
    "migration-backup/",
)


def _project_s3_resource_arns(config) -> tuple:
    """Return (bucket_arns, object_arns, list_prefixes, deny_object_arns).

    Object Allow is limited to ``artifacts/``, ``images/``, ``docs/`` on the
    project bucket. Vector buckets are not granted — Runtime uses Bedrock
    Retrieve, not direct S3 Vectors access.
    """
    account_id = config["accountId"]
    project_name = config.get("projectName", "agentcore")
    s3_bucket = config.get(
        "s3_bucket",
        f"storage-for-{project_name}-{account_id}-{config['region']}",
    )
    # Prefer explicit s3_arn when it points at the project bucket name.
    s3_arn = (config.get("s3_arn") or "").strip()
    if s3_arn.startswith("arn:aws:s3:::"):
        named = s3_arn[len("arn:aws:s3:::"):].split("/", 1)[0]
        if named:
            s3_bucket = named

    bucket_arn = f"arn:aws:s3:::{s3_bucket}"
    object_arns = [
        f"{bucket_arn}/{prefix}*" for prefix in RUNTIME_S3_OBJECT_PREFIXES
    ]
    list_prefixes: list[str] = []
    for prefix in RUNTIME_S3_OBJECT_PREFIXES:
        trimmed = prefix.rstrip("/")
        list_prefixes.extend([trimmed, f"{trimmed}/*"])
    deny_object_arns = [
        f"{bucket_arn}/{prefix}*" for prefix in RUNTIME_S3_DENY_OBJECT_PREFIXES
    ]
    session_bucket = (config.get("s3_session_bucket") or "").strip()
    if session_bucket and session_bucket != s3_bucket:
        object_arns.append(f"arn:aws:s3:::{session_bucket}/*")
    return [bucket_arn], object_arns, list_prefixes, deny_object_arns


def _project_secret_resource_arns(config) -> list:
    """Shared Secrets Manager ARNs used by Runtime (Tavily / Notion / ScrapeCreators / Monid / Supadata / vault).

    Names match root ``installer.create_secrets`` and ``utils._load_*_api_key``:
    account/region shared secrets ``tavilyapikey`` / ``notionapikey`` /
    ``scrapecreatorsapikey`` / ``monidapikey`` / ``supadataapikey`` (not ``tavilyapikey-{project}``). LiteLLM master /
    signing keys are never granted.

    ``{project}/vault-agent-token``, ``ob-note/vault-agent-token``, and legacy
    ``ob-docs/vault-agent-token`` are allowed so use-vault MCP (and any remaining
    vault HTTP clients) can call standalone ob-note without reading
    session-signing-key (still denied below).

    ``{project}/schedule-agent-token`` is NOT allowed: it is the shared HMAC that
    could mint a ScheduleAgent credential for any user. my-schedule instead
    uses the per-user token the ECS app passes in the invoke payload, and the
    secret is explicitly denied below.
    """
    region = config["region"]
    account_id = config["accountId"]
    project_name = config.get("projectName", "agentcore")
    return [
        f"arn:aws:secretsmanager:{region}:{account_id}:secret:tavilyapikey*",
        f"arn:aws:secretsmanager:{region}:{account_id}:secret:notionapikey*",
        f"arn:aws:secretsmanager:{region}:{account_id}:secret:scrapecreatorsapikey*",
        f"arn:aws:secretsmanager:{region}:{account_id}:secret:monidapikey*",
        f"arn:aws:secretsmanager:{region}:{account_id}:secret:supadataapikey*",
        (
            f"arn:aws:secretsmanager:{region}:{account_id}:"
            f"secret:{project_name}/vault-agent-token*"
        ),
        (
            f"arn:aws:secretsmanager:{region}:{account_id}:"
            f"secret:ob-note/vault-agent-token*"
        ),
        (
            f"arn:aws:secretsmanager:{region}:{account_id}:"
            f"secret:ob-docs/vault-agent-token*"
        ),
    ]


def _runtime_denied_secret_resource_arns(config) -> list:
    """Secrets Runtime must never read (virtual-key master, cookie/signing keys)."""
    region = config["region"]
    account_id = config["accountId"]
    project_name = config.get("projectName", "agentcore")
    return [
        f"arn:aws:secretsmanager:{region}:{account_id}:secret:litellmmapikey*",
        (
            f"arn:aws:secretsmanager:{region}:{account_id}:"
            f"secret:{project_name}/llm-gateway-key*"
        ),
        (
            f"arn:aws:secretsmanager:{region}:{account_id}:"
            f"secret:{project_name}/session-signing-key*"
        ),
        (
            f"arn:aws:secretsmanager:{region}:{account_id}:"
            f"secret:{project_name}/cloudfront-signing-key*"
        ),
        (
            f"arn:aws:secretsmanager:{region}:{account_id}:"
            f"secret:{project_name}/schedule-agent-token*"
        ),
    ]


def create_bedrock_agentcore_policy(config):
    """Create IAM policy for Bedrock AgentCore access.

    Runtime/gateway invoke statements live in
    ``create_bedrock_agentcore_invoke_policy``. S3 / S3 Files / deny-sensitive
    statements live in ``create_bedrock_agentcore_storage_policy``. Each
    managed document stays under the 6144-byte PolicySize quota.
    """
    region = config['region']
    accountId = config['accountId']
    projectName = config.get('projectName', 'agentcore')
    secret_arns = _project_secret_resource_arns(config)
    
    policy_name = f"AmazonBedrockAgentCoreRuntimePolicyFor{projectName}"
    policy_description = f"Policy for accessing Bedrock AgentCore Runtime endpoints"
    
    policy_document = {
        "Version": "2012-10-17",
        "Statement": [
            {
                "Sid": "WorkloadAccessToken",
                "Effect": "Allow",
                "Action": [
                    "bedrock-agentcore:GetWorkloadAccessToken",
                    "bedrock-agentcore:GetWorkloadAccessTokenForJWT",
                    "bedrock-agentcore:GetWorkloadAccessTokenForUserId",
                ],
                "Resource": [
                    (
                        f"arn:aws:bedrock-agentcore:{region}:{accountId}:"
                        f"workload-identity-directory/default/workload-identity/*"
                    ),
                ],
            },
            {
                # Runtime calls Memory data/control APIs for save (CreateEvent) and
                # recall_memory (Retrieve/List/GetMemoryRecords, GetMemory strategies).
                # ListActors, ListSessions, DeleteEvent and UpdateMemory are NOT
                # granted: this role runs LLM-controlled code, and those calls
                # enumerate every user's actors/sessions or mutate/destroy shared
                # memory. Per-user isolation of the remaining calls relies on
                # namespace checks in mcp_memory (see _namespace_belongs_to_actor).
                "Sid": "AgentCoreMemoryAccess",
                "Effect": "Allow",
                "Action": [
                    "bedrock-agentcore:CreateEvent",
                    "bedrock-agentcore:GetEvent",
                    "bedrock-agentcore:ListEvents",
                    "bedrock-agentcore:RetrieveMemoryRecords",
                    "bedrock-agentcore:ListMemoryRecords",
                    "bedrock-agentcore:GetMemoryRecord",
                    "bedrock-agentcore:GetMemory",
                    "bedrock-agentcore:ListMemories",
                    "bedrock-agentcore-control:GetMemory",
                    "bedrock-agentcore-control:ListMemories",
                ],
                "Resource": [
                    f"arn:aws:bedrock-agentcore:{region}:{accountId}:memory/*",
                ],
            },
            {
                "Sid": "BedrockModelInvoke",
                "Effect": "Allow",
                "Action": [
                    "bedrock:InvokeModel",
                    "bedrock:InvokeModelWithResponseStream",
                    "bedrock:GetInferenceProfile",
                    "bedrock:GetFoundationModel",
                    "bedrock:ApplyGuardrail",
                    "bedrock:GetGuardrail",
                    "bedrock:Retrieve",
                    "bedrock:RetrieveAndGenerate",
                ],
                "Resource": [
                    "arn:aws:bedrock:*::foundation-model/*",
                    f"arn:aws:bedrock:*:{accountId}:inference-profile/*",
                    f"arn:aws:bedrock:{region}:{accountId}:guardrail/*",
                    # STANDARD tier routes ApplyGuardrail via CRIS profiles
                    # across destination Regions in the geographic boundary.
                    f"arn:aws:bedrock:*:{accountId}:guardrail-profile/*",
                    f"arn:aws:bedrock:{region}:{accountId}:knowledge-base/*",
                ],
            },
            {
                "Sid": "BedrockListRead",
                "Effect": "Allow",
                "Action": [
                    "bedrock:ListGuardrails",
                    "bedrock:ListKnowledgeBases",
                ],
                "Resource": ["*"],
            },
            {
                "Sid": "BedrockMantleAccess",
                "Effect": "Allow",
                "Action": [
                    "bedrock-mantle:Get*",
                    "bedrock-mantle:List*",
                    "bedrock-mantle:CreateInference"
                ],
                # OpenAI Mantle models (e.g. gpt-5.5) call us-east-1/2 even when
                # the AgentCore runtime itself runs in config['region'].
                "Resource": [
                    f"arn:aws:bedrock-mantle:*:{accountId}:project/*"
                ]
            },
            {
                "Sid": "BedrockMantleBearerToken",
                "Effect": "Allow",
                "Action": [
                    "bedrock-mantle:CallWithBearerToken"
                ],
                "Resource": "*"
            },
            {
                # Kimi K3 (and other bedrock-runtime OpenAI-compatible APIs) use
                # bearer tokens against bedrock-runtime.…/openai/v1 — not Mantle.
                "Sid": "BedrockRuntimeBearerToken",
                "Effect": "Allow",
                "Action": [
                    "bedrock:CallWithBearerToken"
                ],
                "Resource": "*"
            },
            {
                "Sid": "SecretsManagerRead",
                "Effect": "Allow",
                "Action": [
                    "secretsmanager:GetSecretValue",
                    "secretsmanager:DescribeSecret",
                ],
                "Resource": secret_arns
            },
            {
                "Sid": "ECRImagePull",
                "Effect": "Allow",
                "Action": [
                    "ecr:GetAuthorizationToken",
                    "ecr:BatchGetImage",
                    "ecr:GetDownloadUrlForLayer",
                    "ecr:BatchCheckLayerAvailability",
                    "ecr:DescribeRepositories",
                    "ecr:ListImages",
                    "ecr:DescribeImages"
                ],
                "Resource": "*"
            },
            {
                "Sid": "LogsAccess",
                "Effect": "Allow",
                "Action": [
                    "logs:CreateLogGroup",
                    "logs:CreateLogStream",
                    "logs:PutLogEvents",
                    "logs:DescribeLogGroups",
                    "logs:DescribeLogStreams"
                ],
                "Resource": [
                    f"arn:aws:logs:{region}:{accountId}:log-group:/aws/bedrock-agentcore/*",
                    f"arn:aws:logs:{region}:{accountId}:log-group:/aws/bedrock-agentcore/*:log-stream:*"
                ]
            },
            {
                "Sid": "CloudWatchMetricsAndXRay",
                "Effect": "Allow",
                "Action": [
                    "cloudwatch:PutMetricData",
                    "xray:PutTraceSegments",
                    "xray:PutTelemetryRecords",
                    "xray:PutAttributes",
                    "xray:GetSamplingRules",
                    "xray:GetSamplingTargets",
                ],
                "Resource": "*"
            },
            {
                "Sid": "VpcNetworkInterface",
                "Effect": "Allow",
                "Action": [
                    "ec2:CreateNetworkInterface",
                    "ec2:CreateNetworkInterfacePermission",
                    "ec2:DeleteNetworkInterface",
                    "ec2:DescribeNetworkInterfaces",
                    "ec2:DescribeSubnets",
                    "ec2:DescribeSecurityGroups",
                    "ec2:DescribeVpcs",
                    "ec2:AssignPrivateIpAddresses",
                    "ec2:UnassignPrivateIpAddresses",
                ],
                "Resource": "*"
            }
        ]
    }

    return _upsert_managed_policy(
        accountId, policy_name, policy_document, policy_description
    )


def create_bedrock_agentcore_invoke_policy(config):
    """Invoke/list Agent Runtimes + Gateway (split for PolicySize quota).

    Includes this project's runtime plus remote MCP runtimes
    (use-vault / search-note / korea-weather / last30days / youtube-advisor / agentic-work-context)
    from ``_project_agent_runtime_resource_arns``.
    """
    account_id = config["accountId"]
    project_name = config.get("projectName", "agentcore")
    gateway_region = config.get(
        "agentcore_websearch_gateway_region",
        config.get("agentcore_gateway_region", "us-west-2"),
    )
    runtime_resource_arns = _project_agent_runtime_resource_arns(config)

    policy_document = {
        "Version": "2012-10-17",
        "Statement": [
            {
                "Sid": "InvokeAgentCoreGatewayAndWebSearch",
                "Effect": "Allow",
                "Action": [
                    "bedrock-agentcore:InvokeGateway",
                    "bedrock-agentcore:InvokeWebSearch",
                ],
                "Resource": [
                    f"arn:aws:bedrock-agentcore:{gateway_region}:{account_id}:gateway/*",
                    (
                        f"arn:aws:bedrock-agentcore:{gateway_region}:"
                        f"aws:tool/web-search.v1"
                    ),
                ],
            },
            {
                # ListGateways is account-scoped; IAM requires Resource "*".
                "Sid": "ListAgentCoreGateways",
                "Effect": "Allow",
                "Action": [
                    "bedrock-agentcore:ListGateways",
                    "bedrock-agentcore-control:ListGateways",
                ],
                "Resource": ["*"],
            },
            {
                # ListAgentRuntimes is account-scoped; IAM requires Resource "*".
                "Sid": "ListAgentRuntimes",
                "Effect": "Allow",
                "Action": [
                    "bedrock-agentcore:ListAgentRuntimes",
                    "bedrock-agentcore-control:ListAgentRuntimes",
                ],
                "Resource": ["*"],
            },
            {
                "Sid": "GetAndInvokeAgentRuntime",
                "Effect": "Allow",
                "Action": [
                    "bedrock-agentcore:GetAgentRuntime",
                    "bedrock-agentcore-control:GetAgentRuntime",
                    "bedrock-agentcore:InvokeAgentRuntime",
                    "bedrock-agentcore:InvokeAgentRuntimeWithWebResponse",
                ],
                "Resource": runtime_resource_arns,
            },
            {
                "Sid": "GetAgentCoreGateway",
                "Effect": "Allow",
                "Action": [
                    "bedrock-agentcore:GetGateway",
                    "bedrock-agentcore-control:GetGateway",
                ],
                "Resource": [
                    f"arn:aws:bedrock-agentcore:{gateway_region}:{account_id}:gateway/*",
                ],
            },
        ],
    }
    ops_agent_space_id = (config.get("ops_agent_space_id") or "").strip()
    if ops_agent_space_id:
        ops_agent_region = config.get("ops_agent_region") or "us-east-1"
        policy_document["Statement"].append(
            {
                # ops_agent_tool.py: A2A calls to one AWS Ops Agent space.
                "Sid": "CallAwsOpsAgent",
                "Effect": "Allow",
                "Action": [
                    "aidevops:CreateChat",
                    "aidevops:SendMessage",
                    "aidevops:CreateBacklogTask",
                    "aidevops:GetBacklogTask",
                    "aidevops:ListBacklogTasks",
                ],
                "Resource": [
                    f"arn:aws:aidevops:{ops_agent_region}:{account_id}:agentspace/{ops_agent_space_id}",
                ],
            }
        )
    return _upsert_managed_policy(
        account_id,
        f"AmazonBedrockAgentCoreRuntimeInvokeFor{project_name}",
        policy_document,
        f"Invoke/list Agent Runtimes and Gateway for AgentCore ({project_name})",
    )


def create_bedrock_agentcore_storage_policy(config):
    """S3 / S3 Files / deny-sensitive statements (split for PolicySize quota)."""
    region = config["region"]
    account_id = config["accountId"]
    project_name = config.get("projectName", "agentcore")
    bucket_arns, object_arns, list_prefixes, deny_object_arns = (
        _project_s3_resource_arns(config)
    )
    denied_secret_arns = _runtime_denied_secret_resource_arns(config)

    statements = [
        {
            # Tenant code runs inside this role; invoking the runtime itself would
            # let it pass any user_id / session id. ECS is the only caller.
            "Sid": "DenySelfInvokeAgentRuntime",
            "Effect": "Deny",
            "Action": [
                "bedrock-agentcore:InvokeAgentRuntime",
                "bedrock-agentcore:InvokeAgentRuntimeWithWebResponse",
            ],
            "Resource": _self_runtime_resource_arns(config),
        },
        {
            # Defense in depth: never allow LiteLLM master / signing keys
            # even if a broader Allow is attached later.
            "Sid": "DenySensitiveSecrets",
            "Effect": "Deny",
            "Action": [
                "secretsmanager:GetSecretValue",
                "secretsmanager:DescribeSecret",
                "secretsmanager:PutSecretValue",
                "secretsmanager:UpdateSecret",
                "secretsmanager:DeleteSecret",
            ],
            "Resource": denied_secret_arns,
        },
        {
            # OAuth tokens (Notion / Drive / Canva) and per-user settings live in
            # this table and are for the ECS task role only. The runtime executes
            # LLM-controlled code.
            "Sid": "DenyOAuthTokenTable",
            "Effect": "Deny",
            "Action": "dynamodb:*",
            "Resource": [
                f"arn:aws:dynamodb:{config['region']}:{config['accountId']}:"
                f"table/{config.get('projectName', 'agentcore')}-oauth-tokens",
                f"arn:aws:dynamodb:{config['region']}:{config['accountId']}:"
                f"table/{config.get('projectName', 'agentcore')}-oauth-tokens/*",
            ],
        },
        {
            "Sid": "ProjectS3BucketMeta",
            "Effect": "Allow",
            "Action": [
                "s3:GetBucketLocation",
            ],
            "Resource": bucket_arns,
        },
        {
            # List only CF-shared prefixes used by Runtime tools.
            "Sid": "ProjectS3ListAllowedPrefixes",
            "Effect": "Allow",
            "Action": [
                "s3:ListBucket",
            ],
            "Resource": bucket_arns,
            "Condition": {
                "StringLike": {
                    "s3:prefix": list_prefixes,
                }
            },
        },
        {
            "Sid": "ProjectS3Objects",
            "Effect": "Allow",
            "Action": [
                "s3:GetObject",
                "s3:PutObject",
                "s3:DeleteObject",
            ],
            "Resource": object_arns,
        },
        {
            # LangGraph checkpoints (chat.py / checkpoint_s3.py). Get/Put only and
            # no s3:ListBucket, so one session cannot enumerate other sessions.
            "Sid": "ProjectS3Checkpoints",
            "Effect": "Allow",
            "Action": ["s3:GetObject", "s3:PutObject"],
            "Resource": [f"{arn}/checkpoints/*" for arn in bucket_arns],
        },
        {
            # Block S3 API access to app-data (tasks.db, virtual keys) and
            # session store. Checkpoints still work via s3files: ClientMount.
            "Sid": "DenySensitiveS3Prefixes",
            "Effect": "Deny",
            "Action": [
                "s3:GetObject",
                "s3:GetObjectVersion",
                "s3:PutObject",
                "s3:DeleteObject",
                "s3:DeleteObjectVersion",
            ],
            "Resource": deny_object_arns,
        },
    ]

    session_bucket = (config.get("s3_session_bucket") or "").strip()
    if session_bucket:
        statements.append(
            {
                "Sid": "ProjectS3SessionBucketList",
                "Effect": "Allow",
                "Action": ["s3:ListBucket", "s3:GetBucketLocation"],
                "Resource": [f"arn:aws:s3:::{session_bucket}"],
            }
        )

    # s3BucketMount runs with this role. ``aws:AgentCoreRuntimeSourceSid`` is the
    # invoking session id, so IAM itself confines the mount to users/{sid}/.
    session_bucket = _session_bucket(config)
    statements.extend(
        [
            {
                "Sid": "SessionMountList",
                "Effect": "Allow",
                "Action": "s3:ListBucket",
                "Resource": f"arn:aws:s3:::{session_bucket}",
                "Condition": {
                    "StringLike": {
                        "s3:prefix": [
                            "users/${aws:AgentCoreRuntimeSourceSid}/*",
                            "users/${aws:AgentCoreRuntimeSourceSid}",
                        ]
                    }
                },
            },
            {
                "Sid": "SessionMountObjects",
                "Effect": "Allow",
                "Action": [
                    "s3:GetObject",
                    "s3:PutObject",
                    "s3:AbortMultipartUpload",
                    "s3:DeleteObject",
                ],
                "Resource": (
                    f"arn:aws:s3:::{session_bucket}/users/"
                    "${aws:AgentCoreRuntimeSourceSid}/*"
                ),
            },
        ]
    )

    # businfo skill: Athena query + Glue partitions + data/results S3.
    businfo_bucket = f"businfo-{account_id}-{region}"
    athena_results_bucket = f"aws-athena-query-results-{account_id}-{region}"
    statements.extend(
        [
            {
                "Sid": "BusinfoS3List",
                "Effect": "Allow",
                "Action": [
                    "s3:ListBucket",
                    "s3:GetBucketLocation",
                ],
                "Resource": [f"arn:aws:s3:::{businfo_bucket}"],
            },
            {
                "Sid": "BusinfoS3Objects",
                "Effect": "Allow",
                "Action": ["s3:GetObject"],
                "Resource": [f"arn:aws:s3:::{businfo_bucket}/*"],
            },
            {
                "Sid": "AthenaResultsS3List",
                "Effect": "Allow",
                "Action": [
                    "s3:ListBucket",
                    "s3:GetBucketLocation",
                ],
                "Resource": [f"arn:aws:s3:::{athena_results_bucket}"],
            },
            {
                "Sid": "AthenaResultsS3Objects",
                "Effect": "Allow",
                "Action": [
                    "s3:GetObject",
                    "s3:PutObject",
                    "s3:AbortMultipartUpload",
                ],
                "Resource": [f"arn:aws:s3:::{athena_results_bucket}/*"],
            },
            {
                "Sid": "BusinfoAthenaAccess",
                "Effect": "Allow",
                "Action": [
                    "athena:StartQueryExecution",
                    "athena:GetQueryExecution",
                    "athena:GetQueryResults",
                    "athena:StopQueryExecution",
                    "athena:GetWorkGroup",
                ],
                "Resource": "*",
            },
            {
                "Sid": "BusinfoGlueAccess",
                "Effect": "Allow",
                "Action": [
                    "glue:GetDatabase",
                    "glue:GetDatabases",
                    "glue:GetTable",
                    "glue:GetTables",
                    "glue:GetPartition",
                    "glue:GetPartitions",
                    "glue:BatchGetPartition",
                    "glue:CreatePartition",
                    "glue:BatchCreatePartition",
                ],
                "Resource": "*",
            },
        ]
    )

    policy_name = f"AmazonBedrockAgentCoreRuntimeStorageFor{project_name}"
    policy_document = {
        "Version": "2012-10-17",
        "Statement": statements,
    }
    return _upsert_managed_policy(
        account_id,
        policy_name,
        policy_document,
        f"S3/S3 Files and deny rules for AgentCore Runtime ({project_name})",
    )
def create_bedrock_agentcore_ops_readonly_policy(config):
    """Read-only AWS access for the qa-adviser skill (ECS / ELB / Logs / CloudFront).

    Separate managed policy so the core and storage policies stay under the
    6144-byte PolicySize quota. Read/describe only: no mutating actions.
    Secrets remain blocked by the explicit Deny in the storage policy.
    """
    account_id = config["accountId"]
    project_name = config.get("projectName", "agentcore")

    policy_document = {
        "Version": "2012-10-17",
        "Statement": [
            {
                "Sid": "QaAdviserEcsRead",
                "Effect": "Allow",
                "Action": [
                    "ecs:DescribeClusters",
                    "ecs:DescribeServices",
                    "ecs:DescribeTasks",
                    "ecs:DescribeTaskDefinition",
                    "ecs:ListClusters",
                    "ecs:ListServices",
                    "ecs:ListTasks",
                ],
                "Resource": "*",
            },
            {
                "Sid": "QaAdviserElbRead",
                "Effect": "Allow",
                "Action": [
                    "elasticloadbalancing:DescribeLoadBalancers",
                    "elasticloadbalancing:DescribeTargetGroups",
                    "elasticloadbalancing:DescribeTargetHealth",
                    "elasticloadbalancing:DescribeListeners",
                ],
                "Resource": "*",
            },
            {
                "Sid": "QaAdviserDeployInfoRead",
                "Effect": "Allow",
                "Action": [
                    "cloudfront:GetDistribution",
                    "cloudfront:ListDistributions",
                    "ecr:DescribeRepositories",
                    "ecr:DescribeImages",
                    "ecr:ListImages",
                ],
                "Resource": "*",
            },
        ],
    }
    return _upsert_managed_policy(
        account_id,
        f"AmazonBedrockAgentCoreRuntimeOpsReadFor{project_name}",
        policy_document,
        f"Read-only ECS/ELB/Logs/CloudFront for qa-adviser ({project_name})",
    )


def attach_policy_to_role(role_name, policy_arn):
    """Attach policy to IAM role"""
    try:
        iam_client = boto3.client('iam')
        
        # Attach policy to role
        response = iam_client.attach_role_policy(
            RoleName=role_name,
            PolicyArn=policy_arn
        )
        print(f"? Policy attached successfully: {policy_arn}")
        return True
        
    except Exception as e:
        print(f"Policy attachment failed: {e}")
        return False

def create_trust_policy_for_bedrock(config):
    """Trust policy for AgentCore Runtime: service principal only + confused-deputy guards.

    Does not trust account root. SourceArn is limited to this project's runtime name.
    """
    account_id = config["accountId"]
    region = config["region"]
    project_name = config.get("projectName", "agentcore")
    runtime_name = agent_runtime_name(project_name)
    source_arns = [
        f"arn:aws:bedrock-agentcore:{region}:{account_id}:runtime/{runtime_name}",
        f"arn:aws:bedrock-agentcore:{region}:{account_id}:runtime/{runtime_name}-*",
    ]
    agent_runtime_arn = (config.get("agent_runtime_arn") or "").strip()
    if agent_runtime_arn and agent_runtime_arn not in source_arns:
        source_arns.append(agent_runtime_arn)

    return {
        "Version": "2012-10-17",
        "Statement": [
            {
                "Sid": "AssumeRolePolicy",
                "Effect": "Allow",
                "Principal": {
                    "Service": "bedrock-agentcore.amazonaws.com"
                },
                "Action": "sts:AssumeRole",
                "Condition": {
                    "StringEquals": {
                        "aws:SourceAccount": account_id,
                    },
                    "ArnLike": {
                        "aws:SourceArn": source_arns,
                    },
                },
            }
        ],
    }


def create_bedrock_agentcore_role(config):
    """Create IAM role for Bedrock AgentCore MCP access"""
    projectName = config.get('projectName', 'agentcore')
    role_name = f"AmazonBedrockAgentCoreRuntimeRoleFor{projectName}"
    policy_arn = create_bedrock_agentcore_policy(config)
    
    if not policy_arn:
        print("Role creation aborted due to policy creation failure")
        return None

    invoke_policy_arn = create_bedrock_agentcore_invoke_policy(config)
    if not invoke_policy_arn:
        print("Role creation aborted due to invoke policy creation failure")
        return None

    storage_policy_arn = create_bedrock_agentcore_storage_policy(config)
    if not storage_policy_arn:
        print("Role creation aborted due to storage policy creation failure")
        return None

    ops_policy_arn = create_bedrock_agentcore_ops_readonly_policy(config)
    if not ops_policy_arn:
        print("Role creation aborted due to ops read-only policy creation failure")
        return None

    policy_arns = [
        policy_arn,
        invoke_policy_arn,
        storage_policy_arn,
        ops_policy_arn,
    ]

    try:
        iam_client = boto3.client('iam')

        # Check if role already exists
        try:
            existing_role = iam_client.get_role(RoleName=role_name)
            print(f"Existing role found: {existing_role['Role']['Arn']}")
            
            # Update trust policy
            trust_policy = create_trust_policy_for_bedrock(config)
            iam_client.update_assume_role_policy(
                RoleName=role_name,
                PolicyDocument=json.dumps(trust_policy)
            )
            print("? Trust policy updated successfully")
            
            # Attach policies (core + invoke + storage + ops; PolicySize quota)
            for arn in policy_arns:
                attach_policy_to_role(role_name, arn)

            return existing_role['Role']['Arn']
            
        except iam_client.exceptions.NoSuchEntityException:
            # Create new role
            trust_policy = create_trust_policy_for_bedrock(config)
            
            response = iam_client.create_role(
                RoleName=role_name,
                AssumeRolePolicyDocument=json.dumps(trust_policy),
                Description="Role for Bedrock AgentCore MCP access"
            )
            print(f"? New role created: {response['Role']['Arn']}")
            
            for arn in policy_arns:
                attach_policy_to_role(role_name, arn)

            return response['Role']['Arn']
            
    except Exception as e:
        print(f"Role creation failed: {e}")
        return None

def create_iam_policies():
    """Create IAM policies and roles"""
    print(f"\n{'='*60}")
    print("Creating IAM policies and roles")
    print(f"{'='*60}")
    
    try:
        config = load_config()
        
        # Role step creates/updates core + invoke + storage + ops policies.
        print("\n1. Creating Bedrock AgentCore role and policies...")
        role_arn = create_bedrock_agentcore_role(config)
        
        if not role_arn:
            print("Role creation failed")
            return False
        
        # Update AgentCore configuration
        print("\n2. Updating AgentCore configuration...")
        update_config('agent_runtime_role', role_arn)
        print(f"? AgentCore configuration updated: {role_arn}")
        
        print("\n? IAM policies and roles creation completed")
        return True
        
    except Exception as e:
        print(f"Error creating IAM policies: {e}")
        return False

# ============================================================================
# Bedrock Guardrail Creation Functions
# ============================================================================

def guardrail_name(project_name: str) -> str:
    """Return Bedrock Guardrail name for the project."""
    safe_name = project_name.replace("_", "-").lower()
    return f"guardrail-for-{safe_name}"


def _guardrail_profile_for_region(region: str) -> str:
    """Return the Bedrock Guardrail cross-Region profile id for a source region."""
    if region.startswith("us-gov-"):
        return "us-gov.guardrail.v1:0"
    if region.startswith("us-"):
        return "us.guardrail.v1:0"
    if region == "eu-west-2":
        return "uk.guardrail.v1:0"
    if region.startswith("eu-") or region == "il-central-1":
        return "eu.guardrail.v1:0"
    if region.startswith("ca-"):
        return "ca.guardrail.v1:0"
    if region == "ap-southeast-2":
        # AU profile is also valid; APAC profile covers ap-southeast-2 as well.
        return "apac.guardrail.v1:0"
    if (
        region.startswith("ap-")
        or region.startswith("me-")
        or region.startswith("af-")
    ):
        return "apac.guardrail.v1:0"
    # Fallback: US profile is the most widely available.
    return "us.guardrail.v1:0"


def _bedrock_guardrail_content_policy() -> dict:
    """Content filters (STANDARD tier): sexual content + prompt attacks."""
    return {
        "filtersConfig": [
            {
                "type": "SEXUAL",
                "inputStrength": "HIGH",
                "outputStrength": "HIGH",
                "inputAction": "BLOCK",
                "outputAction": "BLOCK",
                "inputModalities": ["TEXT"],
                "outputModalities": ["TEXT"],
            },
            {
                "type": "PROMPT_ATTACK",
                "inputStrength": "HIGH",
                "outputStrength": "NONE",
                "inputAction": "BLOCK",
                "outputAction": "NONE",
                "inputModalities": ["TEXT"],
            },
        ],
        "tierConfig": {"tierName": "STANDARD"},
    }


def _find_guardrail_by_name(bedrock_client, name: str) -> dict | None:
    """Return guardrail summary matching name, or None."""
    next_token = None
    while True:
        kwargs = {"maxResults": 100}
        if next_token:
            kwargs["nextToken"] = next_token
        response = bedrock_client.list_guardrails(**kwargs)
        for guardrail in response.get("guardrails", []):
            if guardrail.get("name") == name:
                return guardrail
        next_token = response.get("nextToken")
        if not next_token:
            break
    return None


def create_bedrock_guardrail() -> bool:
    """Create or update Amazon Bedrock Guardrail for input safety."""
    print(f"\n{'='*60}")
    print("Creating/updating Amazon Bedrock Guardrail")
    print(f"{'='*60}")

    try:
        config = load_config()
        region = config.get("region")
        project_name = config.get("projectName", "langgraph-runtime")
        if not region:
            print("Error: region not found in config.json")
            return False

        name = guardrail_name(project_name)
        description = (
            f"Content safety guardrail for {project_name}: "
            "blocks sexual content and prompt attacks in user input."
        )
        blocked_input_message = (
            "요청이 안전 정책에 의해 차단되었습니다. "
            "성적 표현 또는 프롬프트 공격이 감지되었습니다."
        )
        blocked_output_message = (
            "응답이 안전 정책에 의해 차단되었습니다."
        )
        content_policy = _bedrock_guardrail_content_policy()
        profile_id = _guardrail_profile_for_region(region)
        cross_region_config = {"guardrailProfileIdentifier": profile_id}

        bedrock_client = boto3.client("bedrock", region_name=region)
        existing = _find_guardrail_by_name(bedrock_client, name)

        if existing:
            guardrail_id = existing["id"]
            print(f"Existing guardrail found: {name} ({guardrail_id})")
            response = bedrock_client.update_guardrail(
                guardrailIdentifier=guardrail_id,
                name=name,
                description=description,
                contentPolicyConfig=content_policy,
                crossRegionConfig=cross_region_config,
                blockedInputMessaging=blocked_input_message,
                blockedOutputsMessaging=blocked_output_message,
            )
            print(f"? Guardrail updated: version {response.get('version', 'DRAFT')}")
        else:
            print(f"Creating guardrail: {name}")
            response = bedrock_client.create_guardrail(
                name=name,
                description=description,
                contentPolicyConfig=content_policy,
                crossRegionConfig=cross_region_config,
                blockedInputMessaging=blocked_input_message,
                blockedOutputsMessaging=blocked_output_message,
            )
            guardrail_id = response["guardrailId"]
            print(f"? Guardrail created: {guardrail_id}")

        guardrail_arn = response.get("guardrailArn") or existing.get("arn", "")
        guardrail_version = "DRAFT"

        update_config("guardrail_id", guardrail_id)
        update_config("guardrail_version", guardrail_version)
        update_config("guardrail_arn", guardrail_arn)
        update_config("guardrail_name", name)
        update_config("guardrail_tier", "STANDARD")
        update_config("guardrail_profile", profile_id)

        print(f"? Guardrail configuration saved to config.json")
        print(f"  - guardrail_id: {guardrail_id}")
        print(f"  - guardrail_version: {guardrail_version}")
        print(f"  - guardrail_name: {name}")
        print(f"  - guardrail_tier: STANDARD")
        print(f"  - guardrail_profile: {profile_id}")
        print("  - filters: SEXUAL (HIGH), PROMPT_ATTACK (HIGH)")
        return True
    except ClientError as e:
        print(f"Error creating/updating Bedrock Guardrail: {e}")
        return False
    except Exception as e:
        print(f"Error creating/updating Bedrock Guardrail: {e}")
        return False

# ============================================================================
# Docker Build and ECR Push Functions
# ============================================================================

def check_aws_cli():
    """Check if AWS CLI is installed."""
    if not shutil.which("aws"):
        print("Error: AWS CLI is not installed")
        return False
    return True

def check_aws_credentials():
    """Check AWS credentials."""
    try:
        sts = boto3.client("sts")
        sts.get_caller_identity()
        return True
    except NoCredentialsError:
        print("Error: AWS credentials are not configured properly")
        return False
    except Exception as e:
        print(f"Error: Failed to verify AWS credentials: {e}")
        return False

DOCKER_MIN_FREE_MB = 2048
DOCKER_REQUIRED_FREE_MB = 1024


def ensure_ecr_repository(ecr_client, repository_name, region):
    """Check if ECR repository exists, create if it doesn't."""
    try:
        ecr_client.describe_repositories(repositoryNames=[repository_name])
        print(f"Repository {repository_name} exists.")
        return True
    except ClientError as e:
        if e.response['Error']['Code'] == 'RepositoryNotFoundException':
            print(f"Repository {repository_name} does not exist. Creating it...")
            try:
                ecr_client.create_repository(repositoryName=repository_name)
                print(f"Repository {repository_name} created successfully.")
                return True
            except Exception as create_error:
                print(f"Error: Failed to create repository: {create_error}")
                return False
        else:
            print(f"Error: Failed to check repository: {e}")
            return False


def _filesystem_free_mb(path: str) -> int:
    try:
        return shutil.disk_usage(path).free // (1024 * 1024)
    except OSError:
        return -1


def _docker_data_root() -> str:
    try:
        result = subprocess.run(
            ["docker", "info", "--format", "{{.DockerRootDir}}"],
            capture_output=True,
            text=True,
            timeout=30,
            check=False,
        )
        if result.returncode == 0 and result.stdout.strip():
            return result.stdout.strip()
    except Exception:
        pass
    return "/var/lib/docker"


def _print_disk_usage(label: str, path: str) -> int:
    free_mb = _filesystem_free_mb(path)
    if free_mb >= 0:
        print(f"  {label}: {free_mb} MB free ({path})", flush=True)
    return free_mb


def cleanup_docker_resources() -> None:
    """Remove unused Docker data to reclaim disk space before build."""
    print("===== Cleaning Up Docker Resources =====", flush=True)
    for cmd, label in [
        (["docker", "builder", "prune", "-af"], "BuildKit cache"),
        (["docker", "image", "prune", "-af"], "Unused images"),
        (["docker", "container", "prune", "-f"], "Stopped containers"),
        (["docker", "volume", "prune", "-f"], "Unused volumes"),
    ]:
        try:
            result = subprocess.run(cmd, capture_output=True, text=True, timeout=300, check=False)
            if result.returncode == 0:
                output = (result.stdout or result.stderr).strip().splitlines()
                detail = output[-1] if output else "done"
                print(f"  ? Pruned {label}: {detail}", flush=True)
            else:
                err = (result.stderr or result.stdout).strip()
                print(f"  Warning: Failed to prune {label}: {err}", flush=True)
        except Exception as e:
            print(f"  Warning: Failed to prune {label}: {e}", flush=True)


def ensure_docker_disk_space(min_free_mb: int = DOCKER_MIN_FREE_MB) -> bool:
    """Ensure enough free disk space for Docker build; prune if needed."""
    print("===== Checking Docker Disk Space =====", flush=True)
    docker_root = _docker_data_root()
    root_free = _print_disk_usage("Root filesystem", "/")
    docker_free = _print_disk_usage("Docker data directory", docker_root)
    free_mb = min(root_free, docker_free) if root_free >= 0 and docker_free >= 0 else max(root_free, docker_free)

    if free_mb >= min_free_mb:
        print(f"  ? Sufficient disk space ({free_mb} MB >= {min_free_mb} MB)", flush=True)
        return True

    print(
        f"  Warning: Low disk space ({free_mb} MB free, need ~{min_free_mb} MB). "
        "Attempting Docker cleanup...",
        flush=True,
    )
    cleanup_docker_resources()

    root_free = _print_disk_usage("Root filesystem after cleanup", "/")
    docker_free = _print_disk_usage("Docker data directory after cleanup", docker_root)
    free_mb = min(root_free, docker_free) if root_free >= 0 and docker_free >= 0 else max(root_free, docker_free)

    if free_mb >= DOCKER_REQUIRED_FREE_MB:
        print(f"  ? Disk space available after cleanup ({free_mb} MB)", flush=True)
        return True

    print("Error: Not enough disk space for Docker build.", flush=True)
    print("  CloudShell and similar environments have limited storage.", flush=True)
    print("  Manual cleanup options:", flush=True)
    print("    docker system prune -af", flush=True)
    print("    rm -rf ~/.cache/pip ~/.npm /tmp/*", flush=True)
    print("  Or build elsewhere and rerun the root installer with --skip-docker-build.", flush=True)
    return False


def remove_local_docker_images(image_refs: list[str]) -> None:
    """Delete local image tags after a successful push to free disk space."""
    unique_refs = []
    for ref in image_refs:
        if ref and ref not in unique_refs:
            unique_refs.append(ref)
    if not unique_refs:
        return

    print("===== Removing Local Docker Images =====", flush=True)
    subprocess.run(
        ["docker", "rmi", "-f", *unique_refs],
        capture_output=True,
        text=True,
        check=False,
    )
    cleanup_docker_resources()


def check_docker_daemon(timeout: int = 30) -> bool:
    """Verify Docker daemon is reachable before build/push."""
    print("===== Checking Docker Daemon =====", flush=True)

    def _reachable() -> tuple[bool, str]:
        try:
            result = subprocess.run(
                ["docker", "info"],
                capture_output=True,
                text=True,
                timeout=timeout,
                check=False,
            )
            if result.returncode == 0:
                return True, ""
            return False, (result.stderr or result.stdout).strip()
        except subprocess.TimeoutExpired:
            return False, f"docker info timed out after {timeout}s"
        except Exception as e:
            return False, str(e)

    ok, detail = _reachable()
    if ok:
        print("  ? Docker daemon is running", flush=True)
        return True

    print(f"  Docker daemon not reachable: {detail}", flush=True)
    print("  Attempting to start Docker service...", flush=True)
    for cmd in (
        ["systemctl", "start", "docker"],
        ["sudo", "systemctl", "start", "docker"],
        ["service", "docker", "start"],
        ["sudo", "service", "docker", "start"],
    ):
        try:
            started = subprocess.run(
                cmd,
                capture_output=True,
                text=True,
                timeout=60,
                check=False,
            )
            if started.returncode == 0:
                print(f"  Started Docker via: {' '.join(cmd)}", flush=True)
                break
        except Exception:
            continue

    time.sleep(2)
    ok, detail = _reachable()
    if ok:
        print("  ? Docker daemon is running", flush=True)
        return True

    print(f"Error: Docker daemon is not available: {detail}")
    print(
        "  On Amazon Linux / EC2, run:\n"
        "    sudo dnf install -y docker   # or: sudo yum install -y docker\n"
        "    sudo systemctl start docker && sudo systemctl enable docker\n"
        "    sudo usermod -aG docker $USER && newgrp docker\n"
        "    docker info\n"
        "  Or build elsewhere, push to ECR, then rerun with --skip-docker-build."
    )
    return False

def docker_login(account_id, region):
    """Login to AWS ECR using Docker."""
    ecr_registry = f"{account_id}.dkr.ecr.{region}.amazonaws.com"

    try:
        print(f"  Logging in to {ecr_registry}...", flush=True)
        login_result = subprocess.run(
            ["aws", "ecr", "get-login-password", "--region", region],
            capture_output=True,
            text=True,
            check=False,
            timeout=60,
        )
        if login_result.returncode != 0:
            print(f"Error: Failed to get ECR login password: {login_result.stderr.strip()}")
            return False

        docker_login_result = subprocess.run(
            ["docker", "login", "--username", "AWS", "--password-stdin", ecr_registry],
            input=login_result.stdout,
            capture_output=True,
            text=True,
            check=False,
            timeout=120,
        )
        if docker_login_result.returncode != 0:
            err = docker_login_result.stderr.strip() or docker_login_result.stdout.strip()
            print(f"Error: Docker login failed: {err}")
            return False

        login_msg = docker_login_result.stdout.strip() or docker_login_result.stderr.strip()
        if login_msg:
            print(f"  {login_msg}", flush=True)
        print("  ? ECR login successful", flush=True)
        return True

    except subprocess.TimeoutExpired:
        print("Error: Docker login timed out. Ensure Docker Desktop is running and responsive.")
        return False
    except Exception as e:
        print(f"Error: Failed to login to ECR: {e}")
        return False

def _host_is_arm64() -> bool:
    return os.uname().machine.lower() in ("aarch64", "arm64")


def build_and_push_arm64_image(
    local_tag: str,
    ecr_uri: str,
    build_context: str,
    build_args: dict[str, str] | None = None,
) -> bool:
    """Build an ARM64 image and push it to ECR (native build on ARM64 hosts only)."""
    if not _host_is_arm64():
        print("Error: AgentCore requires linux/arm64 images.", flush=True)
        print(f"  Current host architecture: {os.uname().machine}", flush=True)
        print("  Build on an ARM64 EC2 instance (e.g. t4g, m7g) and retry.", flush=True)
        return False

    dockerfile = os.path.join(build_context, "runtime_agent", "langgraph", "Dockerfile")
    build_command = [
        "docker",
        "build",
        "--platform",
        "linux/arm64",
        "--provenance=false",
        "--sbom=false",
        "-f",
        dockerfile,
        "-t",
        local_tag,
        build_context,
    ]
    if build_args:
        for key, value in build_args.items():
            build_command.extend(["--build-arg", f"{key}={value}"])
    if not run_docker_command(
        build_command,
        "Building Docker Image",
    ):
        return False
    if not run_docker_command(
        ["docker", "tag", local_tag, ecr_uri],
        "Tagging for ECR Repository",
    ):
        return False
    return run_docker_command(
        ["docker", "push", ecr_uri],
        "Pushing Image to ECR Repository",
    )


def run_docker_command(command, description):
    """Run Docker command with live output (plain BuildKit progress)."""
    print(f"===== {description} =====", flush=True)
    print(f"  $ {' '.join(command)}", flush=True)
    env = {**os.environ, "DOCKER_BUILDKIT": "1", "BUILDKIT_PROGRESS": "plain"}
    try:
        result = subprocess.run(
            command,
            env=env,
            check=False,
        )
        if result.returncode != 0:
            print(f"Error: {description} failed (exit {result.returncode})", flush=True)
            if command and command[0] == "docker" and "build" in command:
                print(
                    "  If the build log shows 'exec format error', use an ARM64 EC2 instance "
                    "(e.g. t4g, m7g).",
                    flush=True,
                )
                print(
                    "  If the build log shows 'no space left on device', run "
                    "'docker system prune -af' and retry.",
                    flush=True,
                )
            return False
        return True
    except Exception as e:
        print(f"Error: {description} failed: {e}", flush=True)
        return False

def push_to_ecr():
    """Build Docker image and push to ECR"""
    print(f"\n{'='*60}")
    print("Building Docker image and pushing to ECR")
    print(f"{'='*60}")
    
    try:
        # Use current time as tag
        timestamp = datetime.now().strftime("%Y%m%d%H%M%S")
        
        # Load config
        config = load_config()
        aws_account_id = config.get("accountId")
        aws_region = config.get("region")
        project_name = config.get("projectName")
        
        if not all([aws_account_id, aws_region, project_name]):
            print("Error: Missing required configuration in config.json")
            print("Required: accountId, region, projectName")
            return False
        
        # Construct ECR repository name (fixed; do not use shell cwd)
        build_context = runtime_build_context()
        ecr_repository = ecr_repository_name(config)
        print(f"BUILD_CONTEXT: {build_context}")
        print(f"ECR_REPOSITORY: {ecr_repository}")
        
        # Construct image tag and ECR URI
        image_tag = timestamp
        ecr_uri = f"{aws_account_id}.dkr.ecr.{aws_region}.amazonaws.com/{ecr_repository}:{image_tag}"
        
        # Display configuration
        print("===== Checking AWS Configuration =====")
        print(f"AWS Account ID: {aws_account_id}")
        print(f"AWS Region: {aws_region}")
        print(f"ECR Repository: {ecr_repository}")
        print(f"ECR URI: {ecr_uri}")
        
        # Check AWS CLI
        if not check_aws_cli():
            return False
        
        # Check AWS credentials
        print("===== Checking AWS Credentials =====")
        if not check_aws_credentials():
            return False
        
        # Check/create ECR repository
        print("===== Checking ECR Repository =====", flush=True)
        ecr_client = boto3.client("ecr", region_name=aws_region)
        if not ensure_ecr_repository(ecr_client, ecr_repository, aws_region):
            return False

        if not check_docker_daemon():
            return False

        if not ensure_docker_disk_space():
            return False

        print("===== AWS ECR Login =====", flush=True)
        if not docker_login(aws_account_id, aws_region):
            return False
        
        # Build Docker image
        print("Build output streams below (this may take several minutes)...", flush=True)
        local_tag = f"{ecr_repository}:{image_tag}"
        otel_service_name = f"{agent_runtime_name(project_name)}.DEFAULT"
        if not build_and_push_arm64_image(
            local_tag,
            ecr_uri,
            build_context,
            build_args={"OTEL_SERVICE_NAME": otel_service_name},
        ):
            return False
        
        # Complete
        print("===== Complete =====")
        print("Image has been successfully built and pushed to ECR.")
        print(f"Image URI: {ecr_uri}")

        remove_local_docker_images([local_tag, ecr_uri])
        
        # Store image tag in config for later use
        update_config('latest_image_tag', image_tag)
        update_config('ecr_repository', ecr_repository)
        
        return True
        
    except Exception as e:
        print(f"Error building and pushing Docker image: {e}")
        return False

# ============================================================================
# Agent Runtime Creation/Update Functions
# ============================================================================


def get_latest_image_tag(config):
    """Return the image tag to deploy for AgentCore.

    Prefer ``latest_image_tag`` written by the build that just finished. Falling
    back to an unpaginated ECR ``describe_images`` sort can pick a stale tag
    (seen: built 20260805172059 but runtime stayed on 20260805165556).
    """
    configured = (config.get("latest_image_tag") or "").strip()
    if configured:
        print(f"Using configured image tag: {configured}")
        return configured

    try:
        aws_region = config["region"]
        repository_name = ecr_repository_name(config)

        ecr_client = boto3.client("ecr", region_name=aws_region)
        images: list = []
        token = None
        while True:
            kwargs = {"repositoryName": repository_name, "maxResults": 100}
            if token:
                kwargs["nextToken"] = token
            response = ecr_client.describe_images(**kwargs)
            images.extend(response.get("imageDetails") or [])
            token = response.get("nextToken")
            if not token:
                break

        tagged = [img for img in images if img.get("imageTags")]
        if not tagged:
            print(f"Error: No tagged images found in repository {repository_name}")
            return None

        images_sorted = sorted(tagged, key=lambda x: x["imagePushedAt"], reverse=True)
        image_tag = images_sorted[0]["imageTags"][0]
        print(f"Latest image tag from ECR: {image_tag}")
        return image_tag

    except Exception as e:
        print(f"Error getting latest image tag: {e}")
        return None

def _load_application_config_file() -> dict:
    """Load application/config.json, returning {} when missing or invalid."""
    app_config_path = os.path.join(_repo_root(), "application", "config.json")
    try:
        with open(app_config_path, "r", encoding="utf-8") as f:
            return json.load(f)
    except (OSError, json.JSONDecodeError):
        return {}


def sync_ecs_app_config(app_config: dict) -> bool:
    """Push application config into the running ECS task as APP_CONFIG_JSON.

    Runtime installer updates local config files, but ECS Streamlit containers read
    APP_CONFIG_JSON from the task definition (via docker-entrypoint.sh). Without this
    sync, ECS keeps a stale or missing agent_runtime_arn after runtime create/update.
    """
    print(f"\n{'='*60}")
    print("Syncing ECS APP_CONFIG_JSON with agent_runtime_arn")
    print(f"{'='*60}")

    project_name = app_config.get("projectName") or ""
    aws_region = app_config.get("region") or ""
    agent_runtime_arn = app_config.get("agent_runtime_arn") or ""

    if not project_name or not aws_region:
        print("Warning: projectName/region missing; skipping ECS config sync")
        return True
    if not agent_runtime_arn:
        print("Warning: agent_runtime_arn missing; skipping ECS config sync")
        return True

    cluster_name = f"cluster-for-{project_name}"
    service_name = f"service-for-{project_name}"
    container_name = "app"

    try:
        ecs = boto3.client("ecs", region_name=aws_region)
        services = ecs.describe_services(cluster=cluster_name, services=[service_name])
        service_list = services.get("services") or []
        if not service_list or service_list[0].get("status") == "INACTIVE":
            print(
                f"  ECS service not found ({cluster_name}/{service_name}); "
                "skipping sync (UI may not be deployed yet)"
            )
            return True

        service = service_list[0]
        task_definition_arn = service.get("taskDefinition")
        if not task_definition_arn:
            print("Warning: ECS service has no task definition; skipping sync")
            return True

        task_def = ecs.describe_task_definition(taskDefinition=task_definition_arn)
        td = task_def["taskDefinition"]
        containers = td.get("containerDefinitions") or []
        if not containers:
            print("Warning: task definition has no containers; skipping sync")
            return True

        target = None
        for container in containers:
            if container.get("name") == container_name:
                target = container
                break
        if target is None:
            target = containers[0]
            print(
                f"  Warning: container '{container_name}' not found; "
                f"updating '{target.get('name')}' instead"
            )

        env_vars = list(target.get("environment") or [])
        config_json = json.dumps(app_config, ensure_ascii=False)
        updated = False
        for item in env_vars:
            if item.get("name") == "APP_CONFIG_JSON":
                item["value"] = config_json
                updated = True
                break
        if not updated:
            env_vars.append({"name": "APP_CONFIG_JSON", "value": config_json})
        target["environment"] = env_vars

        register_kwargs = {
            "family": td["family"],
            "containerDefinitions": containers,
            "requiresCompatibilities": td.get("requiresCompatibilities") or ["FARGATE"],
            "networkMode": td.get("networkMode") or "awsvpc",
            "cpu": td.get("cpu"),
            "memory": td.get("memory"),
        }
        for optional_key in (
            "executionRoleArn",
            "taskRoleArn",
            "volumes",
            "placementConstraints",
            "runtimePlatform",
            "ephemeralStorage",
            "proxyConfiguration",
            "ipcMode",
            "pidMode",
        ):
            if td.get(optional_key) is not None:
                register_kwargs[optional_key] = td[optional_key]

        response = ecs.register_task_definition(**register_kwargs)
        new_task_def_arn = response["taskDefinition"]["taskDefinitionArn"]
        print(f"  ? Registered task definition: {new_task_def_arn}")

        ecs.update_service(
            cluster=cluster_name,
            service=service_name,
            taskDefinition=new_task_def_arn,
            forceNewDeployment=True,
        )
        print(
            f"  ? Updated ECS service '{service_name}' with agent_runtime_arn "
            f"and forced new deployment"
        )
        print(f"  agent_runtime_arn: {agent_runtime_arn}")
        return True
    except ClientError as e:
        print(f"Warning: Failed to sync ECS APP_CONFIG_JSON: {e}")
        print("  Local config was updated; redeploy ECS or rerun root installer to apply.")
        return True
    except Exception as e:
        print(f"Warning: Failed to sync ECS APP_CONFIG_JSON: {e}")
        return True


def update_agentcore_json(agent_runtime_arn, image_tag=None):
    """Update config.json with agent runtime ARN and sync application + ECS config."""
    try:
        update_config('agent_runtime_arn', agent_runtime_arn)
        if image_tag:
            update_config('latest_image_tag', image_tag)
        print(f"? config.json updated with agent_runtime_arn: {agent_runtime_arn}")

        app_config_path = os.path.join(_repo_root(), "application", "config.json")
        app_config = _load_application_config_file()
        if os.path.isfile(app_config_path):
            app_config["agent_runtime_arn"] = agent_runtime_arn
            if image_tag:
                app_config["agent_latest_image_tag"] = image_tag
            with open(app_config_path, "w", encoding="utf-8") as f:
                json.dump(app_config, f, ensure_ascii=False, indent=2)
            print(f"? application/config.json synced (agent_latest_image_tag={image_tag})")

            sync_ecs_app_config(app_config)
        else:
            print("Warning: application/config.json not found; skipping ECS sync")
        return True
    except Exception as e:
        print(f"Error updating config.json: {e}")
        return False

SESSION_STORAGE_MOUNT_PATH = "/mnt/workspace"
# AgentCore substitutes {runtimeSessionId}; the ECS app derives it per user.
SESSION_MOUNT_PREFIX = "users/{runtimeSessionId}/"


def _session_bucket(config: dict) -> str:
    bucket = (config.get("s3_session_bucket") or config.get("s3_bucket") or "").strip()
    if bucket:
        return bucket
    return f"storage-for-{config.get('projectName', 'agentcore')}-{config['accountId']}-{config['region']}"


def session_storage_filesystem_configurations(config: dict):
    """Per-user S3 mount (AgentCore Runtime V2 ``s3BucketMount``).

    ``{runtimeSessionId}`` is replaced by AgentCore with the session id of the
    invoke. The ECS app uses one session id per user, so a session only ever
    sees ``users/{its id}/`` of the bucket.
    """
    return [
        {
            "s3BucketMount": {
                "bucket": _session_bucket(config),
                "prefix": SESSION_MOUNT_PREFIX,
                "mountPath": SESSION_STORAGE_MOUNT_PATH,
            }
        }
    ]


def agent_runtime_network_configuration(config: dict):
    """PUBLIC works with s3BucketMount; no NFS / VPC mount targets needed."""
    return {"networkMode": "PUBLIC"}


def verify_session_storage_config(client, agent_runtime_id: str, config: dict) -> bool:
    """Confirm the per-session S3 mount is configured on the agent runtime."""
    response = client.get_agent_runtime(agentRuntimeId=agent_runtime_id)
    filesystem_configs = response.get("filesystemConfigurations") or []
    for cfg in filesystem_configs:
        mount = cfg.get("s3BucketMount") or {}
        if (
            mount.get("mountPath") == SESSION_STORAGE_MOUNT_PATH
            and mount.get("prefix") == SESSION_MOUNT_PREFIX
        ):
            print(
                "? s3BucketMount verified: "
                f"bucket={mount.get('bucket')}, prefix={mount.get('prefix')}, "
                f"mountPath={mount.get('mountPath')}"
            )
            return True

    print(
        f"? s3BucketMount (prefix={SESSION_MOUNT_PREFIX}) not found in "
        f"filesystemConfigurations; {SESSION_STORAGE_MOUNT_PATH} is not isolated per session."
    )
    print(f"  filesystemConfigurations: {filesystem_configs or None}")
    return False


def create_agent_runtime_func(config, repository_name, image_tag):
    """Create a new Agent Runtime."""
    aws_region = config['region']
    account_id = config['accountId']
    agent_runtime_role = config.get('agent_runtime_role')
    
    if not agent_runtime_role:
        print("Error: agent_runtime_role not found in config.json")
        return None

    project_name = config.get("projectName")
    if not project_name:
        print("Error: projectName not found in config.json")
        return None

    runtime_name = agent_runtime_name(project_name)
    print(f"Creating agent runtime: {runtime_name}")
    
    try:
        client = boto3.client('bedrock-agentcore-control', region_name=aws_region)
        network_configuration = agent_runtime_network_configuration(config)
        if network_configuration is None:
            return None
        
        create_kwargs: dict = {
            "agentRuntimeName": runtime_name,
            "agentRuntimeArtifact": {
                "containerConfiguration": {
                    "containerUri": (
                        f"{account_id}.dkr.ecr.{aws_region}.amazonaws.com/"
                        f"{repository_name}:{image_tag}"
                    )
                }
            },
            "filesystemConfigurations": session_storage_filesystem_configurations(config),
            "networkConfiguration": network_configuration,
            "roleArn": agent_runtime_role,
            "platformVersion": "V2",
        }
        runtime_env = _agent_runtime_environment_variables(config)
        if runtime_env:
            create_kwargs["environmentVariables"] = runtime_env

        response = client.create_agent_runtime(**create_kwargs)
        
        print(f"? Agent runtime created: {response['agentRuntimeArn']}")
        return response['agentRuntimeArn']
        
    except ClientError as e:
        if e.response['Error']['Code'] == 'ConflictException':
            print(f"Agent runtime {runtime_name} already exists")
            return None
        else:
            print(f"Error creating agent runtime: {e}")
            return None
    except Exception as e:
        print(f"Error creating agent runtime: {e}")
        return None

def _agent_runtime_environment_variables(config: dict) -> dict[str, str]:
    """Env vars baked into AgentCore so MCP endpoints resolve without discovery.

    Always emit the full remote-MCP set. ``update_agent_runtime`` replaces the
    entire ``environmentVariables`` map, so a partial list would wipe the rest.

    AgentCore caps env at 4000 bytes, so we emit each value once (UPPERCASE only)
    and skip runtime ARNs (URL + region are enough; ARNs live in image config.json).
    """
    env: dict[str, str] = {}
    pairs = (
        ("use_vault_mcp_url", "USE_VAULT_MCP_URL"),
        ("use_vault_mcp_region", "USE_VAULT_MCP_REGION"),
        ("search_note_mcp_url", "SEARCH_NOTE_MCP_URL"),
        ("search_note_mcp_region", "SEARCH_NOTE_MCP_REGION"),
        ("korea_weather_mcp_url", "KOREA_WEATHER_MCP_URL"),
        ("korea_weather_mcp_region", "KOREA_WEATHER_MCP_REGION"),
        ("last30days_mcp_url", "LAST30DAYS_MCP_URL"),
        ("last30days_mcp_region", "LAST30DAYS_MCP_REGION"),
        ("youtube_advisor_mcp_url", "YOUTUBE_ADVISOR_MCP_URL"),
        ("youtube_advisor_mcp_region", "YOUTUBE_ADVISOR_MCP_REGION"),
        ("local_proxy_mcp_url", "LOCAL_PROXY_MCP_URL"),
        ("local_proxy_mcp_region", "LOCAL_PROXY_MCP_REGION"),
        ("tavily_search_mcp_url", "TAVILY_SEARCH_MCP_URL"),
        ("tavily_search_mcp_region", "TAVILY_SEARCH_MCP_REGION"),
        ("agentic_work_context_mcp_url", "AWS_CONTEXT_MCP_URL"),
        ("agentic_work_context_mcp_region", "AWS_CONTEXT_MCP_REGION"),
        ("llm_wiki_mcp_url", "LLM_WIKI_MCP_URL"),
        ("llm_wiki_mcp_region", "LLM_WIKI_MCP_REGION"),
        ("knowledge_wiki_mcp_url", "KNOWLEDGE_WIKI_MCP_URL"),
        ("knowledge_wiki_mcp_region", "KNOWLEDGE_WIKI_MCP_REGION"),
    )
    for cfg_key, env_key in pairs:
        value = (config.get(cfg_key) or "").strip()
        if value:
            env[env_key] = value

    # Identity token verification: the runtime gets only the PUBLIC key. Rollout
    # starts in "observe"; set config["runtime_identity_mode"]="enforce" once the
    # logs show no "runtime identity check failed" warnings.
    pubkey = _runtime_identity_public_key(config)
    if pubkey:
        env["RUNTIME_IDENTITY_PUBKEY"] = pubkey
    mode = (config.get("runtime_identity_mode") or "observe").strip().lower()
    env["RUNTIME_IDENTITY_MODE"] = mode if pubkey else "observe"
    return env


def _runtime_identity_public_key(config: dict) -> str:
    """Ed25519 public key matching application/runtime_identity.py (same derivation)."""
    import base64
    import hashlib
    import hmac

    try:
        from cryptography.hazmat.primitives import serialization
        from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey

        project = config.get("projectName", "agentcore")
        secret = boto3.client(
            "secretsmanager", region_name=config["region"]
        ).get_secret_value(SecretId=f"{project}/session-signing-key")["SecretString"]
        seed = hmac.new(
            secret.strip().encode("utf-8"),
            b"runtime-identity/ed25519/v1",
            hashlib.sha256,
        ).digest()
        raw = Ed25519PrivateKey.from_private_bytes(seed).public_key().public_bytes(
            serialization.Encoding.Raw, serialization.PublicFormat.Raw
        )
        return base64.urlsafe_b64encode(raw).decode("ascii").rstrip("=")
    except Exception as exc:
        print(f"Warning: runtime identity public key not derived: {exc}")
        return ""


def update_agent_runtime_func(config, repository_name, agent_runtime_id, image_tag):
    """Update an existing Agent Runtime."""
    aws_region = config['region']
    account_id = config['accountId']
    agent_runtime_role = config.get('agent_runtime_role')
    
    if not agent_runtime_role:
        print("Error: agent_runtime_role not found in config.json")
        return None
    
    print(f"Updating agent runtime: {repository_name}")
    
    try:
        client = boto3.client('bedrock-agentcore-control', region_name=aws_region)
        network_configuration = agent_runtime_network_configuration(config)
        if network_configuration is None:
            return None

        update_kwargs: dict = {
            "agentRuntimeId": agent_runtime_id,
            "description": "Update agent runtime",
            "agentRuntimeArtifact": {
                "containerConfiguration": {
                    "containerUri": (
                        f"{account_id}.dkr.ecr.{aws_region}.amazonaws.com/"
                        f"{repository_name}:{image_tag}"
                    )
                }
            },
            "filesystemConfigurations": session_storage_filesystem_configurations(config),
            "roleArn": agent_runtime_role,
            "networkConfiguration": network_configuration,
            "protocolConfiguration": {"serverProtocol": "HTTP"},
            "platformVersion": "V2",
        }
        runtime_env = _agent_runtime_environment_variables(config)
        if runtime_env:
            update_kwargs["environmentVariables"] = runtime_env
        
        response = client.update_agent_runtime(**update_kwargs)
        
        print(f"? Agent runtime updated: {response['agentRuntimeArn']}")
        return response['agentRuntimeArn']
        
    except Exception as e:
        print(f"Error updating agent runtime: {e}")
        return None

def create_agent_runtime():
    """Create/update AgentCore runtime"""
    print(f"\n{'='*60}")
    print("Creating/updating AgentCore runtime")
    print(f"{'='*60}")
    
    try:
        config = load_config()
        aws_region = config['region']
        project_name = config.get('projectName')
        
        repository_name = ecr_repository_name(config)
        runtime_name = agent_runtime_name(project_name)
        
        print(f"Repository name: {repository_name}")
        print(f"Runtime name: {runtime_name}")
        
        # Get latest image tag
        image_tag = get_latest_image_tag(config)
        if not image_tag:
            print("Error: Could not get latest image tag")
            return False
        
        print(f"Using image tag: {image_tag}")
        print(
            "Session storage: s3BucketMount users/{runtimeSessionId}/ at "
            "/mnt/workspace (platform V2, PUBLIC mode)"
        )
        
        # Check if agent runtime already exists (paginate — first page can miss older runtimes)
        client = boto3.client('bedrock-agentcore-control', region_name=aws_region)
        agent_runtimes = []
        list_kwargs: dict = {}
        while True:
            response = client.list_agent_runtimes(**list_kwargs)
            agent_runtimes.extend(response.get("agentRuntimes", []))
            next_token = response.get("nextToken")
            if not next_token:
                break
            list_kwargs["nextToken"] = next_token
        
        is_exist = False
        agent_runtime_id = None
        
        for agent_runtime in agent_runtimes:
            if agent_runtime['agentRuntimeName'] == runtime_name:
                print(f"Agent runtime {runtime_name} already exists")
                is_exist = True
                agent_runtime_id = agent_runtime['agentRuntimeId']
                break
        
        # Create or update agent runtime
        if is_exist:
            print(f"Updating agent runtime: {runtime_name}")
            agent_runtime_arn = update_agent_runtime_func(config, repository_name, agent_runtime_id, image_tag)
        else:
            print(f"Creating agent runtime: {runtime_name}")
            agent_runtime_arn = create_agent_runtime_func(config, repository_name, image_tag)
        
        if not agent_runtime_arn:
            print("Error: Failed to create/update agent runtime")
            return False

        resolved_runtime_id = agent_runtime_id
        if not resolved_runtime_id and agent_runtime_arn:
            resolved_runtime_id = agent_runtime_arn.rsplit("/", 1)[-1]

        if resolved_runtime_id and not verify_session_storage_config(
            client, resolved_runtime_id, config
        ):
            print(
                "Error: session storage filesystem configuration missing on agent runtime. "
                "Platform V2 and s3BucketMount are required; check the runtime and bucket name."
            )
            return False

        # Update config.json
        update_agentcore_json(agent_runtime_arn, image_tag)
        
        print("\n? Agent runtime creation/update completed")
        return True
        
    except Exception as e:
        print(f"Error creating/updating agent runtime: {e}")
        return False


def setup_agentcore_observability():
    """Enable Transaction Search and trace delivery for AgentCore Observability."""
    print(f"\n{'='*60}")
    print("Configuring AgentCore Observability")
    print(f"{'='*60}")

    try:
        from observability import setup_agentcore_observability as configure_observability

        config = load_config()
        region = config.get("region")
        account_id = config.get("accountId")
        runtime_arn = config.get("agent_runtime_arn")

        if not region or not account_id:
            print("Warning: region or accountId missing in config.json; skipping observability setup")
            return True

        result = configure_observability(runtime_arn, region, account_id)
        warning = result.get("warning")
        if warning:
            print(f"Warning: {warning}")
        else:
            print("? AgentCore Observability configured")
        return True
    except Exception as e:
        print(f"Warning: AgentCore Observability setup failed: {e}")
        return True


def setup_agentcore_evaluations():
    """Create evaluation IAM role and online evaluation configuration."""
    print(f"\n{'='*60}")
    print("Configuring AgentCore Evaluations")
    print(f"{'='*60}")

    try:
        from evaluation import setup_agentcore_evaluation

        config = load_config()
        region = config.get("region")
        account_id = config.get("accountId")
        runtime_arn = config.get("agent_runtime_arn")
        project_name = config.get("projectName", "langgraph-runtime")

        if not region or not account_id:
            print("Warning: region or accountId missing in config.json; skipping evaluation setup")
            return True

        result = setup_agentcore_evaluation(
            runtime_arn,
            region,
            account_id,
            project_name,
        )
        warning = result.get("warning")
        role_arn = result.get("evaluation_execution_role_arn")
        config_name = result.get("online_evaluation_config_name")

        if role_arn:
            update_config("evaluation_execution_role_arn", role_arn)
        if config_name:
            update_config("online_evaluation_config_name", config_name)
        config_id = result.get("online_evaluation_config_id")
        if config_id:
            update_config("online_evaluation_config_id", config_id)
        if result.get("service_name"):
            update_config("evaluation_service_name", result["service_name"])
        if result.get("log_group"):
            update_config("evaluation_log_group", result["log_group"])
        if result.get("session_timeout_minutes") is not None:
            update_config(
                "evaluation_session_timeout_minutes",
                result["session_timeout_minutes"],
            )

        if warning:
            print(f"Warning: {warning}")
        elif result.get("status") != "skipped":
            print("? AgentCore Evaluations configured")
        return True
    except Exception as e:
        print(f"Warning: AgentCore Evaluations setup failed: {e}")
        return True


def create_monitoring_dashboard():
    """Create or update CloudWatch dashboard for LangGraph AgentCore runtime."""
    print(f"\n{'='*60}")
    print("Creating CloudWatch monitoring dashboard")
    print(f"{'='*60}")

    try:
        from cloudwatch_metrics import create_bedrock_usage_dashboard, create_cloudwatch_dashboard

        config = load_config()
        project_name = config.get("projectName", "langgraph-runtime")
        region = config.get("region")
        agent_runtime_arn = config.get("agent_runtime_arn")

        if not region:
            print("Error: region not found in config.json")
            return False

        bedrock_dashboard = create_bedrock_usage_dashboard(region)
        if bedrock_dashboard:
            update_config("bedrock_usage_dashboard_name", bedrock_dashboard)

        dashboard = create_cloudwatch_dashboard(project_name, agent_runtime_arn, region)
        if dashboard:
            update_config("cloudwatch_dashboard_name", dashboard)
            return True

        if bedrock_dashboard:
            return True

        print("Warning: CloudWatch dashboard was not created")
        return True

    except Exception as e:
        print(f"Error creating CloudWatch dashboard: {e}")
        return False

# ============================================================================
# Main Function
# ============================================================================

def main():
    """Main function: Execute the entire installation process."""
    print("\n" + "="*60)
    print("AgentCore Runtime Installation Script")
    print("="*60)
    
    # Check config.json
    config = load_config()
    
    print(f"Configuration file loaded successfully")
    print(f"  - Project Name: {config.get('projectName')}")
    print(f"  - Region: {config.get('region')}")
    print(f"  - Account ID: {config.get('accountId')}")
    
    # Execute each step
    steps = [
        ("Updating Knowledge Base configuration", update_knowledge_base_config),
        ("Creating IAM policies and roles", create_iam_policies),
        ("Creating/updating Amazon Bedrock Guardrail", create_bedrock_guardrail),
        ("Building Docker image and pushing to ECR", push_to_ecr),
        ("Creating/updating AgentCore runtime", create_agent_runtime),
        ("Configuring AgentCore Observability", setup_agentcore_observability),
        ("Configuring AgentCore Evaluations", setup_agentcore_evaluations),
        ("Creating CloudWatch monitoring dashboard", create_monitoring_dashboard),
    ]
    
    for step_name, step_func in steps:
        if not step_func():
            print(f"\nInstallation failed: Error occurred in step '{step_name}'.")
            print("   Previous steps completed, but installation was aborted.")
            sys.exit(1)
    
    # Output final results
    print("\n" + "="*60)
    print("All installation steps completed successfully!")
    print("="*60)
    
    # Output final config.json information
    config = load_config()
    
    role_arn = config.get('agent_runtime_role')
    arn = config.get('agent_runtime_arn')
    knowledge_base_name = config.get('knowledge_base_name')
    knowledge_base_id = config.get('knowledge_base_id')
    
    if knowledge_base_name:
        print(f"\nKnowledge Base Name: {knowledge_base_name}")
    if knowledge_base_id:
        print(f"Knowledge Base ID: {knowledge_base_id}")
    guardrail_id = config.get("guardrail_id")
    guardrail_name_value = config.get("guardrail_name")
    if guardrail_name_value:
        print(f"Bedrock Guardrail Name: {guardrail_name_value}")
    if guardrail_id:
        print(f"Bedrock Guardrail ID: {guardrail_id}")
        print(f"Bedrock Guardrail Version: {config.get('guardrail_version', 'DRAFT')}")
    if role_arn:
        print(f"Created AgentCore Runtime Role ARN: {role_arn}")
    if arn:
        print(f"Created AgentCore Runtime ARN: {arn}")

    dashboard_name = config.get("cloudwatch_dashboard_name")
    bedrock_dashboard_name = config.get("bedrock_usage_dashboard_name")
    region = config.get("region", "us-west-2")
    if bedrock_dashboard_name:
        print(f"Bedrock Usage Dashboard: {bedrock_dashboard_name}")
        print(
            f"  https://{region}.console.aws.amazon.com/cloudwatch/home"
            f"?region={region}#dashboards/dashboard/{bedrock_dashboard_name}"
        )
    if dashboard_name:
        print(f"CloudWatch Dashboard: {dashboard_name}")
        print(
            f"  https://{region}.console.aws.amazon.com/cloudwatch/home"
            f"?region={region}#dashboards/dashboard/{dashboard_name}"
        )
    
    if role_arn and arn:
        print("\nInstallation complete!")
    else:
        print("\nInstallation completed with warnings!")

if __name__ == "__main__":
    main()
