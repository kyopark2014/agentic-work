#!/usr/bin/env python3
"""
agentic-work-context MCP smoke test.

Modes:
  (default)  AgentCore Runtime over streamable-http + SigV4 (config.json ARN)
  --local    Call in-process tool functions (boto3 Context API, no MCP transport)
  --http     Connect to a local MCP server at http://127.0.0.1:8000/mcp

Examples:
  python test_agentic_work_context.py
  python test_agentic_work_context.py --local
  python test_agentic_work_context.py --http
  python test_agentic_work_context.py --query businfo --message "버스 도착 데이터 건수는?"
  python test_agentic_work_context.py --local --query "Entra ID" --message "Entra ID?" \\
    --user-id kyopark2014@gmail.com
"""
from __future__ import annotations

import argparse
import asyncio
import json
import logging
import os
import sys
from datetime import datetime, timezone
from typing import Any
from urllib.parse import urlparse

logging.basicConfig(
    level=logging.INFO,
    format="%(filename)s:%(lineno)d | %(message)s",
    handlers=[logging.StreamHandler(sys.stderr)],
)
logger = logging.getLogger("test-agentic-work-context")

script_dir = os.path.dirname(os.path.abspath(__file__))
config_path = os.path.join(script_dir, "config.json")

EXPECTED_TOOLS = {
    "context_status",
    "context_search",
    "context_kb_retrieve",
    "context_traverse",
    "context_execute_sql",
    "context_agentic_retrieve",
}


def load_config() -> dict[str, Any]:
    with open(config_path, "r", encoding="utf-8") as f:
        return json.load(f)


def resolve_test_acl_user(explicit: str | None = None) -> str:
    """ACL email for Managed KB userContext (config / env / default)."""
    for value in (
        explicit,
        os.environ.get("CONTEXT_ACL_USER"),
        os.environ.get("AGENTCORE_USER_ID"),
        load_config().get("context_acl_user"),
    ):
        text = (str(value).strip() if value is not None else "")
        if text and "@" in text:
            return text
    parent = os.path.join(script_dir, "..", "..", "aws_context_config.json")
    parent_cfg = {}
    if os.path.isfile(parent):
        try:
            with open(parent, "r", encoding="utf-8") as f:
                parent_cfg = json.load(f)
        except Exception:
            parent_cfg = {}
    for value in (
        parent_cfg.get("context_acl_user"),
        (parent_cfg.get("access_control") or {}).get("acl_user")
        if isinstance(parent_cfg.get("access_control"), dict)
        else None,
    ):
        text = (str(value).strip() if value is not None else "")
        if text and "@" in text:
            return text
    return "kyopark2014@gmail.com"


def _preview(text: str, limit: int = 500) -> str:
    text = text or ""
    if len(text) <= limit:
        return text
    return text[:limit] + f"\n… ({len(text)} chars)"


def _tool_text(result: Any) -> str:
    if hasattr(result, "content") and result.content:
        parts: list[str] = []
        for content in result.content:
            if hasattr(content, "text") and content.text is not None:
                parts.append(content.text)
        if parts:
            return "\n".join(parts)
    return str(result)


def _parse_json(text: str) -> dict[str, Any] | None:
    try:
        data = json.loads(text)
    except Exception:
        return None
    return data if isinstance(data, dict) else None


