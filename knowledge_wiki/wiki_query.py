"""Read-only query helpers over the distilled wiki (for MCP / API)."""

from __future__ import annotations

import re
from pathlib import Path
from typing import Any

from knowledge_wiki import wiki_fs
from knowledge_wiki.paths import LEGACY_SUBDIR, wiki_dir

_WIKILINK_RE = re.compile(r"\[\[([^\]]+)\]\]")


def _root(user_id: str | None) -> Path:
    return wiki_fs.ensure_graph_layout(user_id)


def tree(user_id: str | None) -> dict[str, Any]:
    root = _root(user_id)

    def walk(dir_path: Path) -> dict[str, Any]:
        children: list[dict[str, Any]] = []
        for child in sorted(dir_path.iterdir(), key=lambda p: (not p.is_dir(), p.name.lower())):
            if child.name.startswith(".") or (dir_path == root and child.name == LEGACY_SUBDIR):
                continue
            rel = wiki_fs.wiki_rel(root, child)
            if child.is_dir():
                children.append(
                    {"type": "folder", "path": rel, "name": child.name, "children": walk(child)["children"]}
                )
            elif child.suffix.lower() == ".md":
                children.append(
                    {
                        "type": "file",
                        "path": rel,
                        "name": child.name,
                        "bytes": child.stat().st_size,
                    }
                )
        return {"type": "folder", "path": wiki_fs.wiki_rel(root, dir_path) if dir_path != root else "", "children": children}

    payload = walk(root)
    payload["path"] = ""
    payload["name"] = "wiki"
    return payload


def list_files(
    user_id: str | None, *, prefix: str = "", ext: str = "md"
) -> dict[str, Any]:
    root = _root(user_id)
    base = wiki_fs.safe_wiki_path(root, prefix) if prefix else root
    if not base.exists():
        return {"files": [], "prefix": prefix}
    files: list[dict[str, Any]] = []
    paths = base.rglob("*") if base.is_dir() else []
    for path in sorted(paths):
        if not path.is_file():
            continue
        if wiki_fs.wiki_rel(root, path).split("/", 1)[0] == LEGACY_SUBDIR:
            continue
        if ext and ext != "*" and path.suffix.lower().lstrip(".") != ext.lstrip("."):
            continue
        rel = wiki_fs.wiki_rel(root, path)
        files.append(
            {
                "path": rel,
                "name": path.name,
                "bytes": path.stat().st_size,
                "type": "file",
            }
        )
    return {"files": files, "prefix": prefix, "count": len(files)}


def read(
    user_id: str | None, path: str, *, max_chars: int = 200_000
) -> dict[str, Any]:
    root = _root(user_id)
    target = wiki_fs.safe_wiki_path(root, path)
    if not target.is_file():
        raise FileNotFoundError(f"Not found: {path}")
    text = wiki_fs.read_text(target)
    truncated = False
    if len(text) > max_chars:
        text = text[:max_chars]
        truncated = True
    links = wiki_fs.extract_wikilinks(text)
    return {
        "path": wiki_fs.wiki_rel(root, target),
        "name": target.name,
        "content": text,
        "bytes": target.stat().st_size,
        "truncated": truncated,
        "wikilinks": links,
    }


def search(
    user_id: str | None, query: str, *, limit: int = 30
) -> dict[str, Any]:
    root = _root(user_id)
    q = (query or "").strip().lower()
    if not q:
        return {"hits": [], "query": query}
    hits: list[dict[str, Any]] = []
    for path in wiki_fs.list_md_files(root):
        text = wiki_fs.read_text(path)
        low = text.lower()
        if q not in low and q not in path.name.lower():
            continue
        idx = low.find(q)
        start = max(0, idx - 80) if idx >= 0 else 0
        snippet = text[start : start + 200].replace("\n", " ")
        hits.append(
            {
                "path": wiki_fs.wiki_rel(root, path),
                "name": path.name,
                "snippet": snippet,
            }
        )
        if len(hits) >= limit:
            break
    return {"hits": hits, "query": query, "count": len(hits)}


