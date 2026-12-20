"""MCP Apps (interactive UI) for knowledge-wiki."""

from __future__ import annotations

import logging
import os
import sys
from typing import Any

import caller_identity
import wiki_client as wiki
from mcp.server.apps import Apps, client_supports_apps
from mcp.server.mcpserver import Context
from mcp.types import CallToolResult, TextContent

logging.basicConfig(
    level=logging.INFO,
    format="%(filename)s:%(lineno)d | %(message)s",
    handlers=[logging.StreamHandler(sys.stderr)],
)
logger = logging.getLogger("knowledge-wiki-apps")

VIEW_URI = "ui://knowledge-wiki/viewer.html"
_HTML_PATH = os.path.join(
    os.path.dirname(os.path.abspath(__file__)), "ui", "dist", "wiki-viewer.html"
)

apps = Apps()


def _load_html() -> str:
    if not os.path.isfile(_HTML_PATH):
        raise FileNotFoundError(
            f"{_HTML_PATH} is missing; commit a minimal ui/dist/wiki-viewer.html"
        )
    with open(_HTML_PATH, "r", encoding="utf-8") as f:
        return f.read()


def _require_actor(actor_id: str = "") -> str:
    return wiki.resolve_actor_id(caller_identity.bind_actor(actor_id))


def _result(kind: str, payload: Any, text: str | None = None) -> CallToolResult:
    body = payload if isinstance(payload, dict) else {"data": payload}
    enriched = {"ok": True, "kind": kind, **body}
    return CallToolResult(
        content=[
            TextContent(
                type="text",
                text=text if text is not None else wiki.to_json(enriched),
            )
        ],
        structured_content=enriched,
    )


def _error(exc: Exception) -> CallToolResult:
    logger.error("%s", exc)
    return CallToolResult(
        content=[TextContent(type="text", text=wiki.to_json({"ok": False, "error": str(exc)}))],
        structured_content={"ok": False, "error": str(exc)},
    )


def _ui_supported(ctx: Context | None) -> bool:
    """Whether the client negotiated MCP Apps (``mimeTypes`` incl. mcp-app).

    Unknown/absent context counts as unsupported so the text stays model-friendly.
    """
    if ctx is None:
        return False
    try:
        return client_supports_apps(ctx)
    except Exception:  # noqa: BLE001 - capability lookup must never fail a tool call
        return False


def _graph_summary_text(enriched: dict[str, Any]) -> str:
    """Text-only fallback for ``wiki_graph`` (MCP Apps spec: servers SHOULD degrade
    to text when the client did not negotiate ``text/html;profile=mcp-app``).

    Counts, per-group sizes and the most-linked nodes instead of every node/edge,
    which grows with the wiki. ``structuredContent`` still carries the full graph.
    """
    nodes = [n for n in enriched.get("nodes") or [] if isinstance(n, dict)]
    edges = [e for e in enriched.get("edges") or [] if isinstance(e, dict)]
    degree: dict[str, int] = {}
    for e in edges:
        for end in (e.get("from"), e.get("to")):
            if end is not None:
                degree[str(end)] = degree.get(str(end), 0) + 1
    groups: dict[str, int] = {}
    for n in nodes:
        g = str(n.get("group") or "(none)")
        groups[g] = groups.get(g, 0) + 1
    top = sorted(degree.items(), key=lambda kv: kv[1], reverse=True)[:10]
    return wiki.to_json(
        {
            "ok": True,
            "kind": "graph",
            "compact": True,
            "nodes": len(nodes),
            "edges": len(edges),
            "groups": groups,
            "most_linked": [{"id": k, "links": v} for k, v in top],
            "hint": "Graph detail omitted for clients without MCP Apps UI support; "
            "use wiki_read / wiki_search for page contents.",
        }
    )


@apps.tool(resource_uri=VIEW_URI)
def wiki_graph(
    actor_id: str = wiki.DEFAULT_ACTOR_ID,
    limit: int = 200,
    ctx: Context | None = None,
) -> CallToolResult:
    """Return the wikilink graph (nodes/edges/groups) and render it as an interactive graph."""
    try:
        uid = _require_actor(actor_id)
        result = _result("graph", wiki.call("graph", actor_id=uid, limit=limit))
        supported = _ui_supported(ctx)
        logger.info("wiki_graph ui_supported=%s", supported)
        if not supported:
            enriched = result.structured_content or {}
            result = CallToolResult(
                content=[TextContent(type="text", text=_graph_summary_text(enriched))],
                structured_content=enriched,
            )
        return result
    except Exception as e:
        return _error(e)


apps.add_html_resource(
    VIEW_URI,
    _load_html(),
    title="Knowledge Wiki graph",
    description="Interactive wikilink graph of the distilled wiki",
    prefers_border=False,
)