def _summarize_payload(text: str) -> str:
    data = _parse_json(text)
    if data is None:
        return _preview(text, 300)

    bits = [f"ok={data.get('ok', True)}"]
    if data.get("error"):
        bits.append(f"error={data.get('error')}")

    cfg = data.get("config")
    if isinstance(cfg, dict) and cfg.get("agent_context_id"):
        bits.append(f"agent_context_id={cfg.get('agent_context_id')}")

    ac = data.get("agentContext")
    if isinstance(ac, dict):
        bits.append(f"agentContext.status={ac.get('status')}")

    items = data.get("items")
    if isinstance(items, list):
        bits.append(f"items={len(items)}")
        if items and isinstance(items[0], dict):
            nid = items[0].get("nodeId") or items[0].get("id")
            if nid:
                bits.append(f"first_nodeId={nid}")

    cols = data.get("columns")
    rows = data.get("rows")
    if isinstance(cols, list):
        bits.append(f"columns={cols}")
    if isinstance(rows, list):
        bits.append(f"rows={len(rows)}")
        if rows:
            bits.append(f"row0={rows[0]}")

    answer = data.get("answer")
    if isinstance(answer, str) and answer.strip():
        bits.append(f"answer[0]={answer.strip().splitlines()[0][:80]}")
    citations = data.get("citations")
    if isinstance(citations, list):
        bits.append(f"citations={len(citations)}")
    retrieved = data.get("retrievedContext")
    if isinstance(retrieved, list):
        bits.append(f"retrievedContext={len(retrieved)}")
    if data.get("acl_user"):
        bits.append(f"acl_user={data.get('acl_user')}")
    kb_items = data.get("kbItems")
    if isinstance(kb_items, list):
        bits.append(f"kbItems={len(kb_items)}")
    if data.get("kbRetrieveCount") is not None:
        bits.append(f"kbRetrieveCount={data.get('kbRetrieveCount')}")
    if data.get("retrievedCount") is not None:
        bits.append(f"retrievedCount={data.get('retrievedCount')}")

    return " · ".join(str(b) for b in bits if b and not str(b).endswith("=None"))


def _payload_ok(text: str) -> bool:
    data = _parse_json(text)
    if data is None:
        return False
    if data.get("ok") is False or data.get("error"):
        return False
    return True


def _first_node_id(text: str) -> str | None:
    data = _parse_json(text)
    if not data:
        return None
    items = data.get("items") or []
    if not isinstance(items, list):
        return None
    for item in items:
        if not isinstance(item, dict):
            continue
        nid = item.get("nodeId") or item.get("id")
        if nid:
            return str(nid)
    return None


def _count_sql(table_arn: str) -> str:
    return f'SELECT COUNT(*) AS "cnt" FROM "{table_arn}"'


# ---------------------------------------------------------------------------
# Local (in-process) tests
# ---------------------------------------------------------------------------


