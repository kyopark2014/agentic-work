"""Streamable-stdio MCP server for AWS Context (agentic-work-context).

Exposes Search / Traverse / ExecuteSql / AgenticRetrieve tools and
Skills over MCP (``skills/my-agentic-work-context/SKILL.md``).
"""

from __future__ import annotations

import logging
import sys

import caller_identity
import context_client as ctx
from context_skills import skills
from mcp.server.mcpserver import MCPServer

logging.basicConfig(
    level=logging.INFO,
    format="%(filename)s:%(lineno)d | %(message)s",
    handlers=[logging.StreamHandler(sys.stderr)],
)
logger = logging.getLogger("agentic-work-context-mcp")

INSTRUCTIONS = """\
You query an AWS Context Agent Context that combines:
- Amazon Bedrock Managed Knowledge Base (agentic-work-managed-kb documents, ACL)
- AWS Glue Data Catalog businfo analytics (prefer businfo_parquet for SQL)

Follow skill://my-agentic-work-context/SKILL.md. Prefer tools over inventing data.
Workflow:
1. Schema/entity discovery → context_search (then context_traverse if needed)
2. Structured numbers → context_execute_sql on businfo_parquet ARN
3. Document ACL search → context_kb_retrieve (pass user_id email) or context_agentic_retrieve
4. Natural-language grounded answers → context_agentic_retrieve (ACL user_id supplements KB)
5. Health → context_status
Do not invent table rows or document quotes. Use tool JSON only.
Managed KB is ACL-enabled: without user_id (email) KB docs are empty.
"""

async def _bind_caller_identity(ctx_, call_next):
    """Verify the forwarded user token for this request before any tool runs."""
    request = getattr(ctx_, "request", None)
    caller_identity.set_from_headers(getattr(request, "headers", None))
    return await call_next(ctx_)


try:
    mcp = MCPServer(
        name="agentic-work-context",
        instructions=INSTRUCTIONS,
        extensions=[skills],
        middleware=[_bind_caller_identity],
    )
    logger.info("MCP server initialized (skills extension)")
except Exception as e:
    logger.error("Error initializing MCP server: %s", e)
    raise


def _ok(payload) -> str:
    return ctx.to_json(payload)


def _err(exc: Exception) -> str:
    logger.error("%s", exc)
    return ctx.to_json({"ok": False, "error": str(exc)})


@mcp.tool()
def context_status() -> str:
    """
    Return Agent Context + connection status and key ARNs from config.json.

    Use this first when unsure which Agent Context / Glue table / KB is wired.
    return: JSON with agentContext status, glue/kb connections, table ARNs
    """
    try:
        logger.info("context_status")
        return _ok(ctx.status())
    except Exception as e:
        return _err(e)


@mcp.tool()
def context_search(
    query: str,
    search_type: str = "AUTO",
    max_results: int = 10,
    user_id: str = "",
) -> str:
    """
    Search the Agent Context graph (SearchAgentContext).

    Finds Glue tables/columns and knowledge entities related to the query.
    Also supplements ACL Managed KB hits via Bedrock Retrieve when user_id
    (or config context_acl_user) is an email.

    query: natural language or keywords (e.g. businfo predicttime, Entra ID)
    search_type: AUTO | KEYWORD | SEMANTIC (default AUTO)
    max_results: 1–50 (default 10)
    user_id: ACL email for Managed KB (e.g. kyopark2014@gmail.com)
    return: JSON items (+ kbItems when ACL retrieve succeeds)
    """
    try:
        if not (query or "").strip():
            raise ValueError("query is required")
        user_id = caller_identity.bind_actor(user_id)
        logger.info("context_search query=%r type=%s", query, search_type)
        return _ok(
            ctx.search(
                query.strip(),
                search_type=(search_type or "AUTO").upper(),
                max_results=max_results,
                user_id=(user_id or "").strip() or None,
            )
        )
    except Exception as e:
        return _err(e)


