"""Filesystem helpers for the distilled knowledge wiki graph."""

from __future__ import annotations

import re
import threading
from pathlib import Path

from knowledge_wiki.paths import LEGACY_SUBDIR, ensure_layout, wiki_dir

_GRAPH_DIRS = ("entities", "relations", "metrics", "open_questions", "sources")
_ROOT_FILES = ("_schema.md", "_index.md", "SKILL.md", "escalations.md")
_file_locks: dict[str, threading.Lock] = {}
_locks_guard = threading.Lock()

_WIKILINK_RE = re.compile(r"\[\[([^\]]+)\]\]")
_MOVED_RE = re.compile(r"^MOVED TO\s+\[\[([^\]]+)\]\]\s*$", re.MULTILINE)


def _lock_for(path: Path) -> threading.Lock:
    key = str(path.resolve())
    with _locks_guard:
        lock = _file_locks.get(key)
        if lock is None:
            lock = threading.Lock()
            _file_locks[key] = lock
        return lock


def prompts_dir() -> Path:
    return Path(__file__).resolve().parent / "prompts"


def ensure_graph_layout(user_id: str | None) -> Path:
    ensure_layout(user_id)
    root = wiki_dir(user_id)
    for name in _GRAPH_DIRS:
        (root / name).mkdir(parents=True, exist_ok=True)
    schema_src = prompts_dir() / "_schema.md"
    schema_dst = root / "_schema.md"
    if schema_src.is_file() and not schema_dst.is_file():
        schema_dst.write_text(schema_src.read_text(encoding="utf-8"), encoding="utf-8")
    for name in ("_index.md", "SKILL.md", "escalations.md"):
        path = root / name
        if not path.is_file():
            if name == "_index.md":
                path.write_text(
                    "# Knowledge Wiki Index\n\n## Where to start\n\n"
                    "Read this index, then follow [[wikilinks]] into entities.\n\n"
                    "## Catalog\n\n",
                    encoding="utf-8",
                )
            elif name == "SKILL.md":
                path.write_text(
                    "---\nname: knowledge-wiki\n"
                    "description: Read distilled wiki pages; start at _index.md.\n---\n\n"
                    "# Knowledge Wiki\n\n"
                    "1. Open `_index.md` → Where to start\n"
                    "2. Follow entity/relation links\n"
                    "3. Cite `[source | as-of]`; report CONFLICT both sides\n",
                    encoding="utf-8",
                )
            else:
                path.write_text("# Escalations\n\n", encoding="utf-8")
    return root


def wiki_rel(root: Path, path: Path) -> str:
    return path.resolve().relative_to(root.resolve()).as_posix()


def safe_wiki_path(root: Path, rel: str) -> Path:
    cleaned = (rel or "").replace("\\", "/").lstrip("/").strip()
    if not cleaned or ".." in cleaned.split("/"):
        raise ValueError(f"Invalid wiki path: {rel}")
    path = (root / cleaned).resolve()
    path.relative_to(root.resolve())
    return path


def read_text(path: Path) -> str:
    if not path.is_file():
        return ""
    return path.read_text(encoding="utf-8", errors="replace")


def write_text(path: Path, content: str, *, verify: bool = True) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    with _lock_for(path):
        path.write_text((content or "").rstrip() + "\n", encoding="utf-8")
        if verify:
            back = path.read_text(encoding="utf-8", errors="replace")
            if (content or "").strip() and (content or "").strip() not in back:
                # tolerate trailing newline differences
                if (content or "").rstrip() + "\n" != back and (
                    content or ""
                ).rstrip() != back.rstrip():
                    raise IOError(f"Write verify failed for {path}")


def append_text(path: Path, chunk: str) -> None:
    if not (chunk or "").strip():
        return
    with _lock_for(path):
        prev = read_text(path)
        merged = (prev.rstrip() + "\n\n" + chunk.strip() + "\n") if prev.strip() else (
            chunk.strip() + "\n"
        )
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(merged, encoding="utf-8")