def run_local(query: str, message: str, user_id: str = "") -> int:
    """Exercise tool functions without MCP transport (still calls AWS Context)."""
    os.chdir(script_dir)
    if script_dir not in sys.path:
        sys.path.insert(0, script_dir)

    acl_user = resolve_test_acl_user(user_id)

    print("\n" + "=" * 60)
    print("agentic-work-context — LOCAL (in-process tools)")
    print("=" * 60)
    print(f"acl_user={acl_user!r}")

    import mcp_server_agentic_work_context as srv

    failures = 0
    node_id: str | None = None
    table_arn = ""

    print("\n=== context_status ===")
    try:
        out = srv.context_status()
        print(_summarize_payload(out))
        print(_preview(out, 400))
        data = _parse_json(out) or {}
        if _payload_ok(out) and (data.get("config") or data.get("agentContext")):
            print("  PASS")
            cfg = data.get("config") or {}
            table_arn = (cfg.get("glue_query_table_arn") or "").strip()
        else:
            print("  FAIL")
            failures += 1
    except Exception as e:
        print(f"  FAIL: {e}")
        failures += 1

    print(f"\n=== context_search(query={query!r}, user_id={acl_user!r}) ===")
    try:
        out = srv.context_search(
            query=query,
            search_type="AUTO",
            max_results=5,
            user_id=acl_user,
        )
        print(_summarize_payload(out))
        print(_preview(out, 400))
        if _payload_ok(out):
            print("  PASS")
            node_id = _first_node_id(out)
        else:
            print("  FAIL")
            failures += 1
    except Exception as e:
        print(f"  FAIL: {e}")
        failures += 1

    print(f"\n=== context_kb_retrieve(query={query!r}, user_id={acl_user!r}) ===")
    try:
        out = srv.context_kb_retrieve(
            query=query, user_id=acl_user, max_results=5
        )
        print(_summarize_payload(out))
        print(_preview(out, 400))
        data = _parse_json(out) or {}
        items = data.get("items") if isinstance(data.get("items"), list) else []
        if _payload_ok(out) and data.get("acl_user"):
            print("  PASS")
            if not items:
                print("  WARN: ACL retrieve returned 0 items (check query / ingestion)")
        else:
            print("  FAIL")
            failures += 1
    except Exception as e:
        print(f"  FAIL: {e}")
        failures += 1

    if node_id:
        print(f"\n=== context_traverse(node_id={node_id!r}) ===")
        try:
            out = srv.context_traverse(
                node_id=node_id, direction="BOTH", max_depth=1, max_results=10
            )
            print(_summarize_payload(out))
            print(_preview(out, 400))
            if _payload_ok(out):
                print("  PASS")
            else:
                print("  FAIL")
                failures += 1
        except Exception as e:
            print(f"  FAIL: {e}")
            failures += 1
    else:
        print("\n=== context_traverse ===")
        print("  SKIP: no nodeId from search")

    if not table_arn:
        try:
            table_arn = (load_config().get("glue_query_table_arn") or "").strip()
        except Exception:
            table_arn = ""

    print("\n=== context_execute_sql(COUNT) ===")
    if not table_arn:
        print("  FAIL: glue_query_table_arn missing")
        failures += 1
    else:
        statement = _count_sql(table_arn)
        try:
            out = srv.context_execute_sql(statement=statement, table_arn=table_arn)
            print(_summarize_payload(out))
            print(_preview(out, 400))
            data = _parse_json(out) or {}
            if _payload_ok(out) and isinstance(data.get("rows"), list):
                print("  PASS")
            else:
                print("  FAIL")
                failures += 1
        except Exception as e:
            print(f"  FAIL: {e}")
            failures += 1

    print(
        f"\n=== context_agentic_retrieve(message={message!r}, user_id={acl_user!r}) ==="
    )
    try:
        out = srv.context_agentic_retrieve(message=message, user_id=acl_user)
        print(_summarize_payload(out))
        print(_preview(out, 400))
        data = _parse_json(out) or {}
        # ACL supplement should attach kbRetrieveCount when user_id is set
        if _payload_ok(out):
            print("  PASS")
            if data.get("acl_user") and (data.get("kbRetrieveCount") or 0) == 0:
                print("  WARN: kbRetrieveCount=0 (ACL KB may not match message)")
        else:
            print("  FAIL")
            failures += 1
    except Exception as e:
        print(f"  FAIL: {e}")
        failures += 1

    print("\n=== Skill catalog ===")
    try:
        from context_skills import skills

        entries = getattr(skills, "_entries", [])
        names = [e.name for e in entries]
        print(f"  skills={names}")
        if "my-agentic-work-context" in names:
            print("  PASS")
        else:
            print("  FAIL: my-agentic-work-context skill not loaded")
            failures += 1
    except Exception as e:
        print(f"  FAIL: {e}")
        failures += 1

    print("\n" + "=" * 60)
    if failures:
        print(f"LOCAL TEST FAILED ({failures} failure(s))")
        return 1
    print("LOCAL TEST PASSED")
    return 0


# ---------------------------------------------------------------------------
# MCP client (remote AgentCore or local HTTP)
# ---------------------------------------------------------------------------


