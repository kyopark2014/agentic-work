"""AWS Context API helpers for search-context MCP."""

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

logger = logging.getLogger("search-context.client")

_ROOT = Path(__file__).resolve().parent


def _default_candidates() -> tuple[Path, ...]:
    """Local MCP config, langgraph config, sibling aws-context project config."""
    candidates: list[Path] = [
        _ROOT / "config.json",
        _ROOT.parent.parent / "config.json",
    ]
    # agentic-work/.../MCP/search-context → ../../../../aws-context/config.json
    # aws-context/MCP/search-context → ../../config.json (already covered)
    if len(_ROOT.parents) >= 4:
        candidates.append(_ROOT.parents[3] / "aws-context" / "config.json")
    if len(_ROOT.parents) >= 5:
        candidates.append(_ROOT.parents[4] / "aws-context" / "config.json")
    return tuple(candidates)


def config_path() -> Path:
    env = (os.environ.get("AWS_CONTEXT_CONFIG") or "").strip()
    if env:
        return Path(env)
    candidates = _default_candidates()
    for candidate in candidates:
        try:
            if candidate.is_file():
                return candidate
        except OSError:
            continue
    return candidates[0]


def load_config() -> dict[str, Any]:
    path = config_path()
    if not path.is_file():
        raise FileNotFoundError(
            f"config.json not found at {path}. Run aws-context/installer.py "
            "(Agent Context) then MCP/search-context/installer.py, "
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
) -> dict[str, Any]:
    cfg = load_config()
    client = context_client(cfg.get("region"))
    resp = client.search_agent_context(
        agentContextId=cfg["agent_context_id"],
        query=query,
        searchType=search_type or "AUTO",
        maxResults=max(1, min(int(max_results), 50)),
    )
    return {
        "ok": True,
        "agent_context_id": cfg["agent_context_id"],
        "items": _jsonable(resp.get("items") or []),
        "nextToken": resp.get("nextToken"),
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


def agentic_retrieve(message: str, *, session_id: str | None = None) -> dict[str, Any]:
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
    return {
        "ok": True,
        "answer": resp.get("answer") or "",
        "citations": _jsonable(resp.get("citations") or []),
        "retrievedContext": retrieved,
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
            "knowledge_base_id": cfg.get("knowledge_base_id"),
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