def append_lines(path: Path, lines: list[str]) -> None:
    cleaned = [ln.rstrip() for ln in lines if (ln or "").strip()]
    if not cleaned:
        return
    with _lock_for(path):
        prev = read_text(path)
        existing = set(prev.splitlines())
        to_add = [ln for ln in cleaned if ln not in existing]
        if not to_add:
            return
        body = prev.rstrip()
        block = "\n".join(to_add)
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text((body + "\n" + block + "\n") if body else block + "\n", encoding="utf-8")


def entity_frontmatter(
    *,
    name: str,
    description: str,
    aliases: list[str] | None = None,
    type_name: str = "topic",
) -> str:
    alias_list = aliases or []
    alias_yaml = "[" + ", ".join(f'"{a}"' for a in alias_list) + "]"
    return (
        "---\n"
        f"name: {name}\n"
        f"description: {description}\n"
        f"aliases: {alias_yaml}\n"
        "metadata:\n"
        f"  type: {type_name}\n"
        "---\n\n"
    )


def write_entity(
    root: Path,
    *,
    slug: str,
    name: str,
    description: str,
    body: str,
    aliases: list[str] | None = None,
    type_name: str = "topic",
    merge: bool = True,
) -> Path:
    path = root / "entities" / f"{slug}.md"
    header = entity_frontmatter(
        name=name, description=description, aliases=aliases, type_name=type_name
    )
    new_body = (body or "").strip()
    if merge and path.is_file():
        prev = read_text(path)
        if new_body and new_body not in prev:
            # Keep existing frontmatter; append body
            append_text(path, new_body)
        return path
    write_text(path, header + new_body + "\n")
    return path


def list_md_files(root: Path, subdir: str | None = None) -> list[Path]:
    base = root / subdir if subdir else root
    if not base.is_dir():
        return []
    out: list[Path] = []
    for path in sorted(base.rglob("*.md")):
        if path.name.startswith("."):
            continue
        rel_parts = path.relative_to(root).parts if root in path.parents else ()
        if rel_parts and rel_parts[0] == LEGACY_SUBDIR:
            continue  # upload/convert API working files are not wiki pages
        out.append(path)
    return out


def extract_wikilinks(text: str) -> list[str]:
    return [m.group(1).strip() for m in _WIKILINK_RE.finditer(text or "")]


def sweep_stubs(root: Path) -> list[str]:
    """Remove stub files that only contain MOVED TO, after rewriting references."""
    removed: list[str] = []
    entities = root / "entities"
    if not entities.is_dir():
        return removed
    stubs: dict[str, str] = {}
    for path in entities.glob("*.md"):
        text = read_text(path).strip()
        m = _MOVED_RE.search(text)
        if m and len(text) < 80:
            stubs[path.stem] = m.group(1).strip()
    if not stubs:
        return removed
    # Rewrite links in all md files
    for path in list_md_files(root):
        text = read_text(path)
        original = text
        for old, new in stubs.items():
            text = text.replace(f"[[{old}]]", f"[[{new}]]")
        if text != original:
            write_text(path, text, verify=False)
    for old in stubs:
        path = entities / f"{old}.md"
        if path.is_file():
            path.unlink()
            removed.append(f"entities/{old}.md")
    return removed


def source_documents(root: Path) -> list[Path]:
    """Return distill input markdown: sources/ (incl. vault/) first, else top-level."""
    sources = root / "sources"
    if sources.is_dir():
        files = [p for p in sorted(sources.rglob("*.md")) if p.is_file()]
        if files:
            return files
    skip = set(_ROOT_FILES) | {f"{d}" for d in _GRAPH_DIRS} | {LEGACY_SUBDIR}
    out: list[Path] = []
    for path in sorted(root.glob("*.md")):
        if path.name in skip or path.name.startswith("_"):
            continue
        out.append(path)
    return out