def get_sigv4_headers(
    method: str, url: str, body: bytes | None = None, region: str | None = None
) -> dict:
    import boto3
    from botocore.auth import SigV4Auth as BotocoreSigV4Auth
    from botocore.awsrequest import AWSRequest

    config = load_config()
    if region is None:
        region = config["region"]

    boto_session = boto3.Session()
    credentials = boto_session.get_credentials().get_frozen_credentials()

    parsed_url = urlparse(url)
    host = parsed_url.netloc
    timestamp = datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%SZ")

    headers = {
        "host": host,
        "x-amz-date": timestamp,
        "Content-Type": "application/json",
        "Accept": "application/json, text/event-stream",
    }
    if body:
        headers["Content-Length"] = str(len(body))

    request = AWSRequest(method=method, url=url, headers=headers, data=body)
    auth = BotocoreSigV4Auth(credentials, "bedrock-agentcore", region)
    auth.add_auth(request)

    signed = {
        "Content-Type": "application/json",
        "Accept": "application/json, text/event-stream",
        "X-Amz-Date": timestamp,
        "Authorization": request.headers["Authorization"],
    }
    if credentials.token:
        signed["X-Amz-Security-Token"] = credentials.token
    return signed


def make_sign_request(region: str):
    import boto3
    import httpx
    from botocore.auth import SigV4Auth as BotocoreSigV4Auth
    from botocore.awsrequest import AWSRequest

    async def sign_request(request: httpx.Request) -> None:
        boto_session = boto3.Session()
        credentials = boto_session.get_credentials().get_frozen_credentials()
        parsed_url = urlparse(str(request.url))
        host = parsed_url.netloc
        timestamp = datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%SZ")

        body = None
        if request.content:
            if isinstance(request.content, bytes):
                body = request.content
            else:
                try:
                    body = await request.aread()
                    if hasattr(request, "_content"):
                        request._content = body
                except Exception:
                    pass

        aws_headers = {
            "host": host,
            "x-amz-date": timestamp,
            "Content-Type": request.headers.get("Content-Type", "application/json"),
            "Accept": request.headers.get(
                "Accept", "application/json, text/event-stream"
            ),
        }
        if body:
            aws_headers["Content-Length"] = str(len(body))

        aws_request = AWSRequest(
            method=request.method,
            url=str(request.url),
            headers=aws_headers,
            data=body,
        )
        auth = BotocoreSigV4Auth(credentials, "bedrock-agentcore", region)
        auth.add_auth(aws_request)

        request.headers["X-Amz-Date"] = timestamp
        request.headers["Authorization"] = aws_request.headers["Authorization"]
        if credentials.token:
            request.headers["X-Amz-Security-Token"] = credentials.token

    return sign_request


async def _call_and_report(
    session,
    name: str,
    arguments: dict,
    *,
    timeout: float = 180,
    require_ok: bool = True,
) -> tuple[bool, str]:
    print(f"\n=== {name}({arguments}) ===")
    try:
        result = await asyncio.wait_for(
            session.call_tool(name, arguments), timeout=timeout
        )
        text = _tool_text(result)
        print(_summarize_payload(text))
        print(_preview(text, 400))
        if require_ok and not _payload_ok(text):
            print("  FAIL: tool returned ok=false / error")
            return False, text
        print("  PASS (call succeeded)")
        return True, text
    except asyncio.TimeoutError:
        print(f"  FAIL: timeout ({timeout}s)")
        return False, ""
    except Exception as e:
        print(f"  FAIL: {e}")
        return False, ""


def resolve_mcp_url(config: dict[str, Any]) -> tuple[str, str]:
    """Return (mcp_url, region) from config.json."""
    region = (config.get("region") or "us-west-2").strip()
    mcp_url = (
        config.get("agentic_work_context_mcp_url")
        or config.get("mcp_url")
        or ""
    ).strip()
    if mcp_url:
        return mcp_url, region

    agent_arn = (config.get("agent_runtime_arn") or "").strip()
    if not agent_arn:
        raise RuntimeError(
            "agentic_work_context_mcp_url / mcp_url / agent_runtime_arn missing in config.json. "
            "Deploy with installer.py first, or use --local / --http."
        )
    encoded_arn = agent_arn.replace(":", "%3A").replace("/", "%2F")
    mcp_url = (
        f"https://bedrock-agentcore.{region}.amazonaws.com/"
        f"runtimes/{encoded_arn}/invocations?qualifier=DEFAULT"
    )
    return mcp_url, region