def grep(
    user_id: str | None, pattern: str, *, limit: int = 50
) -> dict[str, Any]:
    root = _root(user_id)
    try:
        rx = re.compile(pattern or "", re.IGNORECASE)
    except re.error as exc:
        raise ValueError(f"Invalid regex: {exc}") from exc
    matches: list[dict[str, Any]] = []
    for path in wiki_fs.list_md_files(root):
        for i, line in enumerate(wiki_fs.read_text(path).splitlines(), start=1):
            if rx.search(line):
                matches.append(
                    {
                        "path": wiki_fs.wiki_rel(root, path),
                        "line": i,
                        "text": line[:300],
                    }
                )
                if len(matches) >= limit:
                    return {"matches": matches, "pattern": pattern, "count": len(matches)}
    return {"matches": matches, "pattern": pattern, "count": len(matches)}


_GRAPH_SKIP_FILES = {"_schema", "SKILL"}
_GRAPH_SKIP_DIRS = {"sources"}
_GRAPH_HUBS = {"_index", "escalations"}


def graph(user_id: str | None, *, limit: int = 200) -> dict[str, Any]:
    """Wikilink graph. Skips schema/skill/source files, merges same-slug files.

    Node id is the slug (wikilink target); ``paths`` lists every file for that slug.
    ``kind`` is entity | hub | document, ``group`` is the connected cluster (hubs
    excluded) so a UI can color domains. Edges are deduplicated.
    """
    root = _root(user_id)
    nodes: dict[str, dict[str, Any]] = {}
    edges: list[dict[str, str]] = []
    seen: set[tuple[str, str]] = set()
    pending: list[tuple[str, str, str]] = []

    for path in wiki_fs.list_md_files(root):
        rel = wiki_fs.wiki_rel(root, path)
        top = rel.split("/", 1)[0] if "/" in rel else ""
        slug = path.stem
        if top in _GRAPH_SKIP_DIRS or (not top and slug in _GRAPH_SKIP_FILES):
            continue
        node = nodes.setdefault(
            slug, {"id": slug, "path": rel, "name": path.name, "paths": []}
        )
        node["paths"].append(rel)
        if top == "entities" or node["path"] == f"entities/{slug}.md":
            node["path"] = rel
        for target in wiki_fs.extract_wikilinks(wiki_fs.read_text(path)):
            t = target.split("|")[0].strip()
            if t and t != slug:
                pending.append((slug, t, rel))

    for src, t, rel in pending:
        if t not in nodes or (src, t) in seen:
            continue
        seen.add((src, t))
        edges.append({"from": src, "to": t, "from_path": rel})
        if len(edges) >= limit:
            break

    adj: dict[str, set[str]] = {n: set() for n in nodes}
    for e in edges:
        if e["from"] not in _GRAPH_HUBS and e["to"] not in _GRAPH_HUBS:
            adj[e["from"]].add(e["to"])
            adj[e["to"]].add(e["from"])
    def is_entity(slug: str) -> bool:
        return any(p.startswith("entities/") for p in nodes[slug]["paths"])

    group: dict[str, str] = {}
    for seed in sorted(nodes, key=lambda n: (not is_entity(n), -len(adj[n]), n)):
        if seed in group or seed in _GRAPH_HUBS:
            continue
        members = [seed]
        group[seed] = seed
        stack = [seed]
        while stack:
            cur = stack.pop()
            for nxt in adj[cur]:
                if nxt not in group:
                    group[nxt] = seed
                    members.append(nxt)
                    stack.append(nxt)
        if len(members) == 1:
            del group[seed]

    for slug, node in nodes.items():
        node["kind"] = (
            "hub"
            if slug in _GRAPH_HUBS
            else "entity"
            if is_entity(slug)
            else "document"
        )
        node["group"] = group.get(slug, "")
    return {"nodes": list(nodes.values()), "edges": edges}


def _source_count(user_id: str | None) -> int:
    from knowledge_wiki.distill import list_sources

    try:
        return len(list_sources(user_id, wiki_dir(user_id)))
    except Exception:  # noqa: BLE001
        return 0


def health(user_id: str | None) -> dict[str, Any]:
    root = wiki_dir(user_id)
    return {
        "ok": True,
        "wiki_dir": str(root),
        "exists": root.is_dir(),
        "source_count": _source_count(user_id),
        "entity_count": len(list((root / "entities").glob("*.md")))
        if (root / "entities").is_dir()
        else 0,
    }
