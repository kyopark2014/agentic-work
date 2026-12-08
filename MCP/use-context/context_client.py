"""AWS Context API helpers for use-context MCP."""

from __future__ import annotations

import json
import logging
import os
from datetime import date, datetime
from decimal import Decimal
from pathlib import Path
from typing import Any

import boto3
from botocore.config import Config

logger = logging.getLogger("use-context.client")

_ROOT = Path(__file__).resolve().parent
_REPO_ROOT = _ROOT.parent.parent  # agentic-work/
_DEFAULT_CANDIDATES = (
    _ROOT / "config.json",
    _REPO_ROOT / "aws_context_config.json",
    _REPO_ROOT / "application" / "config.json",
)


def config_path() -> Path:
    env = os.environ.get("AWS_CONTEXT_CONFIG")
    if env:
        return Path(env)
    for candidate in _DEFAULT_CANDIDATES:
        if candidate.is_file():
            return candidate
    return _DEFAULT_CANDIDATES[0]


def load_config() -> dict[str, Any]:
    path = config_path()
    if not path.is_file():
        raise FileNotFoundError(
            f"config.json not found at {path}. Run agentic-work installer "
            "(--aws-context-only) then MCP/use-context/installer.py, "
            "or set AWS_CONTEXT_CONFIG."
        )
    with path.open(encoding="utf-8") as f:
        cfg = json.load(f)
    if not cfg.get("agent_context_id"):
        raise RuntimeError(
            "agent_context_id missing in config.json — run installer.py first."
        )
    return cfg


def to_json(payload: Any) -> str:
    return json.dumps(_jsonable(payload), ensure_ascii=False, indent=2)


def _jsonable(obj: Any) -> Any:
    if isinstance(obj, dict):
        return {k: _jsonable(v) for k, v in obj.items() if k != "ResponseMetadata"}
    if isinstance(obj, list):
        return [_jsonable(v) for v in obj]
    if isinstance(obj, (datetime, date)):
        return obj.isoformat()
    if isinstance(obj, Decimal):
        return float(obj)
    if isinstance(obj, bytes):
        return obj.decode("utf-8", errors="replace")
    return obj


def context_client(region: str | None = None):
    cfg = load_config()
    return boto3.client(
        "context",
        region_name=region or cfg.get("region") or "us-west-2",
        config=Config(read_timeout=180, retries={"max_attempts": 5}),
    )


def bedrock_runtime_client(region: str | None = None):
    cfg = load_config()
    return boto3.client(
        "bedrock-agent-runtime",
        region_name=region or cfg.get("region") or "us-west-2",
        config=Config(read_timeout=180, retries={"max_attempts": 5}),
    )


def resolve_acl_user(user_id: str | None = None) -> str | None:
    """Email used for Managed KB ACL filtering (userContext.userId).

    Priority: explicit arg → CONTEXT_ACL_USER / AGENTCORE_USER_ID →
    config context_acl_user / access_control.acl_user → parent aws_context_config.
    """
    candidates: list[Any] = [
        user_id,
        os.environ.get("CONTEXT_ACL_USER"),
        os.environ.get("AGENTCORE_USER_ID"),
    ]
    cfg = load_config()
    candidates.append(cfg.get("context_acl_user"))
    access = cfg.get("access_control")
    if isinstance(access, dict):
        candidates.append(access.get("acl_user"))

    # MCP config.json may omit ACL fields; fall back to repo aws_context_config.
    parent = _REPO_ROOT / "aws_context_config.json"
    if parent.is_file() and config_path().resolve() != parent.resolve():
        try:
            with parent.open(encoding="utf-8") as f:
                parent_cfg = json.load(f)
            candidates.append(parent_cfg.get("context_acl_user"))
            pac = parent_cfg.get("access_control")
            if isinstance(pac, dict):
                candidates.append(pac.get("acl_user"))
        except Exception:
            pass

    for value in candidates:
        text = (str(value).strip() if value is not None else "")
        if text and "@" in text:
            return text
    return None


def knowledge_base_id(cfg: dict[str, Any] | None = None) -> str | None:
    cfg = cfg or load_config()
    return cfg.get("knowledge_base_id") or cfg.get("context_knowledge_base_id")