async def run_mcp_session(
    mcp_url: str,
    *,
    sign: bool,
    region: str,
    query: str,
    message: str,
    user_id: str = "",
) -> int:
    import httpx
    import requests
    from mcp import ClientSession
    from mcp.client.streamable_http import streamable_http_client

    acl_user = resolve_test_acl_user(user_id)

    print("\n" + "=" * 60)
    print("agentic-work-context — MCP client test")
    print("=" * 60)
    print(f"URL: {mcp_url}")
    print(f"acl_user={acl_user!r}")

    if sign:
        init_body = json.dumps(
            {
                "jsonrpc": "2.0",
                "id": "1",
                "method": "initialize",
                "params": {
                    "protocolVersion": "2024-11-05",
                    "capabilities": {},
                    "clientInfo": {"name": "test-agentic-work-context", "version": "1.0.0"},
                },
            }
        ).encode("utf-8")
        headers = get_sigv4_headers("POST", mcp_url, init_body, region)
        try:
            resp = requests.post(mcp_url, headers=headers, data=init_body, timeout=30)
            if resp.status_code != 200:
                print(f"Probe failed: HTTP {resp.status_code}")
                print(resp.text[:500])
                return 1
            print("Probe OK (initialize HTTP 200)")
        except Exception as e:
            print(f"Probe connection failed: {e}")
            return 1

        http_client = httpx.AsyncClient(
            timeout=180.0,
            event_hooks={"request": [make_sign_request(region)]},
        )
    else:
        http_client = httpx.AsyncClient(timeout=180.0)

    failures = 0
    try:
        async with streamable_http_client(
            mcp_url, http_client=http_client, terminate_on_close=False
        ) as (read_stream, write_stream):
            async with ClientSession(read_stream, write_stream) as session:
                await asyncio.wait_for(session.initialize(), timeout=60)
                print("session.initialize() OK")

                tool_result = await asyncio.wait_for(session.list_tools(), timeout=60)
                names = {t.name for t in tool_result.tools}
                print(f"\nAvailable tools ({len(names)}):")
                for tool in tool_result.tools:
                    desc = (tool.description or "").replace("\n", " ")
                    print(f"  - {tool.name}: {desc[:100]}…")

                missing = EXPECTED_TOOLS - names
                if missing:
                    print(f"  FAIL: missing tools {sorted(missing)}")
                    failures += 1
                else:
                    print("  PASS: expected tools present")

                try:
                    resources = await asyncio.wait_for(
                        session.list_resources(), timeout=30
                    )
                    uris = [str(r.uri) for r in (resources.resources or [])]
                    print(f"\nResources ({len(uris)}):")
                    for uri in uris[:20]:
                        print(f"  - {uri}")
                    if any("skill://my-agentic-work-context/" in u for u in uris):
                        print("  PASS: skill resource listed")
                    else:
                        print("  WARN: skill://my-agentic-work-context/… not in list_resources")
                except Exception as e:
                    print(f"\nlist_resources skipped/failed: {e}")

                ok, status_text = await _call_and_report(
                    session, "context_status", {}
                )
                if not ok:
                    failures += 1

                table_arn = ""
                status_data = _parse_json(status_text) or {}
                cfg = status_data.get("config") or {}
                if isinstance(cfg, dict):
                    table_arn = (cfg.get("glue_query_table_arn") or "").strip()
                if not table_arn:
                    try:
                        table_arn = (
                            load_config().get("glue_query_table_arn") or ""
                        ).strip()
                    except Exception:
                        table_arn = ""

                ok, search_text = await _call_and_report(
                    session,
                    "context_search",
                    {
                        "query": query,
                        "search_type": "AUTO",
                        "max_results": 5,
                        "user_id": acl_user,
                    },
                )
                if not ok:
                    failures += 1

                ok, _ = await _call_and_report(
                    session,
                    "context_kb_retrieve",
                    {
                        "query": query,
                        "user_id": acl_user,
                        "max_results": 5,
                    },
                    timeout=120,
                )
                if not ok:
                    failures += 1

                node_id = _first_node_id(search_text)
                if node_id:
                    ok, _ = await _call_and_report(
                        session,
                        "context_traverse",
                        {
                            "node_id": node_id,
                            "direction": "BOTH",
                            "max_depth": 1,
                            "max_results": 10,
                        },
                    )
                    if not ok:
                        failures += 1
                else:
                    print("\n=== context_traverse ===")
                    print("  SKIP: no nodeId from search")

                if table_arn:
                    ok, _ = await _call_and_report(
                        session,
                        "context_execute_sql",
                        {
                            "statement": _count_sql(table_arn),
                            "table_arn": table_arn,
                        },
                        timeout=240,
                    )
                    if not ok:
                        failures += 1
                else:
                    print("\n=== context_execute_sql ===")
                    print("  FAIL: glue_query_table_arn missing")
                    failures += 1

                ok, _ = await _call_and_report(
                    session,
                    "context_agentic_retrieve",
                    {"message": message, "user_id": acl_user},
                    timeout=240,
                )
                if not ok:
                    failures += 1

    except Exception as e:
        print(f"MCP session failed: {e}")
        import traceback

        traceback.print_exc()
        return 1
    finally:
        await http_client.aclose()

    print("\n" + "=" * 60)
    if failures:
        print(f"MCP TEST FAILED ({failures} failure(s))")
        return 1
    print("MCP TEST PASSED")
    return 0