@mcp.tool()
def context_kb_retrieve(
    query: str,
    user_id: str = "",
    max_results: int = 10,
) -> str:
    """
    Retrieve Managed KB documents with ACL userContext.

    Required for agentic-work-managed-kb (aclEnabled): pass the login email as user_id
    (or rely on config context_acl_user). Without it, ACL sources return 0 hits.

    query: natural language or keywords (e.g. Entra ID)
    user_id: ACL email (e.g. kyopark2014@gmail.com)
    max_results: 1–50 (default 10)
    return: JSON {sources[{documentId,title,uri,url,content}], items[{documentId,uri,url,title,text,score}], acl_user}
    """
    try:
        if not (query or "").strip():
            raise ValueError("query is required")
        user_id = caller_identity.bind_actor(user_id)
        logger.info("context_kb_retrieve query=%r", query)
        return _ok(
            ctx.kb_retrieve(
                query.strip(),
                user_id=(user_id or "").strip() or None,
                max_results=max_results,
            )
        )
    except Exception as e:
        return _err(e)


@mcp.tool()
def context_traverse(
    node_id: str,
    direction: str = "BOTH",
    max_depth: int = 1,
    max_results: int = 20,
) -> str:
    """
    Walk graph neighbors from a node (TraverseAgentContext).

    Call after context_search when you need related columns/tables/entities.
    node_id: nodeId from search results
    direction: BOTH | IN | OUT (default BOTH)
    max_depth: 1–3 (default 1)
    max_results: 1–50 (default 20)
    return: JSON neighbor items with depth and pathEdges
    """
    try:
        if not (node_id or "").strip():
            raise ValueError("node_id is required")
        logger.info("context_traverse node_id=%s", node_id)
        return _ok(
            ctx.traverse(
                node_id.strip(),
                direction=(direction or "BOTH").upper(),
                max_depth=max_depth,
                max_results=max_results,
            )
        )
    except Exception as e:
        return _err(e)


@mcp.tool()
def context_execute_sql(
    statement: str,
    table_arn: str = "",
) -> str:
    """
    Run SQL against Glue tables via AWS Context ExecuteSql.

    Prefer the Parquet snapshot table ARN from context_status
    (glue_query_table_arn / businfo_parquet). Identifiers must be double-quoted;
    FROM clause must use the full Glue table ARN.

    statement: SQL with quoted identifiers, e.g.
      SELECT COUNT(*) AS "cnt" FROM "arn:aws:glue:REGION:ACCT:table/businfo/businfo_parquet"
    table_arn: optional Glue table ARN (defaults to businfo_parquet from config)
    return: JSON {columns, rows}
    """
    try:
        if not (statement or "").strip():
            raise ValueError("statement is required")
        arns = [table_arn.strip()] if (table_arn or "").strip() else None
        logger.info("context_execute_sql bytes=%s", len(statement))
        return _ok(ctx.execute_sql(statement.strip(), table_arns=arns))
    except Exception as e:
        return _err(e)


@mcp.tool()
def context_agentic_retrieve(
    message: str,
    session_id: str = "",
    user_id: str = "",
) -> str:
    """
    High-level natural-language retrieval (AgenticRetrieve).

    Searches the graph and Managed KB. Tool result JSON leads with sources
    (for groundness / UI Reference) + citations + retrievedContext, then answer.

    Without TIP, Context AgenticRetrieve omits ACL KB docs; when user_id (or
    config context_acl_user) is set, results are supplemented via Bedrock
    Retrieve + userContext.

    message: user question in Korean or English
    session_id: optional session continuity id
    user_id: ACL email for Managed KB supplement (e.g. kyopark2014@gmail.com)
    return: JSON {sources[{documentId,title,uri,url,original_url,content}], sourceCount,
      citations, retrievedContext, answer, acl_user, kbRetrieveCount}
    """
    try:
        if not (message or "").strip():
            raise ValueError("message is required")
        user_id = caller_identity.bind_actor(user_id)
        logger.info("context_agentic_retrieve bytes=%s", len(message))
        return _ok(
            ctx.agentic_retrieve(
                message.strip(),
                session_id=(session_id or "").strip() or None,
                user_id=(user_id or "").strip() or None,
            )
        )
    except Exception as e:
        return _err(e)


if __name__ == "__main__":
    import os

    # AgentCore Runtime uses streamable-http; local LangChain/Claude Code use stdio.
    transport = (os.environ.get("MCP_TRANSPORT") or "streamable-http").strip().lower()
    if transport in ("stdio", "std-io"):
        mcp.run(transport="stdio")
    else:
        mcp.run(
            transport="streamable-http",
            host="0.0.0.0",
            port=int(os.environ.get("PORT") or "8000"),
            stateless_http=True,
        )