def _cell_value(cell: dict[str, Any]) -> Any:
    for key in (
        "stringValue",
        "longValue",
        "doubleValue",
        "booleanValue",
        "nullValue",
    ):
        if key in cell:
            return None if key == "nullValue" else cell[key]
    return cell


def rows_to_table(resp: dict[str, Any]) -> dict[str, Any]:
    columns = [c.get("name") for c in resp.get("columnMetadata", [])]
    rows = []
    for row in resp.get("rows", []):
        values = row.get("values") or []
        rows.append([_cell_value(v) if isinstance(v, dict) else v for v in values])
    return {"columns": columns, "rows": rows}


def search(
    query: str,
    *,
    search_type: str = "AUTO",
    max_results: int = 10,
    user_id: str | None = None,
) -> dict[str, Any]:
    cfg = load_config()
    client = context_client(cfg.get("region"))
    resp = client.search_agent_context(
        agentContextId=cfg["agent_context_id"],
        query=query,
        searchType=search_type or "AUTO",
        maxResults=max(1, min(int(max_results), 50)),
    )
    items = _jsonable(resp.get("items") or [])
    # Context Search has no userContext; without TIP, ACL KB docs are omitted.
    # Supplement with Bedrock Retrieve + ACL email when available.
    kb_items: list[dict[str, Any]] = []
    acl_user = resolve_acl_user(user_id)
    if acl_user and knowledge_base_id(cfg):
        try:
            kb = kb_retrieve(query, user_id=acl_user, max_results=max_results)
            kb_items = kb.get("items") or []
        except Exception as exc:
            logger.warning("ACL kb_retrieve supplement failed: %s", exc)
    return {
        "ok": True,
        "agent_context_id": cfg["agent_context_id"],
        "acl_user": acl_user,
        "items": items,
        "kbItems": kb_items,
        "nextToken": resp.get("nextToken"),
    }


def kb_retrieve(
    query: str,
    *,
    user_id: str | None = None,
    max_results: int = 10,
) -> dict[str, Any]:
    """Managed KB Retrieve with ACL userContext (required when aclEnabled=true)."""
    cfg = load_config()
    kb_id = knowledge_base_id(cfg)
    if not kb_id:
        raise RuntimeError(
            "knowledge_base_id missing in config — cannot call Bedrock Retrieve."
        )
    acl_user = resolve_acl_user(user_id)
    if not acl_user:
        raise RuntimeError(
            "ACL user email required for Managed KB retrieve. "
            "Pass user_id or set context_acl_user / CONTEXT_ACL_USER."
        )

    client = bedrock_runtime_client(cfg.get("region"))
    n = max(1, min(int(max_results), 50))
    resp = client.retrieve(
        knowledgeBaseId=kb_id,
        retrievalQuery={"text": query},
        retrievalConfiguration={
            "managedSearchConfiguration": {"numberOfResults": n},
        },
        userContext={"userId": acl_user},
    )

    items: list[dict[str, Any]] = []
    for result in resp.get("retrievalResults") or []:
        content = result.get("content") or {}
        text = content.get("text") if isinstance(content, dict) else ""
        loc = result.get("location") or {}
        s3 = loc.get("s3Location") if isinstance(loc, dict) else {}
        uri = ""
        if isinstance(s3, dict):
            uri = s3.get("uri") or ""
        metadata = result.get("metadata") or {}
        doc_id = None
        if isinstance(metadata, dict):
            doc_id = metadata.get("x-amz-bedrock-kb-source-uri") or metadata.get(
                "sourceUri"
            )
        items.append(
            {
                "documentId": doc_id or uri or None,
                "uri": uri or doc_id,
                "text": text or "",
                "score": result.get("score"),
                "metadata": _jsonable(metadata) if metadata else {},
            }
        )

    return {
        "ok": True,
        "knowledge_base_id": kb_id,
        "acl_user": acl_user,
        "items": items,
        "retrievedCount": len(items),
    }


def traverse(
    node_id: str,
    *,
    direction: str = "BOTH",
    max_depth: int = 1,
    max_results: int = 20,
) -> dict[str, Any]:
    cfg = load_config()
    client = context_client(cfg.get("region"))
    resp = client.traverse_agent_context(
        agentContextId=cfg["agent_context_id"],
        nodeId=node_id,
        maxResults=max(1, min(int(max_results), 50)),
        traversalStrategy={
            "direction": direction or "BOTH",
            "maxDepth": max(1, min(int(max_depth), 3)),
        },
    )
    return {
        "ok": True,
        "nodeId": node_id,
        "items": _jsonable(resp.get("items") or []),
        "nextToken": resp.get("nextToken"),
    }