async def run_remote(query: str, message: str, user_id: str = "") -> int:
    config = load_config()
    try:
        mcp_url, region = resolve_mcp_url(config)
    except RuntimeError as e:
        print(f"Error: {e}")
        return 1

    print(f"Runtime: {config.get('agent_runtime_name')}")
    print(f"ARN: {config.get('agent_runtime_arn')}")
    return await run_mcp_session(
        mcp_url,
        sign=True,
        region=region,
        query=query,
        message=message,
        user_id=user_id,
    )


async def run_http(query: str, message: str, url: str, user_id: str = "") -> int:
    return await run_mcp_session(
        url,
        sign=False,
        region="",
        query=query,
        message=message,
        user_id=user_id,
    )


def main() -> int:
    parser = argparse.ArgumentParser(description="Test agentic-work-context MCP (AWS Context)")
    mode = parser.add_mutually_exclusive_group()
    mode.add_argument(
        "--local",
        action="store_true",
        help="In-process tool smoke test (boto3 Context API, no MCP transport)",
    )
    mode.add_argument(
        "--http",
        action="store_true",
        help="Connect to local MCP at --url (default http://127.0.0.1:8000/mcp)",
    )
    mode.add_argument(
        "--remote",
        action="store_true",
        help="AgentCore Runtime via SigV4 (default if neither --local nor --http)",
    )
    parser.add_argument(
        "--url",
        default="http://127.0.0.1:8000/mcp",
        help="Local MCP URL for --http",
    )
    parser.add_argument(
        "--query",
        default="businfo",
        help="Search query for context_search / context_kb_retrieve",
    )
    parser.add_argument(
        "--message",
        default="버스 도착 데이터(businfo) 건수는 얼마인가요?",
        help="Natural-language message for context_agentic_retrieve",
    )
    parser.add_argument(
        "--user-id",
        default="",
        help="ACL email for Managed KB userContext (default: config context_acl_user)",
    )
    args = parser.parse_args()

    if args.local:
        return run_local(args.query, args.message, args.user_id)
    if args.http:
        return asyncio.run(
            run_http(args.query, args.message, args.url, args.user_id)
        )
    return asyncio.run(run_remote(args.query, args.message, args.user_id))


if __name__ == "__main__":
    raise SystemExit(main())
