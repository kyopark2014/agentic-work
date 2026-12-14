"""Render the Knowledge Wiki wikilink graph with the shared pattern1/2/3 HTML.

Same presentation as the LLM Wiki graph (``graph/lib/pattern*_html.py``); only the
source differs: nodes/edges come from ``wiki_query.graph`` (wikilinks) instead of
graphify extraction. Artifacts live under ``<wiki>/_legacy/graph-out`` so they never
show up as wiki pages.
"""

from __future__ import annotations

import sys
from pathlib import Path
from typing import Any

import networkx as nx
from networkx.readwrite import json_graph

from knowledge_wiki import wiki_query
from knowledge_wiki.paths import LEGACY_SUBDIR
from knowledge_wiki import wiki_fs

_GRAPH_DIR = Path(__file__).resolve().parent.parent / "graph"
OUT_SUBDIR = f"{LEGACY_SUBDIR}/graph-out"
QUERY_URL = "/api/knowledge-wiki/graph/query"
TITLE = "Knowledge Wiki Graph"
SUBTITLE = "Knowledge Wiki 위키링크 그래프 · 노드 클릭 시 연결 정보를 볼 수 있습니다."
_UNGROUPED = "기타"


def out_dir(user_id: str | None) -> Path:
    path = wiki_fs.ensure_graph_layout(user_id) / OUT_SUBDIR
    path.mkdir(parents=True, exist_ok=True)
    return path


def graph_json_path(user_id: str | None) -> Path:
    return out_dir(user_id) / "graph.json"


def html_path(user_id: str | None) -> Path:
    return out_dir(user_id) / "app-graph.html"


def _pattern_file(user_id: str | None) -> Path:
    return out_dir(user_id) / ".pattern"


def get_pattern(user_id: str | None) -> str:
    _ensure_lib_path()
    from lib.patterns import DEFAULT_GRAPH_PATTERN, normalize_graph_pattern

    try:
        raw = _pattern_file(user_id).read_text(encoding="utf-8").strip()
    except OSError:
        raw = ""
    return normalize_graph_pattern(raw) if raw else DEFAULT_GRAPH_PATTERN


def set_pattern(user_id: str | None, pattern: str) -> str:
    _ensure_lib_path()
    from lib.patterns import normalize_graph_pattern

    pid = normalize_graph_pattern(pattern)
    _pattern_file(user_id).write_text(pid + "\n", encoding="utf-8")
    return pid


def _ensure_lib_path() -> None:
    root = str(_GRAPH_DIR)
    if root not in sys.path:
        sys.path.insert(0, root)


def build_graph(user_id: str | None, *, limit: int = 2000) -> tuple[nx.Graph, dict[int, list[str]]]:
    """Wikilink graph as networkx + communities (one per connected group)."""
    data = wiki_query.graph(user_id, limit=limit)
    root = wiki_fs.ensure_graph_layout(user_id)
    G = nx.Graph()
    for node in data["nodes"]:
        G.add_node(
            node["id"],
            label=node["id"],
            file_type=node.get("kind") or "document",
            source_file=str((root / node["path"]).resolve()),
            source_location=node["path"],
            group=node.get("group") or "",
        )
    for edge in data["edges"]:
        if edge["from"] in G and edge["to"] in G:
            G.add_edge(
                edge["from"], edge["to"], relation="wikilink", confidence="EXTRACTED"
            )

    by_group: dict[str, list[str]] = {}
    for nid, attrs in G.nodes(data=True):
        by_group.setdefault(attrs["group"] or _UNGROUPED, []).append(nid)
    ordered = sorted(by_group.items(), key=lambda kv: (kv[0] == _UNGROUPED, -len(kv[1])))
    communities: dict[int, list[str]] = {}
    for cid, (_, members) in enumerate(ordered):
        communities[cid] = members
        for nid in members:
            G.nodes[nid]["community"] = cid
    return G, communities


def republish(user_id: str | None, *, pattern: str | None = None) -> bool:
    """Rewrite graph.json + app-graph.html. False when the wiki has no nodes."""
    _ensure_lib_path()
    from lib.patterns import write_pattern_html

    G, communities = build_graph(user_id)
    if G.number_of_nodes() == 0:
        return False
    pid = set_pattern(user_id, pattern) if pattern else get_pattern(user_id)

    import json

    graph_json_path(user_id).write_text(
        json.dumps(json_graph.node_link_data(G, edges="links"), ensure_ascii=False),
        encoding="utf-8",
    )
    labels = {
        cid: " · ".join(
            sorted(members, key=lambda n: -G.degree(n))[:3]
        )
        for cid, members in communities.items()
    }
    write_pattern_html(
        pid,
        G,
        communities,
        html_path(user_id),
        title=TITLE,
        subtitle=SUBTITLE
        + f" ({G.number_of_nodes()} nodes / {G.number_of_edges()} edges)",
        community_labels=labels,
        query_url=QUERY_URL,
    )
    return True


def status(user_id: str | None) -> dict[str, Any]:
    return {"pattern": get_pattern(user_id), "exists": graph_json_path(user_id).is_file()}