def execute_sql(
    statement: str,
    *,
    table_arns: list[str] | None = None,
    connection_id: str | None = None,
) -> dict[str, Any]:
    cfg = load_config()
    client = context_client(cfg.get("region"))
    arns = table_arns or [cfg["glue_query_table_arn"]]
    conn = connection_id or cfg["glue_connection_id"]
    resp = client.execute_sql(
        agentContextId=cfg["agent_context_id"],
        connectionId=conn,
        query={
            "sql": {
                "statement": statement,
                "tables": [{"glueTableArn": arn} for arn in arns],
            }
        },
    )
    table = rows_to_table(resp)
    return {
        "ok": True,
        "connection_id": conn,
        "tables": arns,
        **table,
    }


def agentic_retrieve(
    message: str,
    *,
    session_id: str | None = None,
    user_id: str | None = None,
) -> dict[str, Any]:
    cfg = load_config()
    client = context_client(cfg.get("region"))
    kwargs: dict[str, Any] = {
        "agentContextId": cfg["agent_context_id"],
        "messages": [{"role": "USER", "content": message}],
    }
    if session_id:
        kwargs["sessionId"] = session_id
    resp = client.agentic_retrieve(**kwargs)
    retrieved = _jsonable(resp.get("retrievedContext") or [])
    for item in retrieved:
        content = item.get("content") or {}
        if isinstance(content, dict) and "text" in content:
            item["text"] = content.get("text")

    # AgenticRetrieve cannot take userContext; without TIP, ACL KB docs are empty.
    # Supplement with Bedrock Retrieve + ACL email (same pattern as chat.retrieve).
    acl_user = resolve_acl_user(user_id)
    kb_items: list[dict[str, Any]] = []
    if acl_user and knowledge_base_id(cfg):
        try:
            kb = kb_retrieve(message, user_id=acl_user)
            kb_items = kb.get("items") or []
            for doc in kb_items:
                retrieved.append(
                    {
                        "documentId": doc.get("documentId") or doc.get("uri"),
                        "text": doc.get("text") or "",
                        "score": doc.get("score"),
                        "source": "bedrock_retrieve_acl",
                        "uri": doc.get("uri"),
                    }
                )
        except Exception as exc:
            logger.warning("ACL kb_retrieve supplement failed: %s", exc)

    return {
        "ok": True,
        "answer": resp.get("answer") or "",
        "citations": _jsonable(resp.get("citations") or []),
        "retrievedContext": retrieved,
        "acl_user": acl_user,
        "kbRetrieveCount": len(kb_items),
    }


def status() -> dict[str, Any]:
    cfg = load_config()
    client = context_client(cfg.get("region"))
    out: dict[str, Any] = {
        "ok": True,
        "config": {
            "agent_context_id": cfg.get("agent_context_id"),
            "agent_context_name": cfg.get("agent_context_name"),
            "region": cfg.get("region"),
            "glue_query_table": cfg.get("glue_query_table"),
            "glue_query_table_arn": cfg.get("glue_query_table_arn"),
            "knowledge_base_id": knowledge_base_id(cfg),
            "context_acl_user": resolve_acl_user(),
            "glue_connection_id": cfg.get("glue_connection_id"),
            "kb_connection_id": cfg.get("kb_connection_id"),
        },
    }
    try:
        ac = client.get_agent_context(agentContextId=cfg["agent_context_id"])
        out["agentContext"] = {
            "id": ac.get("id"),
            "name": ac.get("name"),
            "status": ac.get("status"),
        }
    except Exception as e:
        out["agentContextError"] = str(e)

    for key, label in (
        ("glue_connection_id", "glue"),
        ("kb_connection_id", "kb"),
    ):
        cid = cfg.get(key)
        if not cid:
            continue
        try:
            conn = client.get_connection(connectionId=cid)
            out[label] = {
                "id": conn.get("id"),
                "name": conn.get("name"),
                "status": conn.get("status"),
                "type": (conn.get("dataSource") or {}).get("type"),
            }
        except Exception as e:
            out[f"{label}Error"] = str(e)
    return out
