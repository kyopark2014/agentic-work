import logging
import sys
import json
import traceback
import re
import unicodedata
import boto3
import os
from contextlib import contextmanager
from urllib import parse
from urllib.parse import quote

logging.basicConfig(
    level=logging.INFO,  # Default to INFO level
    format='%(filename)s:%(lineno)d | %(message)s',
    handlers=[
        logging.StreamHandler(sys.stderr)
    ]
)
logger = logging.getLogger("utils")


def _load_unicode_paths():
    """Import the app-local Hangul path helper in either layout."""
    try:
        from application import unicode_paths
    except ImportError:
        import unicode_paths
    return unicode_paths


def nfc_text(value: str | None) -> str:
    """Compose Hangul so an NFD upload and an NFC lookup share one spelling."""
    return unicodedata.normalize("NFC", value or "")


def nfc_filename(filename: str | None, *, default: str = "") -> str:
    """Return a basename in NFC.

    macOS file pickers send decomposed Hangul (NFD). Linux paths and the
    agent look up composed Hangul (NFC), so store and address one spelling.
    """
    name = nfc_text(os.path.basename(filename or "").strip())
    name = name.replace("\x00", "")
    if name in {".", ".."}:
        return default
    return name or default

script_dir = os.path.dirname(os.path.abspath(__file__))
config_path = os.path.join(script_dir, "config.json")
favorite_tools_path = os.path.join(script_dir, "favorite_tools.json")
# ECS /mnt/app-data and Runtime /mnt/workspace both mount the S3 bucket root.
def _default_session_storage_dir() -> str:
    """Prefer ECS app-data mount, then Runtime workspace, then local fallback."""
    for candidate in ("/mnt/app-data", "/mnt/workspace"):
        if os.path.isdir(candidate):
            return candidate
    return os.path.join(script_dir, ".session_storage")


SESSION_STORAGE_DIR = os.environ.get("SESSION_STORAGE_DIR") or _default_session_storage_dir()

# Empty: workspace objects live at the bucket root, matching the S3 Files mount.
S3_FILES_SESSION_PREFIX = ""


def _on_shared_s3files_mount(path: str) -> bool:
    """True when path is already on the bucket-root NFS mount.

    Re-uploading those bytes with the S3 API races S3 Files export.
    """
    if (S3_FILES_SESSION_PREFIX or "").strip("/"):
        return False
    try:
        real = os.path.realpath(path)
    except OSError:
        return False
    for mount in ("/mnt/app-data", "/mnt/workspace"):
        if not os.path.isdir(mount):
            continue
        root = os.path.realpath(mount)
        if real == root or real.startswith(root + os.sep):
            return True
    return False


def session_object_key(*parts: str) -> str:
    """Join a session object key, prefixing only when a legacy prefix is set."""
    cleaned: list[str] = []
    prefix = (S3_FILES_SESSION_PREFIX or "").strip("/")
    if prefix:
        cleaned.append(prefix)
    for part in parts:
        text = str(part or "").strip("/")
        if text:
            cleaned.append(text)
    return "/".join(cleaned)


def identity_email(user_id: str | None) -> str | None:
    """Return login email for ACL/TIP when *user_id* contains ``@``; else None."""
    if not user_id:
        return None
    value = str(user_id).strip()
    if "@" not in value:
        return None
    return value.lower() or None


def sanitize_user_path_segment(user_id: str | None) -> str | None:
    """Return a safe single path segment for per-user workspace folders, or None.

    Login identity may be a full email, but S3/mount paths use the local-part
    only (``user@domain`` → ``user``) for shorter, URL-safe prefixes.
    """
    if not user_id:
        return None
    segment = str(user_id).strip()
    if "@" in segment:
        segment = segment.split("@", 1)[0].strip()
    # Collapse path separators so user_id cannot escape the intended prefix.
    segment = (
        segment.replace("/", "_").replace("\\", "_").replace("..", "_")
    )
    return segment or None


def get_user_artifacts_dir(user_id: str | None) -> str:
    """Logical path for user artifacts (Runtime /mnt/workspace when present)."""
    segment = sanitize_user_path_segment(user_id) or "default"
    root = "/mnt/workspace" if os.path.isdir("/mnt/workspace") else SESSION_STORAGE_DIR
    return os.path.join(root, segment, "artifacts")


def ensure_user_artifacts_dir(user_id: str | None) -> str:
    """Create artifacts dir under Runtime workspace when available; skip on ECS app-data."""
    artifacts_dir = get_user_artifacts_dir(user_id)
    if not os.path.isdir("/mnt/workspace") and os.path.isdir("/mnt/app-data"):
        return artifacts_dir
    os.makedirs(artifacts_dir, exist_ok=True)
    logger.info("user artifacts dir ready: %s", artifacts_dir)
    return artifacts_dir


def get_user_skills_dir(user_id: str | None) -> str:
    """Logical path for user skills (Runtime /mnt/workspace only).

    Web UI discovers skill-creator skills via S3
    (``{user}/skills/`` on the bucket root), not a separate prefix.
    """
    segment = sanitize_user_path_segment(user_id) or "default"
    root = "/mnt/workspace" if os.path.isdir("/mnt/workspace") else SESSION_STORAGE_DIR
    return os.path.join(root, segment, "skills")


def ensure_user_skills_dir(user_id: str | None) -> str:
    """Create user skills dir under the Runtime workspace mount when available."""
    skills_dir = get_user_skills_dir(user_id)
    # ECS mounts app-data only — do not create a misleading skills/ tree there.
    if not os.path.isdir("/mnt/workspace") and os.path.isdir("/mnt/app-data"):
        return skills_dir
    os.makedirs(skills_dir, exist_ok=True)
    logger.info("user skills dir ready: %s", skills_dir)
    return skills_dir


def get_user_graph_dir(user_id: str | None) -> str:
    """Absolute path to {SESSION_STORAGE_DIR}/{user_id}/graph (does not create)."""
    segment = sanitize_user_path_segment(user_id)
    if not segment:
        segment = "default"
    return os.path.join(SESSION_STORAGE_DIR, segment, "graph")


def ensure_user_graph_dir(user_id: str | None) -> str:
    """Create session graph workspace: corpus/ + out/ (shared extract+publish).

    Returns the graph root: {SESSION_STORAGE_DIR}/{user_id}/graph
    """
    segment = sanitize_user_path_segment(user_id)
    if not segment:
        raise ValueError(
            "Invalid user_id for graph path; expected a plain user id, "
            "not a signed session cookie"
        )
    graph_dir = os.path.join(SESSION_STORAGE_DIR, segment, "graph")
    for name in ("corpus", "out"):
        os.makedirs(os.path.join(graph_dir, name), exist_ok=True)
    logger.info("user graph dir ready: %s", graph_dir)
    return graph_dir


def user_graph_html_path(user_id: str | None) -> str:
    """Published HTML: {SESSION_STORAGE_DIR}/{user_id}/graph/out/graph.html"""
    segment = sanitize_user_path_segment(user_id) or "default"
    return os.path.join(SESSION_STORAGE_DIR, segment, "graph", "out", "graph.html")

def get_user_wiki_dir(user_id: str | None) -> str:
    """Per-user wiki root: ``{SESSION_STORAGE_DIR}/{user_id}/wiki``.

    Replaces the old global ``AGENT_WIKI_DIR`` (~/Documents/wiki) so each
    login user gets an isolated raw/ + graphify-out/ tree.
    """
    segment = sanitize_user_path_segment(user_id)
    if not segment:
        segment = "default"
    return os.path.join(SESSION_STORAGE_DIR, segment, "wiki")


def get_wiki_dir(user_id: str | None = None) -> str:
    """Alias for :func:`get_user_wiki_dir` (requires ``user_id`` in multi-user use)."""
    return get_user_wiki_dir(user_id)


def ensure_user_wiki_dir(user_id: str | None) -> str:
    """Create ``{user}/wiki``, ``raw/``, ``graphify-out/`` and return wiki root."""
    segment = sanitize_user_path_segment(user_id)
    if not segment:
        raise ValueError(
            "Invalid user_id for wiki path; expected a plain user id, "
            "not a signed session cookie"
        )
    wiki = os.path.join(SESSION_STORAGE_DIR, segment, "wiki")
    for name in ("", "raw", "graphify-out", os.path.join("graphify-out", "converted")):
        os.makedirs(os.path.join(wiki, name) if name else wiki, exist_ok=True)
    logger.info("user wiki dir ready: %s", wiki)
    return wiki


def ensure_wiki_dir(user_id: str | None = None) -> str:
    """Alias for :func:`ensure_user_wiki_dir`."""
    return ensure_user_wiki_dir(user_id)


# ---------------------------------------------------------------------------
# Documents (projects + drawings) — per-user under session_storage/{user}/documents
# ---------------------------------------------------------------------------

def get_user_documents_dir(user_id: str | None) -> str:
    """Per-user Documents root: ``{SESSION_STORAGE_DIR}/{user_id}/documents``."""
    segment = sanitize_user_path_segment(user_id)
    if not segment:
        segment = "default"
    return os.path.join(SESSION_STORAGE_DIR, segment, "documents")


def _ensure_documents_on_path() -> str:
    """Put ``agentic-work/documents`` on ``sys.path`` so ``doc_list`` is importable."""
    docs_pkg = os.path.join(os.path.dirname(script_dir), "documents")
    if docs_pkg not in sys.path:
        sys.path.insert(0, docs_pkg)
    return docs_pkg


def ensure_user_documents_dir(user_id: str | None) -> str:
    """Create ``{user}/documents`` with ``projects|drawings/{docs,markdown,json}``."""
    segment = sanitize_user_path_segment(user_id)
    if not segment:
        raise ValueError(
            "Invalid user_id for documents path; expected a plain user id, "
            "not a signed session cookie"
        )
    docs_dir = os.path.join(SESSION_STORAGE_DIR, segment, "documents")
    for name in (
        "",
        "projects",
        os.path.join("projects", "docs"),
        os.path.join("projects", "markdown"),
        os.path.join("projects", "json"),
        "drawings",
        os.path.join("drawings", "docs"),
        os.path.join("drawings", "markdown"),
        os.path.join("drawings", "json"),
        "out",
        os.path.join("out", "converted"),
        os.path.join("out", "converted", ".pdf_pages"),
    ):
        os.makedirs(os.path.join(docs_dir, name) if name else docs_dir, exist_ok=True)
    try:
        _ensure_documents_on_path()
        from doc_list import (
            DRAWINGS,
            PROJECTS,
            doc_list_path,
            empty_doc_list,
            ensure_registry_layout,
            migrate_flat_registry_layout,
            save_doc_list,
            sync_doc_list_with_filesystem,
        )

        def _has_source_files(reg) -> bool:
            migrate_flat_registry_layout(docs_dir, reg)
            ensure_registry_layout(docs_dir, reg)
            sources = os.path.join(docs_dir, reg.dir_name, "docs")
            if not os.path.isdir(sources):
                return False
            return any(
                os.path.isfile(os.path.join(sources, n)) for n in os.listdir(sources)
            )

        if not doc_list_path(docs_dir, PROJECTS).is_file():
            if _has_source_files(PROJECTS):
                sync_doc_list_with_filesystem(
                    docs_dir, user_id=segment, registry=PROJECTS
                )
            else:
                save_doc_list(
                    docs_dir, empty_doc_list(user_id=segment), registry=PROJECTS
                )
        else:
            migrate_flat_registry_layout(docs_dir, PROJECTS)
            ensure_registry_layout(docs_dir, PROJECTS)

        if not doc_list_path(docs_dir, DRAWINGS).is_file():
            if _has_source_files(DRAWINGS):
                sync_doc_list_with_filesystem(
                    docs_dir, user_id=segment, registry=DRAWINGS
                )
            else:
                save_doc_list(
                    docs_dir, empty_doc_list(user_id=segment), registry=DRAWINGS
                )
        else:
            migrate_flat_registry_layout(docs_dir, DRAWINGS)
            ensure_registry_layout(docs_dir, DRAWINGS)
    except Exception:
        logger.debug("documents doc_list ensure skipped", exc_info=True)
    logger.debug("user documents dir ready: %s", docs_dir)
    return docs_dir


def documents_converted_dir(user_id: str | None = None) -> str:
    return os.path.join(documents_out_dir(user_id), "converted")


def documents_out_dir(user_id: str | None = None) -> str:
    return os.path.join(get_user_documents_dir(user_id), "out")


def documents_projects_dir(user_id: str | None = None) -> str:
    """Registry root: ``…/documents/projects`` (contains docs/markdown/json)."""
    return os.path.join(get_user_documents_dir(user_id), "projects")


def documents_projects_docs_dir(user_id: str | None = None) -> str:
    """Originals: ``…/documents/projects/docs``."""
    path = os.path.join(documents_projects_dir(user_id), "docs")
    os.makedirs(path, exist_ok=True)
    return path


def documents_projects_markdown_dir(user_id: str | None = None) -> str:
    path = os.path.join(documents_projects_dir(user_id), "markdown")
    os.makedirs(path, exist_ok=True)
    return path


def documents_projects_json_dir(user_id: str | None = None) -> str:
    path = os.path.join(documents_projects_dir(user_id), "json")
    os.makedirs(path, exist_ok=True)
    return path


def documents_project_list_path(user_id: str | None = None) -> str:
    return os.path.join(get_user_documents_dir(user_id), "project_list.json")


def documents_drawings_dir(user_id: str | None = None) -> str:
    """Registry root: ``…/documents/drawings`` (contains docs/markdown/json)."""
    return os.path.join(get_user_documents_dir(user_id), "drawings")


def documents_drawings_docs_dir(user_id: str | None = None) -> str:
    path = os.path.join(documents_drawings_dir(user_id), "docs")
    os.makedirs(path, exist_ok=True)
    return path


def documents_drawings_markdown_dir(user_id: str | None = None) -> str:
    path = os.path.join(documents_drawings_dir(user_id), "markdown")
    os.makedirs(path, exist_ok=True)
    return path


def documents_drawings_json_dir(user_id: str | None = None) -> str:
    path = os.path.join(documents_drawings_dir(user_id), "json")
    os.makedirs(path, exist_ok=True)
    return path


def documents_drawings_list_path(user_id: str | None = None) -> str:
    return os.path.join(get_user_documents_dir(user_id), "drawings_list.json")


def _documents_docs_dest_path(docs_dir: str, filename: str) -> tuple[str, str, str]:
    """Return ``(dest_path, sanitized_name, original_basename)``."""
    original = nfc_filename(filename, default="upload.bin").replace("\x00", "_") or "upload.bin"
    try:
        _ensure_documents_on_path()
        from doc_list import sanitize_documents_filename

        safe = sanitize_documents_filename(original)
    except Exception:
        safe = original.replace(" ", "_")
        safe = "".join(c if (c.isalnum() or c in "._-") else "_" for c in safe)
        while "__" in safe:
            safe = safe.replace("__", "_")
        stem, ext = os.path.splitext(safe)
        safe = f"{stem.strip('._-') or 'document'}{ext.lower()}"
    return os.path.join(docs_dir, safe), safe, original


def save_documents_project_upload(
    filename: str,
    data: bytes,
    *,
    user_id: str | None = None,
) -> dict[str, object]:
    """Sanitize filename, write into ``{user}/documents/projects/docs``, update project_list."""
    if data is None or len(data) == 0:
        raise ValueError("저장할 파일이 없습니다.")

    root = ensure_user_documents_dir(user_id)
    try:
        _ensure_documents_on_path()
        from doc_list import PROJECTS, ensure_registry_layout, migrate_flat_registry_layout

        migrate_flat_registry_layout(root, PROJECTS)
        ensure_registry_layout(root, PROJECTS)
    except Exception:
        pass
    projects = documents_projects_dir(user_id)
    sources = documents_projects_docs_dir(user_id)
    dest, safe_name, original_name = _documents_docs_dest_path(sources, filename)
    overwritten = os.path.isfile(dest)
    with open(dest, "wb") as f:
        f.write(data)

    segment = sanitize_user_path_segment(user_id) or "default"
    try:
        _ensure_documents_on_path()
        from doc_list import PROJECTS, upsert_document

        upsert_document(
            root,
            filename=safe_name,
            source_path=os.path.abspath(dest),
            bytes_size=len(data),
            status="uploaded",
            user_id=segment,
            extra={
                "original_filename": original_name,
                "sanitized": original_name != safe_name,
            },
            registry=PROJECTS,
        )
    except Exception:
        logger.exception("Failed to update documents project_list after upload")

    return {
        "documents_dir": root,
        "projects_dir": projects,
        "docs_dir": sources,
        "raw_dir": sources,
        "saved": {
            "name": safe_name,
            "original_filename": original_name,
            "sanitized": original_name != safe_name,
            "path": dest,
            "bytes": len(data),
            "overwritten": overwritten,
        },
        "count": 1,
        "project_list": documents_project_list_path(user_id),
    }


def save_documents_drawing_upload(
    filename: str,
    data: bytes,
    *,
    user_id: str | None = None,
) -> dict[str, object]:
    """Sanitize filename, write into ``{user}/documents/drawings/docs``, update drawings_list."""
    if data is None or len(data) == 0:
        raise ValueError("저장할 파일이 없습니다.")

    root = ensure_user_documents_dir(user_id)
    try:
        _ensure_documents_on_path()
        from doc_list import DRAWINGS, ensure_registry_layout, migrate_flat_registry_layout

        migrate_flat_registry_layout(root, DRAWINGS)
        ensure_registry_layout(root, DRAWINGS)
    except Exception:
        pass
    drawings = documents_drawings_dir(user_id)
    sources = documents_drawings_docs_dir(user_id)
    dest, safe_name, original_name = _documents_docs_dest_path(sources, filename)
    overwritten = os.path.isfile(dest)
    with open(dest, "wb") as f:
        f.write(data)

    segment = sanitize_user_path_segment(user_id) or "default"
    try:
        _ensure_documents_on_path()
        from doc_list import DRAWINGS, upsert_document

        upsert_document(
            root,
            filename=safe_name,
            source_path=os.path.abspath(dest),
            bytes_size=len(data),
            status="uploaded",
            user_id=segment,
            extra={
                "original_filename": original_name,
                "sanitized": original_name != safe_name,
            },
            registry=DRAWINGS,
        )
    except Exception:
        logger.exception("Failed to update documents drawings_list after upload")

    return {
        "documents_dir": root,
        "drawings_dir": drawings,
        "docs_dir": sources,
        "raw_dir": sources,
        "saved": {
            "name": safe_name,
            "original_filename": original_name,
            "sanitized": original_name != safe_name,
            "path": dest,
            "bytes": len(data),
            "overwritten": overwritten,
        },
        "count": 1,
        "drawings_list": documents_drawings_list_path(user_id),
    }


def _list_documents_source_files(sources_dir: str) -> list[dict[str, object]]:
    if not os.path.isdir(sources_dir):
        return []
    out: list[dict[str, object]] = []
    try:
        names = sorted(os.listdir(sources_dir))
    except OSError:
        return []
    for name in names:
        path = os.path.join(sources_dir, name)
        if not os.path.isfile(path):
            continue
        try:
            size = os.path.getsize(path)
            mtime = os.path.getmtime(path)
        except OSError:
            continue
        out.append({"name": name, "path": path, "bytes": size, "mtime": mtime})
    return out


def list_documents_project_files(user_id: str | None = None) -> list[dict[str, object]]:
    try:
        _ensure_documents_on_path()
        from doc_list import PROJECTS, migrate_flat_registry_layout

        migrate_flat_registry_layout(get_user_documents_dir(user_id), PROJECTS)
    except Exception:
        pass
    return _list_documents_source_files(documents_projects_docs_dir(user_id))


def list_documents_drawing_files(user_id: str | None = None) -> list[dict[str, object]]:
    try:
        _ensure_documents_on_path()
        from doc_list import DRAWINGS, migrate_flat_registry_layout

        migrate_flat_registry_layout(get_user_documents_dir(user_id), DRAWINGS)
    except Exception:
        pass
    return _list_documents_source_files(documents_drawings_docs_dir(user_id))


def is_documents_foundation_model_parser_enabled(user_id: str | None) -> bool:
    return bool(
        load_user_settings(user_id).get(
            "documents_foundation_model_parser_enabled", True
        )
    )


def set_documents_foundation_model_parser_enabled(
    enabled: bool, *, user_id: str | None
) -> bool:
    settings = save_user_settings(
        user_id, documents_foundation_model_parser_enabled=bool(enabled)
    )
    return bool(settings.get("documents_foundation_model_parser_enabled", True))


def is_documents_parallel_processing_enabled(user_id: str | None) -> bool:
    return bool(
        load_user_settings(user_id).get("documents_parallel_processing_enabled", True)
    )


def set_documents_parallel_processing_enabled(
    enabled: bool, *, user_id: str | None
) -> bool:
    settings = save_user_settings(
        user_id, documents_parallel_processing_enabled=bool(enabled)
    )
    return bool(settings.get("documents_parallel_processing_enabled", True))


def wiki_graphify_out_dir(user_id: str | None = None) -> str:
    """``{SESSION_STORAGE}/{user}/wiki/graphify-out``."""
    return os.path.join(get_user_wiki_dir(user_id), "graphify-out")


def wiki_graph_html_path(user_id: str | None = None) -> str:
    """Pattern UI HTML served by /api/wiki/graph (Force Atlas / Neo4j / Holistic)."""
    return os.path.join(wiki_graphify_out_dir(user_id), "app-graph.html")


def wiki_graph_json_path(user_id: str | None = None) -> str:
    return os.path.join(wiki_graphify_out_dir(user_id), "graph.json")


def wiki_graph_pattern_path(user_id: str | None = None) -> str:
    return os.path.join(wiki_graphify_out_dir(user_id), ".wiki_graph_pattern")


def get_wiki_graph_pattern(user_id: str | None = None) -> str:
    """Selected Wiki Graph HTML pattern (pattern1|2|3)."""
    path = wiki_graph_pattern_path(user_id)
    if os.path.isfile(path):
        try:
            with open(path, "r", encoding="utf-8") as f:
                raw = f.read().strip()
            if raw:
                return normalize_graph_pattern(raw)
        except OSError:
            pass
    return DEFAULT_GRAPH_PATTERN


def set_wiki_graph_pattern(
    pattern: object | None, user_id: str | None = None
) -> str:
    """Persist Wiki Graph pattern under the user's graphify-out."""
    pid = normalize_graph_pattern(pattern)
    out = wiki_graphify_out_dir(user_id)
    os.makedirs(out, exist_ok=True)
    with open(wiki_graph_pattern_path(user_id), "w", encoding="utf-8") as f:
        f.write(pid + "\n")
    return pid


MAX_WIKI_SOURCE_FOLDERS = 3


def wiki_sources_path(user_id: str | None = None) -> str:
    """Per-user sources file: ``{SESSION_STORAGE}/{user}/wiki/wiki_sources.json``."""
    return os.path.join(get_user_wiki_dir(user_id), "wiki_sources.json")


def _normalize_wiki_source_path(value: object | None) -> str | None:
    raw = str(value or "").strip()
    if not raw:
        return None
    return os.path.abspath(os.path.expanduser(raw))


def _normalize_wiki_source_url(value: object | None) -> str | None:
    raw = str(value or "").strip()
    if not raw:
        return None
    lower = raw.lower()
    if not (lower.startswith("http://") or lower.startswith("https://")):
        raise ValueError(f"URL은 http:// 또는 https:// 로 시작해야 합니다: {raw}")
    return raw


def _default_wiki_sources_doc() -> dict[str, list[str]]:
    return {
        "AGENT_WIKI_SOURCES": [],
        "AGENT_WIKI_URLS": [],
        "AGENT_WIKI_FILES": [],
    }


def _read_wiki_sources_file(path: str) -> dict[str, list[str]] | None:
    if not os.path.isfile(path):
        return None
    try:
        with open(path, "r", encoding="utf-8") as f:
            raw = json.load(f)
        if not isinstance(raw, dict):
            return None
        doc = _default_wiki_sources_doc()
        folders = raw.get("AGENT_WIKI_SOURCES")
        urls = raw.get("AGENT_WIKI_URLS")
        files = raw.get("AGENT_WIKI_FILES")
        if isinstance(folders, list):
            doc["AGENT_WIKI_SOURCES"] = [str(x) for x in folders]
        if isinstance(urls, list):
            doc["AGENT_WIKI_URLS"] = [str(x) for x in urls]
        if isinstance(files, list):
            doc["AGENT_WIKI_FILES"] = [str(x) for x in files]
        return doc
    except Exception as e:
        logger.warning("Failed to load wiki sources %s: %s", path, e)
        return None


def load_wiki_sources(user_id: str | None = None) -> dict[str, list[str]]:
    """Load Wiki Sync folders/URLs/files from ``{user}/wiki/wiki_sources.json``."""
    path = wiki_sources_path(user_id)
    doc = _read_wiki_sources_file(path)
    if doc is not None:
        return doc
    return _default_wiki_sources_doc()


def _write_wiki_sources_doc(
    doc: dict[str, list[str]], *, user_id: str | None = None
) -> None:
    ensure_user_wiki_dir(user_id)
    path = wiki_sources_path(user_id)
    payload = {
        "AGENT_WIKI_SOURCES": list(doc.get("AGENT_WIKI_SOURCES") or []),
        "AGENT_WIKI_URLS": list(doc.get("AGENT_WIKI_URLS") or []),
        "AGENT_WIKI_FILES": list(doc.get("AGENT_WIKI_FILES") or []),
    }
    tmp = path + ".tmp"
    with open(tmp, "w", encoding="utf-8") as f:
        json.dump(payload, f, indent=2, ensure_ascii=False)
        f.write("\n")
    os.replace(tmp, path)


def get_wiki_source_folders(user_id: str | None = None) -> list[str]:
    """Configured Wiki Sync source folders (max 3) for the user.

    Empty list → Sync falls back to ``{wiki}/raw`` if present, else wiki root.
    """
    raw = load_wiki_sources(user_id).get("AGENT_WIKI_SOURCES") or []
    out: list[str] = []
    seen: set[str] = set()
    for item in raw:
        path = _normalize_wiki_source_path(item)
        if not path or path in seen:
            continue
        seen.add(path)
        out.append(path)
        if len(out) >= MAX_WIKI_SOURCE_FOLDERS:
            break
    return out


def get_wiki_source_urls(user_id: str | None = None) -> list[str]:
    """Append-only URL ingest history for the user (audit trail)."""
    raw = load_wiki_sources(user_id).get("AGENT_WIKI_URLS") or []
    out: list[str] = []
    for item in raw:
        try:
            url = _normalize_wiki_source_url(item)
        except ValueError:
            text = str(item or "").strip()
            if text:
                out.append(text)
            continue
        if url:
            out.append(url)
    return out


def get_wiki_source_files(user_id: str | None = None) -> list[str]:
    """Append-only uploaded document paths under ``{wiki}/raw``."""
    raw = load_wiki_sources(user_id).get("AGENT_WIKI_FILES") or []
    out: list[str] = []
    for item in raw:
        path = _normalize_wiki_source_path(item)
        if path:
            out.append(path)
    return out


def append_wiki_source_files(
    paths: list[str], *, user_id: str | None = None
) -> list[str]:
    """Append saved raw document paths to wiki_sources.json (dedupe by path)."""
    doc = load_wiki_sources(user_id)
    history = list(doc.get("AGENT_WIKI_FILES") or [])
    seen = {os.path.abspath(os.path.expanduser(p)) for p in history if p}
    added = 0
    for item in paths:
        path = _normalize_wiki_source_path(item)
        if not path or path in seen:
            continue
        history.append(path)
        seen.add(path)
        added += 1
    _write_wiki_sources_doc(
        {
            "AGENT_WIKI_SOURCES": list(doc.get("AGENT_WIKI_SOURCES") or []),
            "AGENT_WIKI_URLS": list(doc.get("AGENT_WIKI_URLS") or []),
            "AGENT_WIKI_FILES": history,
        },
        user_id=user_id,
    )
    if added:
        logger.info(
            "wiki sources appended files user=%s count=%s",
            sanitize_user_path_segment(user_id) or "default",
            added,
        )
    return history


def set_wiki_source_folders(
    folders: list[object] | None, user_id: str | None = None
) -> list[str]:
    """Persist up to 3 Wiki Sync source folders for the user."""
    return set_wiki_sources(folders=folders, user_id=user_id)["folders"]


def browse_wiki_source_dirs(
    path: object | None = None, *, user_id: str | None = None
) -> dict[str, object]:
    """List child directories for the Wiki Configure source picker."""
    home = os.path.abspath(os.path.expanduser("~"))
    documents = os.path.join(home, "Documents")
    wiki = get_user_wiki_dir(user_id)

    raw = str(path or "").strip()
    if raw:
        target = _normalize_wiki_source_path(raw)
    elif os.path.isdir(documents):
        target = documents
    else:
        target = home
    if not target or not os.path.isdir(target):
        raise ValueError(f"폴더가 없습니다: {raw or target}")

    parent = os.path.dirname(target)
    if parent == target:
        parent = None

    entries: list[dict[str, str]] = []
    try:
        names = sorted(os.listdir(target), key=str.lower)
    except OSError as exc:
        raise ValueError(f"폴더를 읽을 수 없습니다: {target}") from exc

    for name in names:
        if name.startswith("."):
            continue
        child = os.path.join(target, name)
        if not os.path.isdir(child):
            continue
        entries.append({"name": name, "path": child})

    shortcuts: list[dict[str, str]] = []
    for name, candidate in (
        ("Home", home),
        ("Documents", documents),
        ("Wiki", wiki),
        ("Wiki raw", os.path.join(wiki, "raw")),
    ):
        if os.path.isdir(candidate):
            shortcuts.append({"name": name, "path": candidate})

    return {
        "path": target,
        "parent": parent,
        "dirs": entries,
        "shortcuts": shortcuts,
    }


def append_wiki_source_url(
    url: str, *, user_id: str | None = None
) -> list[str]:
    """Append a URL to the user's ingest history."""
    normalized = _normalize_wiki_source_url(url)
    if not normalized:
        raise ValueError("URL이 비어 있습니다.")
    doc = load_wiki_sources(user_id)
    history = list(doc.get("AGENT_WIKI_URLS") or [])
    history.append(normalized)
    folders = list(doc.get("AGENT_WIKI_SOURCES") or [])
    files = list(doc.get("AGENT_WIKI_FILES") or [])
    _write_wiki_sources_doc(
        {
            "AGENT_WIKI_SOURCES": folders,
            "AGENT_WIKI_URLS": history,
            "AGENT_WIKI_FILES": files,
        },
        user_id=user_id,
    )
    logger.info(
        "wiki sources appended URL user=%s history=%s",
        sanitize_user_path_segment(user_id) or "default",
        normalized,
    )
    return history


def ingest_wiki_url(url: str, *, user_id: str | None = None) -> dict[str, object]:
    """Fetch a URL into the user's ``{wiki}/raw`` and append URL history."""
    from pathlib import Path

    from graphify.ingest import ingest

    normalized = _normalize_wiki_source_url(url)
    if not normalized:
        raise ValueError("URL이 비어 있습니다.")
    wiki = Path(ensure_user_wiki_dir(user_id))
    raw_dir = wiki / "raw"
    raw_dir.mkdir(parents=True, exist_ok=True)
    path = ingest(normalized, raw_dir)
    history = append_wiki_source_url(normalized, user_id=user_id)
    return {"url": normalized, "path": str(path), "urls": history}


def _wiki_raw_dest_path(raw_dir: "Path", filename: str) -> "Path":
    """Sanitize upload name under ``raw/``. Same name → overwrite."""
    from pathlib import Path

    raw_dir = Path(raw_dir)
    name = nfc_filename(filename, default="upload.bin")
    # Block path traversal in uploaded names.
    name = name.replace("\x00", "").replace("/", "_").replace("\\", "_")
    if not name or name in (".", ".."):
        name = "upload.bin"
    return raw_dir / name


def save_wiki_raw_uploads(
    files: list[tuple[str, bytes]],
    *,
    user_id: str | None = None,
) -> dict[str, object]:
    """Write uploaded files into ``{user}/wiki/raw`` (overwrite same filename)."""
    from pathlib import Path

    if not files:
        raise ValueError("업로드할 파일이 없습니다.")

    wiki = Path(ensure_user_wiki_dir(user_id))
    raw_dir = wiki / "raw"
    raw_dir.mkdir(parents=True, exist_ok=True)

    saved: list[dict[str, object]] = []
    for filename, data in files:
        if data is None:
            continue
        dest = _wiki_raw_dest_path(raw_dir, filename)
        overwritten = dest.is_file()
        dest.write_bytes(data)
        saved.append(
            {
                "name": dest.name,
                "path": str(dest),
                "bytes": len(data),
                "overwritten": overwritten,
            }
        )
        logger.info(
            "wiki raw upload user=%s → %s (%s bytes%s)",
            sanitize_user_path_segment(user_id) or "default",
            dest,
            len(data),
            ", overwrite" if overwritten else "",
        )

    if not saved:
        raise ValueError("저장할 파일이 없습니다.")

    file_history = append_wiki_source_files(
        [str(item["path"]) for item in saved],
        user_id=user_id,
    )

    return {
        "wiki_dir": str(wiki),
        "raw_dir": str(raw_dir),
        "saved": saved,
        "count": len(saved),
        "files": file_history,
    }


def save_wiki_raw_from_s3(
    *,
    file_name: str,
    s3_key: str,
    user_id: str | None = None,
    expected_size: int | None = None,
) -> dict[str, object]:
    """Copy a browser-staged S3 object into ``{user}/wiki/raw`` and register it.

    Used by ``POST /api/wiki/raw/complete`` after a presigned PUT.
    """
    from pathlib import Path

    safe_name = nfc_filename(file_name, default="upload.bin")
    expected_key = wiki_raw_upload_s3_key(safe_name, user_id=user_id)
    key = (s3_key or "").strip()
    if nfc_text(key) != nfc_text(expected_key):
        raise ValueError("Invalid upload target")

    head = head_session_upload_object(key)
    if not head:
        raise FileNotFoundError("Uploaded object not found")
    content_length = int(head.get("content_length") or 0)
    if content_length <= 0:
        raise ValueError("Empty file")
    if expected_size is not None and content_length != expected_size:
        raise ValueError(
            f"Uploaded size mismatch (expected {expected_size}, got {content_length})"
        )

    wiki = Path(ensure_user_wiki_dir(user_id))
    raw_dir = wiki / "raw"
    raw_dir.mkdir(parents=True, exist_ok=True)
    dest = _wiki_raw_dest_path(raw_dir, safe_name)
    overwritten = dest.is_file()

    # Prefer server-side copy into the canonical wiki inbox key. Writing only
    # via download_file→S3 Files mount can fail or lag; copy_object makes the
    # object visible to subsequent Sync/detect immediately.
    segment = _sanitize_s3_user_segment(user_id) or "default"
    dest_key = session_object_key(segment, "wiki", "raw", dest.name)
    resolved_key = key
    unicode_paths = _load_unicode_paths()
    for spelling in unicode_paths.path_spellings(key):
        try:
            with _without_env_proxies():
                s3_client = boto3.client(
                    service_name="s3", region_name=bedrock_region
                )
                s3_client.copy_object(
                    Bucket=s3_bucket,
                    CopySource={"Bucket": s3_bucket, "Key": spelling},
                    Key=dest_key,
                )
            resolved_key = spelling
            logger.info(
                "wiki raw S3 copy s3://%s/%s → s3://%s/%s",
                s3_bucket,
                spelling,
                s3_bucket,
                dest_key,
            )
            break
        except Exception:
            logger.debug(
                "wiki raw S3 copy miss key=%s: %s",
                spelling,
                traceback.format_exc(),
            )
    else:
        logger.warning(
            "wiki raw S3 copy failed for %s — falling back to download only",
            key,
        )

    size = download_s3_object_to_path(resolved_key, str(dest))
    if size <= 0:
        # Mount may lag behind copy_object; trust HEAD of the dest key.
        head_dest = head_session_upload_object(dest_key)
        size = int((head_dest or {}).get("content_length") or 0)
        if size <= 0:
            raise ValueError("Empty file")
    if expected_size is not None and size != expected_size:
        raise ValueError(
            f"Downloaded size mismatch (expected {expected_size}, got {size})"
        )

    saved = {
        "name": dest.name,
        "path": str(dest),
        "bytes": size,
        "overwritten": overwritten,
        "s3_key": dest_key,
        "staging_key": resolved_key,
    }
    logger.info(
        "wiki raw from S3 user=%s → %s (%s bytes%s)",
        sanitize_user_path_segment(user_id) or "default",
        dest,
        size,
        ", overwrite" if overwritten else "",
    )
    file_history = append_wiki_source_files([str(dest)], user_id=user_id)
    return {
        "wiki_dir": str(wiki),
        "raw_dir": str(raw_dir),
        "saved": [saved],
        "count": 1,
        "files": file_history,
    }


def set_wiki_sources(
    *,
    folders: list[object] | None = None,
    user_id: str | None = None,
) -> dict[str, list[str]]:
    """Persist Wiki Sync folders for the user (URL/file history preserved)."""
    doc = load_wiki_sources(user_id)
    url_history = list(doc.get("AGENT_WIKI_URLS") or [])
    file_history = list(doc.get("AGENT_WIKI_FILES") or [])

    if folders is None:
        cleaned_folders = get_wiki_source_folders(user_id)
    else:
        cleaned_folders = []
        seen_f: set[str] = set()
        for item in folders or []:
            path = _normalize_wiki_source_path(item)
            if not path or path in seen_f:
                continue
            if not os.path.isdir(path):
                raise ValueError(f"폴더가 없습니다: {path}")
            seen_f.add(path)
            cleaned_folders.append(path)
            if len(cleaned_folders) >= MAX_WIKI_SOURCE_FOLDERS:
                break

    _write_wiki_sources_doc(
        {
            "AGENT_WIKI_SOURCES": cleaned_folders,
            "AGENT_WIKI_URLS": url_history,
            "AGENT_WIKI_FILES": file_history,
        },
        user_id=user_id,
    )
    logger.info(
        "wiki sources saved user=%s folders=%s url_history=%s files=%s",
        sanitize_user_path_segment(user_id) or "default",
        cleaned_folders,
        len(url_history),
        len(file_history),
    )
    return {
        "folders": cleaned_folders,
        "urls": get_wiki_source_urls(user_id),
        "files": get_wiki_source_files(user_id),
    }



# Extract caches are not needed for Runtime recall_graph_memory.
_GRAPH_MIRROR_SKIP_DIR_NAMES = frozenset({"cache", "graphify-out"})
_PROXY_ENV_KEYS = (
    "HTTP_PROXY",
    "HTTPS_PROXY",
    "http_proxy",
    "https_proxy",
    "ALL_PROXY",
    "all_proxy",
)


@contextmanager
def _without_env_proxies():
    """Drop HTTP(S)_PROXY for the block (Cursor agent proxies break local boto3)."""
    saved = {key: os.environ.pop(key, None) for key in _PROXY_ENV_KEYS}
    try:
        yield
    finally:
        for key, value in saved.items():
            if value is not None:
                os.environ[key] = value


def sync_user_graph_to_runtime_storage(user_id: str | None) -> dict[str, int]:
    """Mirror ECS/local graph onto the shared bucket root for AgentCore Runtime.

    Runtime mounts the bucket root at ``/mnt/workspace``. After each successful
    pipeline/publish, upload ``{user}/graph/`` to
    ``s3://{bucket}/{user}/graph/`` so Runtime can read
    ``/mnt/workspace/{user}/graph/out/graph.json``.

    Returns counts: ``{"uploaded": N, "deleted": M}``. Missing graph or S3
    config → empty counts (logged, not raised).
    """
    segment = sanitize_user_path_segment(user_id)
    if not segment:
        return {"uploaded": 0, "deleted": 0}

    graph_root = get_user_graph_dir(user_id)
    if _on_shared_s3files_mount(graph_root):
        logger.info("skip graph→runtime mirror: %s is on the shared bucket-root mount", graph_root)
        return {"uploaded": 0, "deleted": 0}
    graph_json = os.path.join(graph_root, "out", "graph.json")
    if not os.path.isfile(graph_json):
        logger.info(
            "skip graph→runtime mirror: no graph.json for %s at %s",
            segment,
            graph_json,
        )
        return {"uploaded": 0, "deleted": 0}

    try:
        cfg = load_config()
    except Exception:
        cfg = {}
    bucket = (cfg.get("s3_bucket") if isinstance(cfg, dict) else None) or s3_bucket
    region = (cfg.get("region") if isinstance(cfg, dict) else None) or bedrock_region
    if not bucket:
        logger.warning("skip graph→runtime mirror: s3_bucket not configured")
        return {"uploaded": 0, "deleted": 0}

    dest_prefix = session_object_key(segment, "graph") + "/"
    local_files: dict[str, str] = {}
    for dirpath, dirnames, filenames in os.walk(graph_root):
        dirnames[:] = [d for d in dirnames if d not in _GRAPH_MIRROR_SKIP_DIR_NAMES]
        for name in filenames:
            abs_path = os.path.join(dirpath, name)
            rel = os.path.relpath(abs_path, graph_root).replace(os.sep, "/")
            local_files[rel] = abs_path

    if not local_files:
        return {"uploaded": 0, "deleted": 0}

    uploaded = 0
    failed = 0
    deleted = 0
    # Local uvicorn often inherits Cursor's ephemeral HTTP(S)_PROXY
    # (127.0.0.1:61xxx). That proxy dies with the agent session and breaks
    # every boto3 upload — clear env proxies for this sync only.
    with _without_env_proxies():
        s3 = boto3.client("s3", region_name=region)
        for rel, abs_path in sorted(local_files.items()):
            key = f"{dest_prefix}{rel}"
            try:
                s3.upload_file(abs_path, bucket, key)
                uploaded += 1
            except Exception as e:
                failed += 1
                logger.warning("graph mirror upload failed %s: %s", key, e)
        if failed:
            logger.warning(
                "graph→runtime mirror incomplete user=%s uploaded=%s failed=%s",
                segment,
                uploaded,
                failed,
            )

        try:
            paginator = s3.get_paginator("list_objects_v2")
            remote_keys: list[str] = []
            for page in paginator.paginate(Bucket=bucket, Prefix=dest_prefix):
                for obj in page.get("Contents") or []:
                    key = obj.get("Key") or ""
                    if key and not key.endswith("/"):
                        remote_keys.append(key)
            keep = {f"{dest_prefix}{rel}" for rel in local_files}
            stale = [key for key in remote_keys if key not in keep]
            for key in stale:
                try:
                    s3.delete_object(Bucket=bucket, Key=key)
                    deleted += 1
                except Exception as e:
                    logger.warning("graph mirror delete failed %s: %s", key, e)
        except Exception as e:
            logger.warning("graph mirror list/delete skipped for %s: %s", segment, e)

    logger.info(
        "Mirrored graph → runtime storage user=%s uploaded=%s deleted=%s prefix=s3://%s/%s",
        segment,
        uploaded,
        deleted,
        bucket,
        dest_prefix,
    )
    return {"uploaded": uploaded, "deleted": deleted}


_WIKI_MIRROR_SKIP_DIR_NAMES = frozenset({"cache"})
WIKI_SYNC_STATUS_FILENAME = ".wiki_sync_status.json"


def mirror_wiki_sync_status_to_runtime(user_id: str | None) -> bool:
    """Push ``.wiki_sync_status.json`` so Runtime MCP can detect in-progress wiki jobs."""
    segment = sanitize_user_path_segment(user_id)
    if not segment:
        return False

    status_local = os.path.join(wiki_graphify_out_dir(user_id), WIKI_SYNC_STATUS_FILENAME)
    if not os.path.isfile(status_local):
        return False
    if _on_shared_s3files_mount(status_local):
        return True

    try:
        cfg = load_config()
    except Exception:
        cfg = {}
    bucket = (cfg.get("s3_bucket") if isinstance(cfg, dict) else None) or s3_bucket
    region = (cfg.get("region") if isinstance(cfg, dict) else None) or bedrock_region
    if not bucket:
        logger.warning("skip wiki sync status mirror: s3_bucket not configured")
        return False

    key = session_object_key(
        segment, "wiki", "graphify-out", WIKI_SYNC_STATUS_FILENAME
    )
    with _without_env_proxies():
        s3 = boto3.client("s3", region_name=region)
        try:
            s3.upload_file(status_local, bucket, key)
            logger.info("Mirrored wiki sync status → s3://%s/%s", bucket, key)
            return True
        except Exception as e:
            logger.warning("wiki sync status mirror failed %s: %s", key, e)
            return False


def sync_user_wiki_to_runtime_storage(user_id: str | None) -> dict[str, int]:
    """Mirror local wiki onto the bucket root for AgentCore Runtime ``recall_wiki``.

    Uploads ``{user}/wiki/`` (including ``graphify-out/``) to
    ``s3://{bucket}/{user}/wiki/``.
    """
    segment = sanitize_user_path_segment(user_id)
    if not segment:
        return {"uploaded": 0, "deleted": 0}

    wiki_root = get_user_wiki_dir(user_id)
    if _on_shared_s3files_mount(wiki_root):
        logger.info("skip wiki→runtime mirror: %s is on the shared bucket-root mount", wiki_root)
        return {"uploaded": 0, "deleted": 0}
    graph_json = wiki_graph_json_path(user_id)
    if not os.path.isfile(graph_json):
        logger.info(
            "skip wiki→runtime mirror: no graph.json for %s at %s",
            segment,
            graph_json,
        )
        return {"uploaded": 0, "deleted": 0}

    try:
        cfg = load_config()
    except Exception:
        cfg = {}
    bucket = (cfg.get("s3_bucket") if isinstance(cfg, dict) else None) or s3_bucket
    region = (cfg.get("region") if isinstance(cfg, dict) else None) or bedrock_region
    if not bucket:
        logger.warning("skip wiki→runtime mirror: s3_bucket not configured")
        return {"uploaded": 0, "deleted": 0}

    dest_prefix = session_object_key(segment, "wiki") + "/"
    local_files: dict[str, str] = {}
    for dirpath, dirnames, filenames in os.walk(wiki_root):
        dirnames[:] = [d for d in dirnames if d not in _WIKI_MIRROR_SKIP_DIR_NAMES]
        for name in filenames:
            abs_path = os.path.join(dirpath, name)
            rel = os.path.relpath(abs_path, wiki_root).replace(os.sep, "/")
            local_files[rel] = abs_path

    if not local_files:
        return {"uploaded": 0, "deleted": 0}

    uploaded = 0
    failed = 0
    deleted = 0
    with _without_env_proxies():
        s3 = boto3.client("s3", region_name=region)
        for rel, abs_path in sorted(local_files.items()):
            key = f"{dest_prefix}{rel}"
            try:
                s3.upload_file(abs_path, bucket, key)
                uploaded += 1
            except Exception as e:
                failed += 1
                logger.warning("wiki mirror upload failed %s: %s", key, e)
        if failed:
            logger.warning(
                "wiki→runtime mirror incomplete user=%s uploaded=%s failed=%s",
                segment,
                uploaded,
                failed,
            )

        try:
            paginator = s3.get_paginator("list_objects_v2")
            remote_keys: list[str] = []
            for page in paginator.paginate(Bucket=bucket, Prefix=dest_prefix):
                for obj in page.get("Contents") or []:
                    key = obj.get("Key") or ""
                    if key and not key.endswith("/"):
                        remote_keys.append(key)
            keep = {f"{dest_prefix}{rel}" for rel in local_files}
            stale = [key for key in remote_keys if key not in keep]
            for key in stale:
                try:
                    s3.delete_object(Bucket=bucket, Key=key)
                    deleted += 1
                except Exception as e:
                    logger.warning("wiki mirror delete failed %s: %s", key, e)
        except Exception as e:
            logger.warning("wiki mirror list/delete skipped for %s: %s", segment, e)

    logger.info(
        "Mirrored wiki → runtime storage user=%s uploaded=%s deleted=%s prefix=s3://%s/%s",
        segment,
        uploaded,
        deleted,
        bucket,
        dest_prefix,
    )
    return {"uploaded": uploaded, "deleted": deleted}


GRAPH_PATTERNS = ("pattern1", "pattern2", "pattern3")
DEFAULT_GRAPH_PATTERN = "pattern1"

_DEFAULT_USER_SETTINGS: dict[str, object] = {
    "knowledge_graph_enabled": True,
    "graph_pattern": DEFAULT_GRAPH_PATTERN,
    "foundation_model_parser_enabled": False,
    "wiki_parallel_processing_enabled": True,
    "documents_foundation_model_parser_enabled": True,
    "documents_parallel_processing_enabled": True,
}


def normalize_graph_pattern(value: object | None) -> str:
    raw = str(value or "").strip().lower().replace(" ", "").replace("_", "")
    aliases = {
        "pattern1": "pattern1",
        "p1": "pattern1",
        "1": "pattern1",
        "forceatlas": "pattern1",
        "pattern2": "pattern2",
        "p2": "pattern2",
        "2": "pattern2",
        "neo4j": "pattern2",
        "neo4jexplore": "pattern2",
        "pattern3": "pattern3",
        "p3": "pattern3",
        "3": "pattern3",
        "holistic": "pattern3",
        "holisticview": "pattern3",
    }
    return aliases.get(raw, DEFAULT_GRAPH_PATTERN)


def get_user_settings_path(user_id: str | None) -> str:
    """Absolute path to {SESSION_STORAGE_DIR}/{user_id}/settings.json (does not create)."""
    segment = sanitize_user_path_segment(user_id) or "default"
    return os.path.join(SESSION_STORAGE_DIR, segment, "settings.json")


def _normalize_string_list(value: object) -> list[str]:
    """Return a cleaned list of non-empty strings (stable order, no duplicates)."""
    if not isinstance(value, list):
        return []
    out: list[str] = []
    seen: set[str] = set()
    for item in value:
        if not isinstance(item, str):
            continue
        name = item.strip()
        if not name or name in seen:
            continue
        seen.add(name)
        out.append(name)
    return out


def load_user_settings(user_id: str | None) -> dict[str, object]:
    """Load per-user UI/feature settings. Missing file → defaults (KG on).

    ``skills`` / ``mcp_servers`` are omitted until the user has saved them so
    callers can fall back to favorite_tools.json.
    """
    settings = dict(_DEFAULT_USER_SETTINGS)
    path = get_user_settings_path(user_id)
    if not os.path.isfile(path):
        return settings
    try:
        with open(path, "r", encoding="utf-8") as f:
            raw = json.load(f)
        if isinstance(raw, dict):
            if "knowledge_graph_enabled" in raw:
                settings["knowledge_graph_enabled"] = bool(raw["knowledge_graph_enabled"])
            if "graph_pattern" in raw:
                settings["graph_pattern"] = normalize_graph_pattern(raw.get("graph_pattern"))
            if "foundation_model_parser_enabled" in raw:
                settings["foundation_model_parser_enabled"] = bool(
                    raw["foundation_model_parser_enabled"]
                )
            if "wiki_parallel_processing_enabled" in raw:
                settings["wiki_parallel_processing_enabled"] = bool(
                    raw["wiki_parallel_processing_enabled"]
                )
            if "documents_foundation_model_parser_enabled" in raw:
                settings["documents_foundation_model_parser_enabled"] = bool(
                    raw["documents_foundation_model_parser_enabled"]
                )
            if "documents_parallel_processing_enabled" in raw:
                settings["documents_parallel_processing_enabled"] = bool(
                    raw["documents_parallel_processing_enabled"]
                )
            if "skills" in raw:
                settings["skills"] = _normalize_string_list(raw.get("skills"))
            if "mcp_servers" in raw:
                settings["mcp_servers"] = _normalize_string_list(raw.get("mcp_servers"))
            for flag in (
                "guardrail_enabled",
                "memory_enabled",
                "llm_gateway_enabled",
            ):
                if flag in raw:
                    settings[flag] = bool(raw[flag])
            if "model_name" in raw and isinstance(raw.get("model_name"), str):
                name = raw["model_name"].strip()
                if name:
                    settings["model_name"] = name
    except (OSError, json.JSONDecodeError) as e:
        logger.warning("Failed to load user settings %s: %s", path, e)
    return settings


def save_user_settings(user_id: str | None, **updates: object) -> dict[str, object]:
    """Merge updates into per-user settings.json and return the full settings."""
    segment = sanitize_user_path_segment(user_id)
    if not segment:
        raise ValueError(
            "Invalid user_id for settings path; expected a plain user id, "
            "not a signed session cookie"
        )
    user_dir = os.path.join(SESSION_STORAGE_DIR, segment)
    os.makedirs(user_dir, exist_ok=True)
    settings = load_user_settings(user_id)
    for key, value in updates.items():
        if key == "knowledge_graph_enabled":
            settings[key] = bool(value)
        elif key == "graph_pattern":
            settings[key] = normalize_graph_pattern(value)
        elif key == "foundation_model_parser_enabled":
            settings[key] = bool(value)
        elif key == "wiki_parallel_processing_enabled":
            settings[key] = bool(value)
        elif key == "documents_foundation_model_parser_enabled":
            settings[key] = bool(value)
        elif key == "documents_parallel_processing_enabled":
            settings[key] = bool(value)
        elif key in (
            "guardrail_enabled",
            "memory_enabled",
            "llm_gateway_enabled",
        ):
            settings[key] = bool(value)
        elif key == "model_name":
            name = str(value or "").strip()
            if name:
                settings[key] = name
        elif key == "skills":
            settings[key] = _normalize_string_list(value)
        elif key == "mcp_servers":
            settings[key] = _normalize_string_list(value)
    path = get_user_settings_path(user_id)
    with open(path, "w", encoding="utf-8") as f:
        json.dump(settings, f, indent=2, ensure_ascii=False)
        f.write("\n")
    logger.info("user settings saved: %s -> %s", path, settings)
    return settings


def is_knowledge_graph_enabled(user_id: str | None) -> bool:
    """True when Knowledge Graph feature is on (default)."""
    return bool(load_user_settings(user_id).get("knowledge_graph_enabled", True))


def is_foundation_model_parser_enabled(user_id: str | None) -> bool:
    """True when Wiki Sync uses multimodal PDF→images→LLM (default: False)."""
    return bool(
        load_user_settings(user_id).get("foundation_model_parser_enabled", False)
    )


def set_foundation_model_parser_enabled(
    enabled: bool, *, user_id: str | None
) -> bool:
    """Persist Foundation Model Parser toggle; returns the stored value."""
    settings = save_user_settings(
        user_id, foundation_model_parser_enabled=bool(enabled)
    )
    return bool(settings.get("foundation_model_parser_enabled", False))


def is_wiki_parallel_processing_enabled(user_id: str | None) -> bool:
    """True when Wiki Sync uses parallel page + semantic chunk LLM calls (default: True)."""
    return bool(
        load_user_settings(user_id).get("wiki_parallel_processing_enabled", True)
    )


def set_wiki_parallel_processing_enabled(
    enabled: bool, *, user_id: str | None
) -> bool:
    """Persist Wiki parallel page/semantic processing toggle; returns the stored value."""
    settings = save_user_settings(
        user_id, wiki_parallel_processing_enabled=bool(enabled)
    )
    return bool(settings.get("wiki_parallel_processing_enabled", True))


def is_hybrid_graph_search_enabled() -> bool:
    """True when config.json hybrid_graph_search is enable (embedding vector search)."""
    cfg = load_config() or {}
    raw = str(cfg.get("hybrid_graph_search") or "").strip().lower()
    return raw in {"enable", "enabled", "on", "true", "1", "yes"}


def get_graph_pattern(user_id: str | None) -> str:
    """Selected Knowledge Graph HTML pattern (pattern1|pattern2|pattern3)."""
    return normalize_graph_pattern(
        load_user_settings(user_id).get("graph_pattern", DEFAULT_GRAPH_PATTERN)
    )



def get_user_skills_list_path(user_id: str | None) -> str:
    """Absolute path to {SESSION_STORAGE_DIR}/{user_id}/skills.list (does not create)."""
    segment = sanitize_user_path_segment(user_id) or "default"
    return os.path.join(SESSION_STORAGE_DIR, segment, "skills.list")


def _list_skill_dir_names(skills_dir: str) -> list[str]:
    """Return subdirectory names that contain SKILL.md."""
    if not os.path.isdir(skills_dir):
        return []
    names: list[str] = []
    try:
        entries = sorted(os.listdir(skills_dir))
    except OSError as e:
        logger.warning("Failed to list skills directory %s: %s", skills_dir, e)
        return []
    for entry in entries:
        if os.path.isfile(os.path.join(skills_dir, entry, "SKILL.md")):
            names.append(entry)
    return names


def _list_user_skill_names_from_s3(user_id: str | None) -> list[str]:
    """List skill-creator skill dirs under s3://{bucket}/{user}/skills/.

    ECS and Runtime share the bucket root; user skills live at this key.
    Only directories that contain SKILL.md are included.
    """
    if not user_id:
        return []
    segment = sanitize_user_path_segment(user_id)
    if not segment:
        return []
    try:
        cfg = load_config()
    except Exception:
        cfg = {}
    bucket = (cfg.get("s3_bucket") if isinstance(cfg, dict) else None) or globals().get(
        "s3_bucket"
    )
    region = (cfg.get("region") if isinstance(cfg, dict) else None) or globals().get(
        "bedrock_region", "us-west-2"
    )
    if not bucket:
        # Fall back to local workspace mount when present (local/runtime).
        return _list_skill_dir_names(get_user_skills_dir(user_id))

    prefix = session_object_key(segment, "skills") + "/"
    try:
        s3 = boto3.client("s3", region_name=region)
        paginator = s3.get_paginator("list_objects_v2")
        names: list[str] = []
        for page in paginator.paginate(Bucket=bucket, Prefix=prefix, Delimiter="/"):
            for entry in page.get("CommonPrefixes") or []:
                child = (entry.get("Prefix") or "").rstrip("/")
                name = child.rsplit("/", 1)[-1] if child else ""
                if name:
                    names.append(name)

        confirmed: list[str] = []
        for name in sorted(names):
            key = f"{prefix}{name}/SKILL.md"
            try:
                s3.head_object(Bucket=bucket, Key=key)
            except Exception:
                continue
            confirmed.append(name)
            logger.info("Skill discovered (s3): %s", name)
        return confirmed
    except Exception as e:
        logger.warning("Failed to list user skills from S3 for %s: %s", user_id, e)
        return _list_skill_dir_names(get_user_skills_dir(user_id))


def _load_skills_list_file(path: str) -> list[str]:
    try:
        with open(path, "r", encoding="utf-8") as f:
            return [
                line.strip()
                for line in f
                if line.strip() and not line.strip().startswith("#")
            ]
    except FileNotFoundError:
        return []
    except OSError as e:
        logger.warning("Failed to read skills.list %s: %s", path, e)
        return []


def _seed_skill_names(user_id: str | None) -> list[str]:
    """Builtin application/skills.list + skill-creator skills from S3 session prefix."""
    default_path = os.path.join(script_dir, "skills.list")
    builtin = _load_skills_list_file(default_path)
    user_skills = _list_user_skill_names_from_s3(user_id)
    merged: list[str] = []
    seen: set[str] = set()
    for name in builtin + user_skills:
        if name not in seen:
            merged.append(name)
            seen.add(name)
    return merged


def write_user_skills_list(user_id: str | None, names: list[str] | None = None) -> str:
    """Write {SESSION_STORAGE_DIR}/{user_id}/skills.list and return its path."""
    path = get_user_skills_list_path(user_id)
    os.makedirs(os.path.dirname(path), exist_ok=True)
    merged = names if names is not None else _seed_skill_names(user_id)
    with open(path, "w", encoding="utf-8") as f:
        f.write("\n".join(merged) + ("\n" if merged else ""))
    logger.info(
        "wrote user skills.list (%d skills) -> %s",
        len(merged),
        path,
    )
    return path


def update_user_skills_list(user_id: str | None) -> str:
    """Rewrite per-user skills.list from application/skills.list + S3 user skills."""
    return write_user_skills_list(user_id)


def ensure_user_skills_list(user_id: str | None) -> str:
    """Sync skills.list to builtins + S3 ``{user}/skills/`` on the bucket root.

    User-created skills are listed via S3 API. Builtin names come from
    ``application/skills.list``.
    """
    path = get_user_skills_list_path(user_id)
    desired = _seed_skill_names(user_id)
    existing = _load_skills_list_file(path) if os.path.isfile(path) else []
    if existing == desired:
        logger.info(
            "user skills.list up to date (%d skills) -> %s",
            len(existing),
            path,
        )
        return path
    return write_user_skills_list(user_id, desired)


def _account_id_from_config(config: dict) -> str | None:
    for value in config.values():
        if isinstance(value, str) and value.startswith("arn:aws:"):
            parts = value.split(":")
            if len(parts) > 4 and parts[4].isdigit():
                return parts[4]
    account_id = config.get("accountId")
    return account_id if isinstance(account_id, str) and account_id else None

def _fill_missing_config_defaults(config: dict) -> dict:
    if not config.get("projectName"):
        config["projectName"] = "agentcore"

    if not config.get("region"):
        gateway_region = config.get("agentcore_websearch_gateway_region")
        config["region"] = gateway_region if isinstance(gateway_region, str) and gateway_region else "us-west-2"

    if not config.get("accountId"):
        account_id = _account_id_from_config(config)
        if account_id:
            config["accountId"] = account_id
        else:
            try:
                session = boto3.Session()
                if not config.get("region"):
                    config["region"] = session.region_name or config["region"]
                sts = boto3.client("sts", region_name=config["region"])
                config["accountId"] = sts.get_caller_identity()["Account"]
            except Exception as e:
                logger.warning("Could not resolve accountId from AWS: %s", e)
                config.setdefault("accountId", "000000000000")
    return config

def load_config():
    config: dict = {}
    try:
        with open(config_path, "r", encoding="utf-8") as f:
            loaded = json.load(f)
        if not isinstance(loaded, dict):
            raise ValueError("config.json must contain a JSON object")
        config = _fill_missing_config_defaults(loaded)
    except Exception as e:
        logger.error(f"Error loading config: {e}")
        config = _fill_missing_config_defaults({})
    return config


def load_favorite_tools() -> dict[str, list[str]]:
    fallback = {"MCP": [], "SKILL": []}
    try:
        with open(favorite_tools_path, "r", encoding="utf-8") as f:
            data = json.load(f)
    except FileNotFoundError:
        logger.warning("favorite_tools.json not found: %s", favorite_tools_path)
        return fallback
    except Exception as e:
        logger.warning("Failed to load favorite_tools.json: %s", e)
        return fallback

    if not isinstance(data, dict):
        return fallback

    favorites: dict[str, list[str]] = {}
    for key in ("MCP", "SKILL"):
        values = data.get(key, [])
        if isinstance(values, list):
            favorites[key] = [v for v in values if isinstance(v, str) and v.strip()]
        else:
            favorites[key] = []
    return favorites


def get_initial_tool_defaults() -> tuple[list[str], list[str]]:
    favorite_tools = load_favorite_tools()
    default_skills = favorite_tools.get("SKILL") or []
    default_mcp_servers = favorite_tools.get("MCP") or []
    return default_skills, default_mcp_servers


def get_user_tool_defaults(user_id: str | None) -> tuple[list[str], list[str]]:
    """Per-user skill/MCP defaults from settings.json, else favorite_tools.json."""
    fav_skills, fav_mcp = get_initial_tool_defaults()
    settings = load_user_settings(user_id)
    skills = settings.get("skills")
    mcp_servers = settings.get("mcp_servers")
    return (
        list(skills) if isinstance(skills, list) else fav_skills,
        list(mcp_servers) if isinstance(mcp_servers, list) else fav_mcp,
    )


def save_user_tool_defaults(
    user_id: str | None,
    *,
    skills: list[str] | None = None,
    mcp_servers: list[str] | None = None,
) -> dict[str, object]:
    """Persist the user's last skill/MCP selection into settings.json."""
    updates: dict[str, object] = {}
    if skills is not None:
        updates["skills"] = skills
    if mcp_servers is not None:
        updates["mcp_servers"] = mcp_servers
    if not updates:
        return load_user_settings(user_id)
    return save_user_settings(user_id, **updates)


def get_user_task_feature_flags(user_id: str | None) -> dict[str, bool]:
    """Per-user Guardrail / Memory / LLM Gateway defaults (all-tasks scope)."""
    settings = load_user_settings(user_id)
    return {
        "guardrail_enabled": bool(settings.get("guardrail_enabled", False)),
        "memory_enabled": bool(settings.get("memory_enabled", True)),
        "llm_gateway_enabled": bool(settings.get("llm_gateway_enabled", False)),
    }


def get_user_preferred_model(user_id: str | None) -> str | None:
    """Per-user model preference shared across all tasks, if saved."""
    settings = load_user_settings(user_id)
    raw = settings.get("model_name")
    if isinstance(raw, str) and raw.strip():
        return raw.strip()
    return None


def save_user_task_feature_flags(
    user_id: str | None,
    *,
    guardrail_enabled: bool | None = None,
    memory_enabled: bool | None = None,
    llm_gateway_enabled: bool | None = None,
    model_name: str | None = None,
) -> dict[str, object]:
    """Persist shared task settings so new tasks inherit them."""
    updates: dict[str, object] = {}
    if guardrail_enabled is not None:
        updates["guardrail_enabled"] = guardrail_enabled
    if memory_enabled is not None:
        updates["memory_enabled"] = memory_enabled
    if llm_gateway_enabled is not None:
        updates["llm_gateway_enabled"] = llm_gateway_enabled
    if model_name is not None and str(model_name).strip():
        updates["model_name"] = str(model_name).strip()
    if not updates:
        return load_user_settings(user_id)
    return save_user_settings(user_id, **updates)

config = load_config()

bedrock_region = config['region']
projectName = config['projectName']
accountId = config['accountId']
s3_bucket = config.get('s3_bucket')
s3_prefix = "docs"
s3_image_prefix = "images"
sharing_url = config.get('sharing_url', '')
knowledge_base_id = config.get('knowledge_base_id')
data_source_id = config.get('data_source_id')


def persist_config_updates(updates):
    """Merge values into in-memory config and write application/config.json."""
    global config
    if not updates:
        return
    changed = False
    for key, value in updates.items():
        if value is None:
            continue
        s = value.strip() if isinstance(value, str) else str(value)
        if not s:
            continue
        if config.get(key) != s:
            config[key] = s
            changed = True
    if not changed:
        return
    try:
        with open(config_path, "w", encoding="utf-8") as f:
            json.dump(config, f, indent=2, ensure_ascii=False)
            f.write("\n")
        logger.info(
            "Saved config.json updates: %s",
            ", ".join(str(k) for k in updates if updates.get(k)),
        )
    except Exception as e:
        logger.warning("Failed to write config.json: %s", e)


def get_llm_gateway_key() -> str:
    """Resolve LLM Gateway key: ECS-injected env first, then config.json."""
    env_key = (os.environ.get("LLM_GATEWAY_KEY") or "").strip()
    if env_key:
        return env_key
    return (load_config().get("llm_gateway_key") or "").strip()


def sync_llm_gateway_key_secret(key: str) -> None:
    """Best-effort upsert of `{project}/llm-gateway-key` for ECS secret injection."""
    value = (key or "").strip()
    if not value:
        return
    os.environ["LLM_GATEWAY_KEY"] = value
    try:
        from botocore.exceptions import ClientError

        cfg = load_config()
        project = (cfg.get("projectName") or "agentic-work").strip() or "agentic-work"
        region_name = (
            (cfg.get("region") or "").strip()
            or os.environ.get("AWS_REGION")
            or os.environ.get("AWS_DEFAULT_REGION")
            or "us-west-2"
        )
        secret_name = f"{project}/llm-gateway-key"
        client = boto3.client("secretsmanager", region_name=region_name)
        try:
            client.put_secret_value(SecretId=secret_name, SecretString=value)
            logger.info("Updated Secrets Manager secret: %s", secret_name)
        except ClientError as e:
            if e.response.get("Error", {}).get("Code") != "ResourceNotFoundException":
                raise
            client.create_secret(
                Name=secret_name,
                Description=f"LLM Gateway fallback API key for {project}",
                SecretString=value,
            )
            logger.info("Created Secrets Manager secret: %s", secret_name)
    except Exception as e:
        logger.debug("Could not sync LLM gateway key to Secrets Manager: %s", e)


def get_contents_type(file_name: str) -> str:
    lower = file_name.lower()
    if lower.endswith((".jpg", ".jpeg")):
        content_type = "image/jpeg"
    elif lower.endswith(".png"):
        content_type = "image/png"
    elif lower.endswith(".webp"):
        content_type = "image/webp"
    elif lower.endswith(".gif"):
        content_type = "image/gif"
    elif lower.endswith(".pdf"):
        content_type = "application/pdf"
    elif lower.endswith(".txt"):
        content_type = "text/plain"
    elif lower.endswith(".csv"):
        content_type = "text/csv"
    elif lower.endswith((".ppt", ".pptx")):
        content_type = "application/vnd.ms-powerpoint"
    elif lower.endswith((".doc", ".docx")):
        content_type = "application/msword"
    elif lower.endswith(".xls"):
        content_type = "application/vnd.ms-excel"
    elif lower.endswith(".py"):
        content_type = "text/x-python"
    elif lower.endswith(".js"):
        content_type = "application/javascript"
    elif lower.endswith(".md"):
        content_type = "text/markdown"
    elif lower.endswith((".html", ".htm")):
        content_type = "text/html; charset=utf-8"
    else:
        content_type = "no info"
    return content_type


def sanitize_data_source_name(name: str) -> str:
    """Sanitize a name for AWS Bedrock data source: ``([0-9a-zA-Z][_-]?){1,100}``."""
    import re

    sanitized = re.sub(r"[^0-9a-zA-Z_-]", "", name or "")
    sanitized = re.sub(r"[_-]{2,}", "-", sanitized)
    if sanitized and not sanitized[0].isalnum():
        sanitized = "ds" + sanitized
    sanitized = sanitized.rstrip("_-")
    if not sanitized:
        sanitized = "datasource"
    pattern = re.compile(r"^([0-9a-zA-Z][_-]?){1,100}$")
    if not pattern.match(sanitized):
        safe_name = re.sub(r"[^0-9a-zA-Z]", "", (name or "").lower()) or "datasource"
        sanitized = safe_name[:100]
    return sanitized[:100]


def ensure_s3_bucket(bucket_name: str | None = None) -> str:
    """Return configured storage bucket, creating it when missing."""
    from botocore.exceptions import ClientError

    global s3_bucket
    name = (bucket_name or s3_bucket or "").strip()
    if not name:
        name = f"storage-for-agentic-work-{accountId}-{bedrock_region}"
    region_name = bedrock_region or "us-west-2"
    s3_client = boto3.client("s3", region_name=region_name)

    def _create() -> None:
        logger.info("Creating S3 bucket: %s", name)
        if region_name == "us-east-1":
            s3_client.create_bucket(Bucket=name)
        else:
            s3_client.create_bucket(
                Bucket=name,
                CreateBucketConfiguration={"LocationConstraint": region_name},
            )
        s3_client.put_public_access_block(
            Bucket=name,
            PublicAccessBlockConfiguration={
                "BlockPublicAcls": True,
                "IgnorePublicAcls": True,
                "BlockPublicPolicy": True,
                "RestrictPublicBuckets": True,
            },
        )

    try:
        s3_client.head_bucket(Bucket=name)
        logger.debug("Using existing S3 bucket: %s", name)
    except ClientError as exc:
        code = (exc.response.get("Error") or {}).get("Code") or ""
        if code in ("404", "NoSuchBucket", "NotFound"):
            _create()
        elif code in ("403", "AccessDenied"):
            logger.warning("head_bucket denied for %s; assuming it exists", name)
        else:
            raise
    s3_bucket = name
    if config.get("s3_bucket") != name:
        config["s3_bucket"] = name
    return name


def _sanitize_s3_user_segment(user_id: str | None) -> str | None:
    """Return a safe single path segment for per-user S3 folders, or None."""
    return sanitize_user_path_segment(user_id)


def upload_to_s3(
    file_bytes: bytes,
    file_name: str,
    user_id: str | None = None,
) -> dict | None:
    """Upload a file to S3 under docs/ (or images/) and return upload metadata.

    When ``user_id`` is provided, the object key becomes
    ``{prefix}/{user_id}/{file_name}`` so each user has a separate folder.
    """
    if not s3_bucket:
        logger.error("s3_bucket is not configured")
        return None

    file_name = nfc_filename(file_name, default="upload.bin")

    try:
        s3_client = boto3.client(service_name="s3", region_name=bedrock_region)
        content_type = get_contents_type(file_name)
        logger.info("content_type: %s", content_type)

        if content_type.startswith("image/"):
            prefix = s3_image_prefix
        else:
            prefix = s3_prefix

        user_segment = _sanitize_s3_user_segment(user_id)
        if user_segment:
            s3_key = f"{prefix}/{user_segment}/{file_name}"
            relative_url_path = f"{prefix}/{parse.quote(user_segment)}/{parse.quote(file_name)}"
        else:
            s3_key = f"{prefix}/{file_name}"
            relative_url_path = f"{prefix}/{parse.quote(file_name)}"
        user_meta = {"content_type": content_type}

        put_params = {
            "Bucket": s3_bucket,
            "Key": s3_key,
            "Metadata": user_meta,
            "Body": file_bytes,
        }
        if content_type != "no info":
            put_params["ContentType"] = content_type
        if content_type == "application/pdf":
            put_params["ContentDisposition"] = "inline"

        response = s3_client.put_object(**put_params)
        logger.info("upload response: %s", response)

        url = None
        if sharing_url:
            url = f"{sharing_url.rstrip('/')}/{relative_url_path}"

        return {
            "file_name": file_name,
            "s3_key": s3_key,
            "content_type": content_type,
            "url": url,
        }
    except Exception:
        logger.error("Error uploading to S3: %s", traceback.format_exc())
        return None


def rag_docs_s3_key(file_name: str, user_id: str | None = None) -> str:
    """Build ``docs/{user}/{file}`` key used by Knowledge Base ingest."""
    safe_name = nfc_filename(file_name, default="upload.bin")
    user_segment = _sanitize_s3_user_segment(user_id)
    if user_segment:
        return f"{s3_prefix}/{user_segment}/{safe_name}"
    return f"{s3_prefix}/{safe_name}"


def rag_docs_public_url(file_name: str, user_id: str | None = None) -> str | None:
    """CloudFront/sharing URL for a docs/ object, if configured."""
    if not sharing_url:
        return None
    safe_name = nfc_filename(file_name, default="upload.bin")
    user_segment = _sanitize_s3_user_segment(user_id)
    if user_segment:
        relative = f"{s3_prefix}/{parse.quote(user_segment)}/{parse.quote(safe_name)}"
    else:
        relative = f"{s3_prefix}/{parse.quote(safe_name)}"
    return f"{sharing_url.rstrip('/')}/{relative}"


def generate_rag_upload_presigned_put(
    file_name: str,
    user_id: str | None = None,
    *,
    expires_in: int = 900,
) -> dict | None:
    """Return a browser-usable presigned PUT URL for RAG docs uploads.

    Only ``Content-Type`` is signed (same as Load-files / Wiki) so browser PUT
    matches CORS/signature.
    """
    if not s3_bucket:
        logger.error("s3_bucket is not configured")
        return None

    safe_name = nfc_filename(file_name, default="upload.bin")
    s3_key = rag_docs_s3_key(safe_name, user_id=user_id)
    content_type = _session_upload_content_type(safe_name)
    headers = {"Content-Type": content_type}
    params: dict = {
        "Bucket": s3_bucket,
        "Key": s3_key,
        "ContentType": content_type,
    }

    try:
        with _without_env_proxies():
            s3_client = _s3_client_for_presign()
            upload_url = s3_client.generate_presigned_url(
                ClientMethod="put_object",
                Params=params,
                ExpiresIn=max(60, int(expires_in)),
                HttpMethod="PUT",
            )
        logger.info(
            "rag upload presign key=%s host=%s",
            s3_key,
            parse.urlparse(upload_url).netloc,
        )
        return {
            "file_name": safe_name,
            "s3_key": s3_key,
            "content_type": content_type,
            "upload_url": upload_url,
            "headers": headers,
            "expires_in": max(60, int(expires_in)),
            "url": rag_docs_public_url(safe_name, user_id=user_id),
        }
    except Exception:
        logger.error(
            "Error generating rag upload presign: %s", traceback.format_exc()
        )
        return None


def _s3_client_for_presign():
    """S3 client for browser-safe regional, virtual-hosted presigned URLs.

    Global ``*.s3.amazonaws.com`` hosts often 307-redirect to the region
    endpoint; browsers then fail the signed PUT (403/CORS) and our API never
    sees ``/complete``. Prefer virtual-hosted
    ``https://{bucket}.s3.{region}.amazonaws.com/...`` via SigV4 + regional
    endpoint so the browser PUT never follows a TemporaryRedirect.
    """
    from botocore.config import Config

    region = bedrock_region or "us-west-2"
    return boto3.client(
        service_name="s3",
        region_name=region,
        endpoint_url=f"https://s3.{region}.amazonaws.com",
        config=Config(
            signature_version="s3v4",
            s3={"addressing_style": "virtual"},
        ),
    )


def session_upload_s3_key(file_name: str, user_id: str | None = None) -> str:
    """Build ``{user}/upload/{file}`` object key on the bucket root."""
    segment = _sanitize_s3_user_segment(user_id) or "default"
    safe_name = nfc_filename(file_name, default="upload.bin")
    return session_object_key(segment, "upload", safe_name)


def _session_upload_content_type(file_name: str) -> str:
    """Content-Type for session uploads; never returns ``no info``."""
    content_type = get_contents_type(file_name)
    if content_type == "no info":
        return "application/octet-stream"
    return content_type


def upload_to_session_upload(
    file_bytes: bytes,
    file_name: str,
    user_id: str | None = None,
) -> dict | None:
    """Upload a chat Load-files attachment under ``{user}/upload/``.

    AgentCore Runtime mounts the bucket root at ``/mnt/workspace``, so the
    object is visible to the agent as
    ``/mnt/workspace/{user}/upload/{file_name}``.
    """
    if not s3_bucket:
        logger.error("s3_bucket is not configured")
        return None

    safe_name = nfc_filename(file_name, default="upload.bin")
    s3_key = session_upload_s3_key(safe_name, user_id=user_id)
    content_type = _session_upload_content_type(safe_name)

    try:
        with _without_env_proxies():
            s3_client = boto3.client(service_name="s3", region_name=bedrock_region)
            put_params: dict = {
                "Bucket": s3_bucket,
                "Key": s3_key,
                "Body": file_bytes,
                "Metadata": {"content_type": content_type},
                "ContentType": content_type,
            }
            if content_type == "application/pdf":
                put_params["ContentDisposition"] = "inline"
            response = s3_client.put_object(**put_params)
            logger.info(
                "session upload response user=%s key=%s: %s",
                _sanitize_s3_user_segment(user_id) or "default",
                s3_key,
                response,
            )

        return {
            "file_name": safe_name,
            "s3_key": s3_key,
            "content_type": content_type,
        }
    except Exception:
        logger.error("Error uploading to session storage: %s", traceback.format_exc())
        return None


def generate_session_upload_presigned_put(
    file_name: str,
    user_id: str | None = None,
    *,
    expires_in: int = 900,
) -> dict | None:
    """Return a browser-usable presigned PUT URL for Load-files uploads.

    The client must PUT the raw body with the returned ``headers`` (especially
    ``Content-Type``) so the signature matches.

    Only ``Content-Type`` is signed — extra headers (e.g. Content-Disposition)
    often break browser CORS/signature for direct PUT.
    """
    if not s3_bucket:
        logger.error("s3_bucket is not configured")
        return None

    safe_name = nfc_filename(file_name, default="upload.bin")
    s3_key = session_upload_s3_key(safe_name, user_id=user_id)
    content_type = _session_upload_content_type(safe_name)
    headers = {"Content-Type": content_type}
    params: dict = {
        "Bucket": s3_bucket,
        "Key": s3_key,
        "ContentType": content_type,
    }

    try:
        with _without_env_proxies():
            s3_client = _s3_client_for_presign()
            upload_url = s3_client.generate_presigned_url(
                ClientMethod="put_object",
                Params=params,
                ExpiresIn=max(60, int(expires_in)),
                HttpMethod="PUT",
            )
        logger.info(
            "session upload presign key=%s host=%s",
            s3_key,
            parse.urlparse(upload_url).netloc,
        )
        return {
            "file_name": safe_name,
            "s3_key": s3_key,
            "content_type": content_type,
            "upload_url": upload_url,
            "headers": headers,
            "expires_in": max(60, int(expires_in)),
        }
    except Exception:
        logger.error(
            "Error generating session upload presign: %s", traceback.format_exc()
        )
        return None


def wiki_raw_upload_s3_key(file_name: str, user_id: str | None = None) -> str:
    """Build ``{user}/wiki-upload/{file}`` staging key on the bucket root.

    Browser PUTs land here; ``/api/wiki/raw/complete`` copies into local
    ``{user}/wiki/raw/`` for Sync. Separate from the post-sync ``wiki/`` mirror.
    """
    segment = _sanitize_s3_user_segment(user_id) or "default"
    safe_name = nfc_filename(file_name, default="upload.bin")
    return session_object_key(segment, "wiki-upload", safe_name)


def generate_wiki_raw_presigned_put(
    file_name: str,
    user_id: str | None = None,
    *,
    expires_in: int = 900,
) -> dict | None:
    """Return a browser-usable presigned PUT URL for Wiki raw uploads."""
    if not s3_bucket:
        logger.error("s3_bucket is not configured")
        return None

    safe_name = nfc_filename(file_name, default="upload.bin")
    s3_key = wiki_raw_upload_s3_key(safe_name, user_id=user_id)
    content_type = _session_upload_content_type(safe_name)
    headers = {"Content-Type": content_type}
    params: dict = {
        "Bucket": s3_bucket,
        "Key": s3_key,
        "ContentType": content_type,
    }

    try:
        with _without_env_proxies():
            s3_client = _s3_client_for_presign()
            upload_url = s3_client.generate_presigned_url(
                ClientMethod="put_object",
                Params=params,
                ExpiresIn=max(60, int(expires_in)),
                HttpMethod="PUT",
            )
        logger.info(
            "wiki raw upload presign key=%s host=%s",
            s3_key,
            parse.urlparse(upload_url).netloc,
        )
        return {
            "file_name": safe_name,
            "s3_key": s3_key,
            "content_type": content_type,
            "upload_url": upload_url,
            "headers": headers,
            "expires_in": max(60, int(expires_in)),
        }
    except Exception:
        logger.error(
            "Error generating wiki raw upload presign: %s", traceback.format_exc()
        )
        return None


def download_s3_object_to_path(s3_key: str, dest_path: str) -> int:
    """Download an S3 object to ``dest_path`` (streamed to disk). Return size."""
    if not s3_bucket or not s3_key:
        raise ValueError("s3_bucket/s3_key required")
    parent = os.path.dirname(dest_path)
    if parent:
        os.makedirs(parent, exist_ok=True)
    with _without_env_proxies():
        s3_client = boto3.client(service_name="s3", region_name=bedrock_region)
        s3_client.download_file(s3_bucket, s3_key, dest_path)
    size = os.path.getsize(dest_path) if os.path.isfile(dest_path) else 0
    logger.info("downloaded s3://%s/%s → %s (%s bytes)", s3_bucket, s3_key, dest_path, size)
    return size


def head_session_upload_object(s3_key: str) -> dict | None:
    """HEAD an object; return ``{content_length, content_type}`` or None.

    Tries the NFC and NFD spellings so a Mac-placed object is found from an
    NFC key.
    """
    if not s3_bucket or not s3_key:
        return None
    unicode_paths = _load_unicode_paths()
    keys = unicode_paths.path_spellings(s3_key)
    last_error = ""
    for key in keys:
        try:
            with _without_env_proxies():
                s3_client = _s3_client_for_presign()
                response = s3_client.head_object(Bucket=s3_bucket, Key=key)
            return {
                "content_length": int(response.get("ContentLength") or 0),
                "content_type": response.get("ContentType"),
            }
        except Exception:
            last_error = traceback.format_exc()
    logger.error("Error head_object keys=%s: %s", keys, last_error)
    return None


def wait_for_workspace_file(
    workspace_path: str,
    *,
    expected_size: int | None = None,
    timeout_sec: float = 90.0,
    interval_sec: float = 0.5,
) -> bool:
    """Poll until ``workspace_path`` is visible on the S3 Files mount.

    Returns True when the file exists (and optionally matches ``expected_size``).
    If ``/mnt/workspace`` is not mounted in this process, returns False immediately
    after a debug log — the AgentCore Runtime mount will still catch up later.
    """
    import time

    path = (workspace_path or "").strip()
    if not path:
        return False

    if not os.path.isdir("/mnt/workspace"):
        logger.info(
            "skip workspace wait: /mnt/workspace not mounted here (path=%s)",
            path,
        )
        return False

    unicode_paths = _load_unicode_paths()
    candidates = unicode_paths.path_spellings(path) or [path]
    deadline = time.monotonic() + max(0.0, timeout_sec)
    last_size: int | None = None
    while True:
        for cand in candidates:
            try:
                found = unicode_paths.resolve_existing_path(cand)
                if not os.path.isfile(found):
                    continue
                size = os.path.getsize(found)
                last_size = size
                if expected_size is None or size == expected_size:
                    logger.info(
                        "workspace file ready: %s (%s bytes)",
                        found,
                        size,
                    )
                    return True
            except OSError:
                pass

        if time.monotonic() >= deadline:
            logger.warning(
                "workspace file not visible after %.1fs: %s (last_size=%s expected=%s)",
                timeout_sec,
                path,
                last_size,
                expected_size,
            )
            return False
        time.sleep(max(0.05, interval_sec))


ACTIVE_INGESTION_STATUSES = ("STARTING", "IN_PROGRESS")


def _bedrock_agent_client():
    return boto3.client(
        service_name="bedrock-agent",
        region_name=bedrock_region,
    )


def get_active_ingestion_job() -> dict | None:
    """Return an in-flight ingestion job if Knowledge Base sync is already running."""
    if not knowledge_base_id or not data_source_id:
        logger.error("knowledge_base_id or data_source_id is not configured")
        return None

    try:
        bedrock_client = _bedrock_agent_client()
        for status in ACTIVE_INGESTION_STATUSES:
            response = bedrock_client.list_ingestion_jobs(
                knowledgeBaseId=knowledge_base_id,
                dataSourceId=data_source_id,
                filters=[
                    {
                        "attribute": "STATUS",
                        "operator": "EQ",
                        "values": [status],
                    }
                ],
                maxResults=1,
                sortBy={
                    "attribute": "STARTED_AT",
                    "order": "DESCENDING",
                },
            )
            summaries = response.get("ingestionJobSummaries") or []
            if not summaries:
                continue
            job = summaries[0]
            logger.info("Active ingestion job found: %s", job)
            return {
                "ingestion_job_id": job.get("ingestionJobId"),
                "status": job.get("status"),
                "started_at": str(job["startedAt"]) if job.get("startedAt") else None,
            }
        return None
    except Exception:
        logger.error("Error listing ingestion jobs: %s", traceback.format_exc())
        raise


def sync_data_source() -> dict | None:
    """Start a Knowledge Base ingestion job for the configured data source."""
    if not knowledge_base_id or not data_source_id:
        logger.error("knowledge_base_id or data_source_id is not configured")
        return None

    try:
        bedrock_client = _bedrock_agent_client()
        response = bedrock_client.start_ingestion_job(
            knowledgeBaseId=knowledge_base_id,
            dataSourceId=data_source_id,
        )
        logger.info("start_ingestion_job response: %s", response)
        job = response.get("ingestionJob", {})
        return {
            "ingestion_job_id": job.get("ingestionJobId"),
            "status": job.get("status"),
        }
    except Exception:
        logger.error("Error syncing data source: %s", traceback.format_exc())
        return None


# ---------------------------------------------------------------------------
# Documents S3 uploads + UI enrichment (projects / drawings)
# ---------------------------------------------------------------------------

DOCUMENTS_S3_PREFIX = "session-uploads"
MAX_DOCUMENTS_DOC_BYTES = 2 * 1024 * 1024 * 1024  # 2 GiB


def _documents_kind_s3_key(
    kind: str,
    subdir: str,
    file_name: str,
    user_id: str | None = None,
) -> str:
    """Build ``session-uploads/{user}/documents/{projects|drawings}/{subdir}/{file}``."""
    segment = sanitize_user_path_segment(user_id) or "default"
    safe_name = nfc_filename(file_name, default="upload.bin")
    kind_norm = "drawings" if kind == "drawing" else "projects"
    sub = (subdir or "docs").strip("/") or "docs"
    return f"{DOCUMENTS_S3_PREFIX}/{segment}/documents/{kind_norm}/{sub}/{safe_name}"


def documents_projects_s3_key(file_name: str, user_id: str | None = None) -> str:
    """Build ``session-uploads/{user}/documents/projects/docs/{file}`` staging key."""
    return _documents_kind_s3_key("project", "docs", file_name, user_id=user_id)


def documents_projects_markdown_s3_key(
    file_name: str, user_id: str | None = None
) -> str:
    safe_name = nfc_filename(file_name, default="document.md")
    if not safe_name.lower().endswith(".md"):
        safe_name = f"{os.path.splitext(safe_name)[0]}.md"
    return _documents_kind_s3_key("project", "markdown", safe_name, user_id=user_id)


def documents_projects_json_s3_key(file_name: str, user_id: str | None = None) -> str:
    safe_name = nfc_filename(file_name, default="document.json")
    if not safe_name.lower().endswith(".json"):
        safe_name = f"{os.path.splitext(safe_name)[0]}.json"
    return _documents_kind_s3_key("project", "json", safe_name, user_id=user_id)


def generate_documents_projects_presigned_put(
    file_name: str,
    user_id: str | None = None,
    *,
    expires_in: int = 900,
) -> dict | None:
    if not s3_bucket:
        logger.error("s3_bucket is not configured")
        return None

    original = nfc_filename(file_name, default="upload.bin")
    try:
        _ensure_documents_on_path()
        from doc_list import sanitize_documents_filename

        safe_name = sanitize_documents_filename(original)
    except Exception:
        safe_name = original.replace(" ", "_")

    s3_key = documents_projects_s3_key(safe_name, user_id=user_id)
    content_type = _session_upload_content_type(safe_name)
    headers = {"Content-Type": content_type}
    params: dict = {
        "Bucket": s3_bucket,
        "Key": s3_key,
        "ContentType": content_type,
    }
    if content_type == "application/pdf":
        params["ContentDisposition"] = "inline"
        headers["Content-Disposition"] = "inline"

    try:
        with _without_env_proxies():
            s3_client = _s3_client_for_presign()
            upload_url = s3_client.generate_presigned_url(
                ClientMethod="put_object",
                Params=params,
                ExpiresIn=max(60, int(expires_in)),
                HttpMethod="PUT",
            )
        return {
            "file_name": safe_name,
            "original_filename": original,
            "sanitized": original != safe_name,
            "s3_key": s3_key,
            "content_type": content_type,
            "upload_url": upload_url,
            "headers": headers,
            "expires_in": max(60, int(expires_in)),
        }
    except Exception:
        logger.error(
            "Error generating documents projects presign: %s", traceback.format_exc()
        )
        return None


def materialize_documents_projects_from_s3(
    s3_key: str,
    file_name: str,
    user_id: str | None = None,
    *,
    original_filename: str | None = None,
) -> dict | None:
    if not s3_bucket or not s3_key:
        return None

    original = nfc_filename(original_filename or file_name, default="upload.bin")
    try:
        _ensure_documents_on_path()
        from doc_list import PROJECTS, sanitize_documents_filename, upsert_document

        safe_name = sanitize_documents_filename(file_name or original)
    except Exception:
        safe_name = nfc_filename(file_name or original, default="upload.bin")
        upsert_document = None  # type: ignore[assignment]
        PROJECTS = None  # type: ignore[assignment]

    root = ensure_user_documents_dir(user_id)
    try:
        from doc_list import ensure_registry_layout, migrate_flat_registry_layout

        if PROJECTS is not None:
            migrate_flat_registry_layout(root, PROJECTS)
            ensure_registry_layout(root, PROJECTS)
    except Exception:
        pass
    projects = documents_projects_dir(user_id)
    sources = documents_projects_docs_dir(user_id)
    dest_path = os.path.join(sources, safe_name)
    overwritten = os.path.isfile(dest_path)

    try:
        s3_client = boto3.client(service_name="s3", region_name=bedrock_region)
        s3_client.download_file(s3_bucket, s3_key, dest_path)
        size = os.path.getsize(dest_path) if os.path.isfile(dest_path) else 0
        if size <= 0:
            logger.error("Documents project materialize empty: %s", dest_path)
            return None

        segment = sanitize_user_path_segment(user_id) or "default"
        if upsert_document is not None and PROJECTS is not None:
            try:
                upsert_document(
                    root,
                    filename=safe_name,
                    source_path=os.path.abspath(dest_path),
                    bytes_size=size,
                    status="uploaded",
                    user_id=segment,
                    extra={
                        "original_filename": original,
                        "sanitized": original != safe_name,
                        "s3_key": s3_key,
                    },
                    registry=PROJECTS,
                )
            except Exception:
                logger.exception("Failed to update documents project_list after materialize")

        return {
            "documents_dir": root,
            "projects_dir": projects,
            "docs_dir": sources,
            "raw_dir": sources,
            "saved": {
                "name": safe_name,
                "original_filename": original,
                "sanitized": original != safe_name,
                "path": dest_path,
                "bytes": size,
                "overwritten": overwritten,
            },
            "count": 1,
            "s3_key": s3_key,
            "project_list": documents_project_list_path(user_id),
            "content_type": _session_upload_content_type(safe_name),
            "content_length": size,
        }
    except Exception:
        logger.error(
            "Error materializing documents projects key=%s: %s",
            s3_key,
            traceback.format_exc(),
        )
        return None


def documents_drawings_s3_key(file_name: str, user_id: str | None = None) -> str:
    """Build ``session-uploads/{user}/documents/drawings/docs/{file}`` staging key."""
    return _documents_kind_s3_key("drawing", "docs", file_name, user_id=user_id)


def documents_drawings_markdown_s3_key(
    file_name: str, user_id: str | None = None
) -> str:
    safe_name = nfc_filename(file_name, default="document.md")
    if not safe_name.lower().endswith(".md"):
        safe_name = f"{os.path.splitext(safe_name)[0]}.md"
    return _documents_kind_s3_key("drawing", "markdown", safe_name, user_id=user_id)


def documents_drawings_json_s3_key(file_name: str, user_id: str | None = None) -> str:
    safe_name = nfc_filename(file_name, default="document.json")
    if not safe_name.lower().endswith(".json"):
        safe_name = f"{os.path.splitext(safe_name)[0]}.json"
    return _documents_kind_s3_key("drawing", "json", safe_name, user_id=user_id)


def generate_documents_drawings_presigned_put(
    file_name: str,
    user_id: str | None = None,
    *,
    expires_in: int = 900,
) -> dict | None:
    if not s3_bucket:
        logger.error("s3_bucket is not configured")
        return None

    original = nfc_filename(file_name, default="upload.bin")
    try:
        _ensure_documents_on_path()
        from doc_list import sanitize_documents_filename

        safe_name = sanitize_documents_filename(original)
    except Exception:
        safe_name = original.replace(" ", "_")

    s3_key = documents_drawings_s3_key(safe_name, user_id=user_id)
    content_type = _session_upload_content_type(safe_name)
    headers = {"Content-Type": content_type}
    params: dict = {
        "Bucket": s3_bucket,
        "Key": s3_key,
        "ContentType": content_type,
    }
    if content_type == "application/pdf":
        params["ContentDisposition"] = "inline"
        headers["Content-Disposition"] = "inline"

    try:
        with _without_env_proxies():
            s3_client = _s3_client_for_presign()
            upload_url = s3_client.generate_presigned_url(
                ClientMethod="put_object",
                Params=params,
                ExpiresIn=max(60, int(expires_in)),
                HttpMethod="PUT",
            )
        return {
            "file_name": safe_name,
            "original_filename": original,
            "sanitized": original != safe_name,
            "s3_key": s3_key,
            "content_type": content_type,
            "upload_url": upload_url,
            "headers": headers,
            "expires_in": max(60, int(expires_in)),
        }
    except Exception:
        logger.error(
            "Error generating documents drawings presign: %s", traceback.format_exc()
        )
        return None


def materialize_documents_drawings_from_s3(
    s3_key: str,
    file_name: str,
    user_id: str | None = None,
    *,
    original_filename: str | None = None,
) -> dict | None:
    if not s3_bucket or not s3_key:
        return None

    original = nfc_filename(original_filename or file_name, default="upload.bin")
    try:
        _ensure_documents_on_path()
        from doc_list import DRAWINGS, sanitize_documents_filename, upsert_document

        safe_name = sanitize_documents_filename(file_name or original)
    except Exception:
        safe_name = nfc_filename(file_name or original, default="upload.bin")
        upsert_document = None  # type: ignore[assignment]
        DRAWINGS = None  # type: ignore[assignment]

    root = ensure_user_documents_dir(user_id)
    try:
        from doc_list import ensure_registry_layout, migrate_flat_registry_layout

        if DRAWINGS is not None:
            migrate_flat_registry_layout(root, DRAWINGS)
            ensure_registry_layout(root, DRAWINGS)
    except Exception:
        pass
    drawings = documents_drawings_dir(user_id)
    sources = documents_drawings_docs_dir(user_id)
    dest_path = os.path.join(sources, safe_name)
    overwritten = os.path.isfile(dest_path)

    try:
        s3_client = boto3.client(service_name="s3", region_name=bedrock_region)
        s3_client.download_file(s3_bucket, s3_key, dest_path)
        size = os.path.getsize(dest_path) if os.path.isfile(dest_path) else 0
        if size <= 0:
            logger.error("Documents drawing materialize empty: %s", dest_path)
            return None

        segment = sanitize_user_path_segment(user_id) or "default"
        if upsert_document is not None and DRAWINGS is not None:
            try:
                upsert_document(
                    root,
                    filename=safe_name,
                    source_path=os.path.abspath(dest_path),
                    bytes_size=size,
                    status="uploaded",
                    user_id=segment,
                    extra={
                        "original_filename": original,
                        "sanitized": original != safe_name,
                        "s3_key": s3_key,
                    },
                    registry=DRAWINGS,
                )
            except Exception:
                logger.exception("Failed to update documents drawings_list after materialize")

        return {
            "documents_dir": root,
            "drawings_dir": drawings,
            "docs_dir": sources,
            "raw_dir": sources,
            "saved": {
                "name": safe_name,
                "original_filename": original,
                "sanitized": original != safe_name,
                "path": dest_path,
                "bytes": size,
                "overwritten": overwritten,
            },
            "count": 1,
            "s3_key": s3_key,
            "drawings_list": documents_drawings_list_path(user_id),
            "content_type": _session_upload_content_type(safe_name),
            "content_length": size,
        }
    except Exception:
        logger.error(
            "Error materializing documents drawings key=%s: %s",
            s3_key,
            traceback.format_exc(),
        )
        return None


def documents_docs_public_url(
    file_name: str,
    user_id: str | None = None,
    *,
    kind: str = "project",
) -> str | None:
    """CloudFront URL for an original under ``…/documents/{projects|drawings}/docs/``."""
    if not sharing_url:
        return None
    safe_name = nfc_filename(file_name)
    if not safe_name:
        return None
    segment = sanitize_user_path_segment(user_id) or "default"
    kind_norm = "drawings" if kind == "drawing" else "projects"
    relative = (
        f"{DOCUMENTS_S3_PREFIX}/{parse.quote(segment)}/documents/{kind_norm}/docs/"
        f"{parse.quote(safe_name)}"
    )
    return f"{sharing_url.rstrip('/')}/{relative}"


def documents_project_pdf_public_url(
    file_name: str, user_id: str | None = None
) -> str | None:
    return documents_docs_public_url(file_name, user_id=user_id, kind="project")


def documents_drawing_pdf_public_url(
    file_name: str, user_id: str | None = None
) -> str | None:
    return documents_docs_public_url(file_name, user_id=user_id, kind="drawing")


def documents_markdown_metadata_s3_key(
    md_file_name: str,
    user_id: str | None = None,
    *,
    kind: str = "project",
) -> str:
    """``…/markdown/{stem}.md.metadata.json`` next to the markdown object."""
    safe_name = nfc_filename(md_file_name, default="document.md")
    if not safe_name.lower().endswith(".md"):
        safe_name = f"{os.path.splitext(safe_name)[0]}.md"
    meta_name = f"{safe_name}.metadata.json"
    return _documents_kind_s3_key(
        "drawing" if kind == "drawing" else "project",
        "markdown",
        meta_name,
        user_id=user_id,
    )


def documents_md_artifacts_s3_key(
    file_name: str,
    user_id: str | None = None,
    *,
    kind: str = "project",
) -> str:
    """Primary markdown key: ``…/documents/{projects|drawings}/markdown/{file}``."""
    if kind == "drawing":
        return documents_drawings_markdown_s3_key(file_name, user_id=user_id)
    return documents_projects_markdown_s3_key(file_name, user_id=user_id)


def documents_json_s3_key(
    file_name: str,
    user_id: str | None = None,
    *,
    kind: str = "project",
) -> str:
    if kind == "drawing":
        return documents_drawings_json_s3_key(file_name, user_id=user_id)
    return documents_projects_json_s3_key(file_name, user_id=user_id)


def documents_md_runtime_workspace_s3_key(
    file_name: str,
    user_id: str | None = None,
    *,
    kind: str = "project",
) -> str:
    """Runtime mirror under ``{user}/documents/{projects|drawings}/markdown/``."""
    segment = sanitize_user_path_segment(user_id) or "default"
    safe_name = nfc_filename(file_name, default="document.md")
    if not safe_name.lower().endswith(".md"):
        safe_name = f"{os.path.splitext(safe_name)[0]}.md"
    kind_norm = "drawings" if kind == "drawing" else "projects"
    return session_object_key(segment, "documents", kind_norm, "markdown", safe_name)


def documents_json_runtime_workspace_s3_key(
    file_name: str,
    user_id: str | None = None,
    *,
    kind: str = "project",
) -> str:
    segment = sanitize_user_path_segment(user_id) or "default"
    safe_name = nfc_filename(file_name, default="document.json")
    if not safe_name.lower().endswith(".json"):
        safe_name = f"{os.path.splitext(safe_name)[0]}.json"
    kind_norm = "drawings" if kind == "drawing" else "projects"
    return session_object_key(segment, "documents", kind_norm, "json", safe_name)


def documents_md_artifacts_public_url(
    file_name: str,
    user_id: str | None = None,
    *,
    kind: str = "project",
) -> str | None:
    if not sharing_url:
        return None
    key = documents_md_artifacts_s3_key(file_name, user_id=user_id, kind=kind)
    parts = [parse.quote(p) for p in key.split("/")]
    return f"{sharing_url.rstrip('/')}/{'/'.join(parts)}"


def documents_md_local_artifacts_path(
    file_name: str,
    user_id: str | None = None,
    *,
    kind: str = "project",
) -> str:
    """Local markdown under ``documents/{projects|drawings}/markdown/``."""
    if kind == "drawing":
        md_dir = documents_drawings_markdown_dir(user_id)
    else:
        md_dir = documents_projects_markdown_dir(user_id)
    safe_name = nfc_filename(file_name, default="document.md")
    if not safe_name.lower().endswith(".md"):
        safe_name = f"{os.path.splitext(safe_name)[0]}.md"
    return os.path.join(md_dir, safe_name)


def documents_json_local_path(
    file_name: str,
    user_id: str | None = None,
    *,
    kind: str = "project",
) -> str:
    if kind == "drawing":
        folder = documents_drawings_json_dir(user_id)
    else:
        folder = documents_projects_json_dir(user_id)
    safe_name = nfc_filename(file_name, default="document.json")
    if not safe_name.lower().endswith(".json"):
        safe_name = f"{os.path.splitext(safe_name)[0]}.json"
    return os.path.join(folder, safe_name)


def _documents_head_s3_object_quiet(s3_key: str) -> dict | None:
    if not s3_bucket or not s3_key:
        return None
    try:
        s3_client = boto3.client(service_name="s3", region_name=bedrock_region)
        response = s3_client.head_object(Bucket=s3_bucket, Key=s3_key)
        return {
            "content_length": int(response.get("ContentLength") or 0),
            "content_type": response.get("ContentType"),
        }
    except Exception:
        return None


def _publish_documents_file_to_s3(
    local_path: str,
    *,
    s3_key: str,
    runtime_key: str | None,
    public_url: str | None,
    file_name: str,
    default_content_type: str,
) -> dict:
    from pathlib import Path

    src = Path(local_path)
    result = {
        "file_name": file_name,
        "local_path": str(src.resolve()) if src.is_file() else local_path,
        "s3_key": s3_key,
        "runtime_s3_key": runtime_key,
        "url": public_url,
        "uploaded": False,
        "runtime_mirrored": False,
    }
    if not src.is_file():
        return result
    if not s3_bucket:
        logger.warning("s3_bucket not configured; documents file kept local only: %s", src)
        return result

    try:
        src_stat = src.stat()
        head = _documents_head_s3_object_quiet(s3_key)
        runtime_head = (
            _documents_head_s3_object_quiet(runtime_key) if runtime_key else None
        )
        size_ok = head and int(head.get("content_length") or 0) == src_stat.st_size
        runtime_ok = (
            True
            if not runtime_key
            else (
                runtime_head
                and int(runtime_head.get("content_length") or 0) == src_stat.st_size
            )
        )
        if size_ok and runtime_ok:
            result["uploaded"] = True
            result["runtime_mirrored"] = bool(runtime_key)
            result["skipped"] = True
            result["bytes"] = src_stat.st_size
            return result

        with _without_env_proxies():
            s3_client = boto3.client(service_name="s3", region_name=bedrock_region)
            content_type = get_contents_type(file_name)
            if content_type == "no info":
                content_type = default_content_type
            with open(src, "rb") as f:
                body = f.read()
            put_kwargs = {
                "Bucket": s3_bucket,
                "Body": body,
                "ContentType": content_type,
                "CacheControl": "no-cache, max-age=0, must-revalidate",
            }
            s3_client.put_object(Key=s3_key, **put_kwargs)
            result["uploaded"] = True
            result["bytes"] = len(body)
            if runtime_key:
                try:
                    s3_client.put_object(Key=runtime_key, **put_kwargs)
                    result["runtime_mirrored"] = True
                except Exception:
                    logger.exception(
                        "Documents Runtime workspace mirror failed key=%s", runtime_key
                    )
        return result
    except Exception:
        logger.error(
            "Error publishing documents file key=%s: %s",
            s3_key,
            traceback.format_exc(),
        )
        return result


def build_documents_md_metadata_document(
    *,
    owners: list[str] | tuple[str, ...] | None,
    original_url: str,
    team: str = "mycompany",
    is_confidential: bool = False,
    created_time: int | float | None = None,
    acl_names: list[str] | tuple[str, ...] | None = None,
) -> dict:
    """Bedrock KB ``.metadata.json`` body (rag-managed-kb format + ``original_url``).

    Managed KB accepts STRING / NUMBER / STRING_LIST only (BOOLEAN rejected).
    ``original_url`` is the CloudFront URL for the source file under ``docs/``.

    ``owners`` feed metadataAttributes (usually storage local-part).
    ``acl_names`` feed accessControlList.Name and should be login emails for TIP.
    When ``acl_names`` is omitted, ``owners`` are reused (legacy).
    """
    from datetime import datetime, timezone

    owner_list = [o.strip() for o in (owners or []) if o and str(o).strip()]
    if not owner_list:
        owner_list = ["default"]

    acl_list = [
        n.strip()
        for n in (acl_names if acl_names is not None else owner_list)
        if n and str(n).strip()
    ]

    if created_time is None:
        created_time = int(datetime.now(timezone.utc).timestamp())
    else:
        created_time = int(created_time)

    def _attr(
        attr_type: str,
        *,
        string_value: str | None = None,
        number_value: float | int | None = None,
        string_list_value: list[str] | None = None,
    ) -> dict:
        value: dict = {"type": attr_type}
        if attr_type == "STRING":
            value["stringValue"] = string_value or ""
        elif attr_type == "NUMBER":
            value["numberValue"] = number_value if number_value is not None else 0
        elif attr_type == "STRING_LIST":
            value["stringListValue"] = list(string_list_value or [])
        else:
            raise ValueError(f"Unsupported metadata type: {attr_type}")
        return {"value": value, "includeForEmbedding": False}

    # Per-document ACL for Managed KB (S3 ACL-aware data sources).
    # Name must match the email used in global ACL / TIP identity.
    access_control_list = [
        {"Name": name, "Type": "USER", "Access": "ALLOW"}
        for name in acl_list
        if name and name != "default"
    ]

    doc: dict = {
        "metadataAttributes": {
            "owner": _attr("STRING_LIST", string_list_value=owner_list),
            "team": _attr("STRING", string_value=team),
            "created_time": _attr("NUMBER", number_value=created_time),
            "is_confidential": _attr(
                "STRING",
                string_value="true" if is_confidential else "false",
            ),
            "original_url": _attr("STRING", string_value=original_url or ""),
        }
    }
    if access_control_list:
        doc["accessControlList"] = access_control_list
    return doc


def write_documents_md_metadata_sidecar(
    md_path: str,
    *,
    user_id: str | None,
    source_file_name: str,
    kind: str = "project",
    team: str = "mycompany",
    is_confidential: bool = False,
) -> str | None:
    """Write ``{md_name}.metadata.json`` next to *md_path*; return sidecar path."""
    from pathlib import Path

    md = Path(md_path)
    if not md.name.lower().endswith(".md"):
        return None
    kind_norm = "drawing" if kind == "drawing" else "project"
    original_url = (
        documents_docs_public_url(source_file_name, user_id=user_id, kind=kind_norm)
        or ""
    )
    segment = sanitize_user_path_segment(user_id) or "default"
    acl_name = identity_email(user_id) or segment
    doc = build_documents_md_metadata_document(
        owners=[segment],
        acl_names=[acl_name],
        original_url=original_url,
        team=team,
        is_confidential=is_confidential,
    )
    sidecar = md.with_name(f"{md.name}.metadata.json")
    try:
        sidecar.write_text(
            json.dumps(doc, ensure_ascii=False, indent=2) + "\n",
            encoding="utf-8",
        )
    except OSError:
        logger.exception("Failed to write documents md metadata: %s", sidecar)
        return None
    return str(sidecar.resolve())


def publish_documents_markdown_metadata_to_s3(
    metadata_path: str,
    user_id: str | None = None,
    *,
    md_file_name: str | None = None,
    kind: str = "project",
) -> dict | None:
    """Upload ``{md}.metadata.json`` to the markdown S3 prefix."""
    from pathlib import Path

    src = Path(metadata_path)
    if not src.is_file():
        return None
    kind_norm = "drawing" if kind == "drawing" else "project"
    md_name = nfc_filename(md_file_name or "", default="")
    if not md_name:
        # ``report.md.metadata.json`` → ``report.md``
        name = src.name
        if name.endswith(".metadata.json"):
            md_name = name[: -len(".metadata.json")]
        else:
            md_name = name
    if not md_name.lower().endswith(".md"):
        md_name = f"{os.path.splitext(md_name)[0]}.md"

    meta_name = f"{md_name}.metadata.json"
    # Keep sidecar next to local markdown.
    local_md = documents_md_local_artifacts_path(md_name, user_id=user_id, kind=kind_norm)
    local_dest = os.path.join(os.path.dirname(local_md), meta_name)
    try:
        if os.path.abspath(str(src)) != os.path.abspath(local_dest):
            import shutil

            os.makedirs(os.path.dirname(local_dest), exist_ok=True)
            shutil.copy2(src, local_dest)
    except Exception:
        logger.exception("Failed to copy documents md metadata: %s", src)
        local_dest = str(src.resolve())

    return _publish_documents_file_to_s3(
        local_dest,
        s3_key=documents_markdown_metadata_s3_key(
            md_name, user_id=user_id, kind=kind_norm
        ),
        runtime_key=None,
        public_url=None,
        file_name=meta_name,
        default_content_type="application/json; charset=utf-8",
    )


def publish_documents_markdown_to_artifacts(
    md_path: str,
    user_id: str | None = None,
    *,
    file_name: str | None = None,
    kind: str = "project",
    source_file_name: str | None = None,
) -> dict | None:
    """Upload markdown + ``.metadata.json`` to ``…/markdown/`` in one shot.

    Metadata is written (if missing) and uploaded **before** the markdown object
    so both appear on S3 together — not deferred to a later enrich/list pass.
    """
    from pathlib import Path

    src = Path(md_path)
    if not src.is_file():
        logger.warning("Documents md publish skipped; missing file: %s", src)
        return None

    name = nfc_filename(file_name or src.name, default="document.md")
    if not name.lower().endswith(".md"):
        name = f"{os.path.splitext(name)[0]}.md"

    kind_norm = "drawing" if kind == "drawing" else "project"
    local_dest = documents_md_local_artifacts_path(name, user_id=user_id, kind=kind_norm)
    try:
        if os.path.abspath(str(src)) != os.path.abspath(local_dest):
            import shutil

            os.makedirs(os.path.dirname(local_dest), exist_ok=True)
            shutil.copy2(src, local_dest)
    except Exception:
        logger.exception("Failed to copy documents md to markdown dir: %s", src)
        local_dest = str(src.resolve())

    # Always refresh/ensure KB metadata sidecar next to markdown first.
    sibling = src.with_name(f"{src.name}.metadata.json")
    if sibling.is_file() and os.path.abspath(str(sibling)) != os.path.abspath(
        os.path.join(os.path.dirname(local_dest), f"{name}.metadata.json")
    ):
        try:
            import shutil

            dest_meta = os.path.join(os.path.dirname(local_dest), f"{name}.metadata.json")
            shutil.copy2(sibling, dest_meta)
        except Exception:
            logger.exception("Failed to copy documents md metadata sibling: %s", sibling)

    written = write_documents_md_metadata_sidecar(
        local_dest,
        user_id=user_id,
        source_file_name=source_file_name or name,
        kind=kind_norm,
    )
    meta_src = Path(written) if written else Path(local_dest).with_name(
        f"{name}.metadata.json"
    )

    # Upload metadata first, then markdown (+ runtime mirror) — same call site.
    meta_pub = None
    if meta_src.is_file():
        meta_pub = publish_documents_markdown_metadata_to_s3(
            str(meta_src),
            user_id=user_id,
            md_file_name=name,
            kind=kind_norm,
        )

    result = _publish_documents_file_to_s3(
        local_dest,
        s3_key=documents_md_artifacts_s3_key(name, user_id=user_id, kind=kind_norm),
        runtime_key=documents_md_runtime_workspace_s3_key(
            name, user_id=user_id, kind=kind_norm
        ),
        public_url=documents_md_artifacts_public_url(
            name, user_id=user_id, kind=kind_norm
        ),
        file_name=name,
        default_content_type="text/markdown; charset=utf-8",
    )
    if result is not None and meta_pub:
        result["metadata_s3_key"] = meta_pub.get("s3_key")
        result["metadata_uploaded"] = bool(meta_pub.get("uploaded"))
    return result


def publish_documents_json_to_s3(
    json_path: str,
    user_id: str | None = None,
    *,
    file_name: str | None = None,
    kind: str = "project",
) -> dict | None:
    """Upload extraction json to ``…/documents/{projects|drawings}/json/`` (+ runtime)."""
    from pathlib import Path

    src = Path(json_path)
    if not src.is_file():
        return None

    name = nfc_filename(file_name or src.name, default="document.json")
    if not name.lower().endswith(".json"):
        name = f"{os.path.splitext(name)[0]}.json"

    kind_norm = "drawing" if kind == "drawing" else "project"
    local_dest = documents_json_local_path(name, user_id=user_id, kind=kind_norm)
    try:
        if os.path.abspath(str(src)) != os.path.abspath(local_dest):
            import shutil

            os.makedirs(os.path.dirname(local_dest), exist_ok=True)
            shutil.copy2(src, local_dest)
    except Exception:
        logger.exception("Failed to copy documents json: %s", src)
        local_dest = str(src.resolve())

    return _publish_documents_file_to_s3(
        local_dest,
        s3_key=documents_json_s3_key(name, user_id=user_id, kind=kind_norm),
        runtime_key=documents_json_runtime_workspace_s3_key(
            name, user_id=user_id, kind=kind_norm
        ),
        public_url=None,
        file_name=name,
        default_content_type="application/json; charset=utf-8",
    )


def _documents_legacy_flat_s3_key(
    file_name: str,
    user_id: str | None = None,
    *,
    kind: str = "project",
) -> str:
    """Pre-split layout: ``…/documents/{projects|drawings}/{file}``."""
    segment = sanitize_user_path_segment(user_id) or "default"
    safe_name = nfc_filename(file_name, default="upload.bin")
    kind_norm = "drawings" if kind == "drawing" else "projects"
    return f"{DOCUMENTS_S3_PREFIX}/{segment}/documents/{kind_norm}/{safe_name}"


def head_documents_pdf_on_s3(
    file_name: str,
    user_id: str | None = None,
    *,
    kind: str = "project",
) -> bool:
    keys = [
        documents_pdf_s3_key_for_kind(file_name, user_id=user_id, kind=kind),
        _documents_legacy_flat_s3_key(file_name, user_id=user_id, kind=kind),
    ]
    if not s3_bucket:
        return False
    try:
        s3_client = boto3.client(service_name="s3", region_name=bedrock_region)
        for key in keys:
            if not key:
                continue
            try:
                s3_client.head_object(Bucket=s3_bucket, Key=key)
                return True
            except Exception:
                continue
    except Exception:
        return False
    return False


def documents_pdf_s3_key_for_kind(
    file_name: str,
    user_id: str | None = None,
    *,
    kind: str = "project",
) -> str | None:
    safe_name = nfc_filename(file_name)
    if not safe_name:
        return None
    if kind == "drawing":
        return documents_drawings_s3_key(safe_name, user_id=user_id)
    return documents_projects_s3_key(safe_name, user_id=user_id)


def _documents_content_disposition(file_name: str, *, disposition: str = "attachment") -> str:
    raw = (file_name or "download").replace('"', "").replace("\r", "").replace("\n", "")
    ascii_name = raw.encode("ascii", "ignore").decode("ascii").strip(" .") or "download"
    ascii_name = re.sub(r"_+", "_", ascii_name).strip("._") or "download"
    _, ext = os.path.splitext(raw)
    if ext and not ascii_name.lower().endswith(ext.lower()):
        base = ascii_name if ascii_name != "download" else "download"
        ascii_name = f"{base}{ext}"
    return (
        f'{disposition}; filename="{ascii_name}"; '
        f"filename*=UTF-8''{quote(raw)}"
    )


def stream_documents_pdf_from_s3(
    file_name: str,
    user_id: str | None = None,
    *,
    kind: str = "project",
):
    from fastapi.responses import StreamingResponse

    keys = [
        documents_pdf_s3_key_for_kind(file_name, user_id=user_id, kind=kind),
        _documents_legacy_flat_s3_key(file_name, user_id=user_id, kind=kind),
    ]
    if not s3_bucket:
        return None
    safe_name = nfc_filename(file_name, default="document.pdf")
    last_key = None
    try:
        s3_client = boto3.client(service_name="s3", region_name=bedrock_region)
        obj = None
        for key in keys:
            if not key:
                continue
            last_key = key
            try:
                obj = s3_client.get_object(Bucket=s3_bucket, Key=key)
                break
            except Exception:
                continue
        if obj is None:
            return None
        body = obj["Body"]
        content_type = obj.get("ContentType") or "application/pdf"
        if content_type in ("binary/octet-stream", "no info", "application/octet-stream"):
            content_type = "application/pdf"
        return StreamingResponse(
            body.iter_chunks(chunk_size=1024 * 256),
            media_type=content_type,
            headers={
                "Content-Disposition": _documents_content_disposition(
                    safe_name, disposition="inline"
                ),
                "Cache-Control": "private, max-age=3600",
            },
        )
    except Exception:
        logger.error(
            "Error streaming documents pdf from S3 key=%s: %s",
            last_key,
            traceback.format_exc(),
        )
        return None


def enrich_documents_for_ui(
    documents: list[dict],
    user_id: str | None = None,
    *,
    publish_md: bool = True,
    kind: str = "project",
) -> list[dict]:
    """Attach pdf/md view URLs for Projects / Drawings UI."""
    if kind == "drawing":
        registry_root = documents_drawings_dir(user_id)
        sources_root = documents_drawings_docs_dir(user_id)
        md_root = documents_drawings_markdown_dir(user_id)
    else:
        registry_root = documents_projects_dir(user_id)
        sources_root = documents_projects_docs_dir(user_id)
        md_root = documents_projects_markdown_dir(user_id)
        kind = "project"
    kind_qs = f"?kind={kind}"

    enriched: list[dict] = []
    for doc in documents:
        if not isinstance(doc, dict):
            continue
        item = dict(doc)
        filename = str(item.get("filename") or "").strip()
        md_file = str(item.get("md_file") or item.get("md_path") or "").strip()
        md_name = os.path.basename(md_file) if md_file else ""
        if not md_name and filename:
            stem = os.path.splitext(filename)[0]
            md_name = f"{stem}.md"

        pdf_name = filename if filename.lower().endswith(".pdf") else ""
        if not pdf_name and filename:
            src = str(item.get("source_path") or "")
            if src.lower().endswith(".pdf"):
                pdf_name = os.path.basename(src)

        local_md = str(item.get("md_path") or "").strip()
        if local_md and not os.path.isfile(local_md) and md_name:
            for base in (md_root, sources_root, registry_root):
                candidate = os.path.join(base, md_name)
                if os.path.isfile(candidate):
                    local_md = candidate
                    break
        elif not local_md and md_name:
            for base in (md_root, sources_root, registry_root):
                candidate = os.path.join(base, md_name)
                if os.path.isfile(candidate):
                    local_md = candidate
                    break

        local_pdf = ""
        if pdf_name:
            for base in (sources_root, registry_root):
                candidate = os.path.join(base, pdf_name)
                if os.path.isfile(candidate):
                    local_pdf = candidate
                    break
            if not local_pdf:
                src = str(item.get("source_path") or "")
                if src and os.path.isfile(src) and src.lower().endswith(".pdf"):
                    local_pdf = src

        if kind == "drawing":
            pdf_cf = (
                documents_drawing_pdf_public_url(pdf_name, user_id=user_id)
                if pdf_name
                else None
            )
        else:
            pdf_cf = (
                documents_project_pdf_public_url(pdf_name, user_id=user_id)
                if pdf_name
                else None
            )
        pdf_on_s3 = bool(
            pdf_name
            and head_documents_pdf_on_s3(pdf_name, user_id=user_id, kind=kind)
        )
        item["pdf_available"] = bool(local_pdf) or pdf_on_s3
        item["pdf_url"] = pdf_cf if pdf_on_s3 else None
        item["pdf_api_url"] = (
            f"/api/documents/documents/{parse.quote(pdf_name)}/pdf{kind_qs}"
            if pdf_name
            else None
        )

        md_url = None
        md_published = False
        if local_md and os.path.isfile(local_md) and publish_md:
            published = publish_documents_markdown_to_artifacts(
                local_md,
                user_id=user_id,
                file_name=md_name or None,
                kind=kind,
                source_file_name=filename or None,
            )
            if published:
                md_url = published.get("url")
                md_published = bool(published.get("uploaded"))
                item["md_s3_key"] = published.get("s3_key")
                item["md_local_artifacts"] = published.get("local_path")
            json_path = str(item.get("json_path") or "").strip()
            if not json_path and md_name:
                stem = os.path.splitext(md_name)[0]
                json_path = documents_json_local_path(
                    f"{stem}.json", user_id=user_id, kind=kind
                )
            if json_path and os.path.isfile(json_path):
                publish_documents_json_to_s3(
                    json_path, user_id=user_id, kind=kind
                )
        elif md_name:
            md_url = documents_md_artifacts_public_url(
                md_name, user_id=user_id, kind=kind
            )

        item["md_available"] = bool(local_md and os.path.isfile(local_md))
        item["md_url"] = md_url
        item["md_published"] = md_published
        if local_md and os.path.isfile(local_md):
            try:
                item["md_bytes"] = os.path.getsize(local_md)
            except OSError:
                item["md_bytes"] = None
        else:
            item["md_bytes"] = None
        item["md_viewer_url"] = (
            f"/api/documents/documents/{parse.quote(md_name)}/markdown{kind_qs}"
            if md_name
            else None
        )
        segment = sanitize_user_path_segment(user_id) or "default"
        kind_folder = "drawings" if kind == "drawing" else "projects"
        if md_name:
            item["md_workspace_path"] = (
                f"/mnt/workspace/{segment}/documents/{kind_folder}/markdown/{md_name}"
            )
        item["display_name"] = (
            str(item.get("original_filename") or "").strip() or filename or md_name
        )
        item["kind"] = kind
        enriched.append(item)
    return enriched


def _documents_unlink_under_roots(path: str, *roots: str) -> bool:
    try:
        resolved = os.path.realpath(path)
    except OSError:
        return False
    allowed = False
    for root in roots:
        try:
            root_real = os.path.realpath(root)
        except OSError:
            continue
        if resolved == root_real or resolved.startswith(root_real + os.sep):
            allowed = True
            break
    if not allowed:
        return False
    try:
        if os.path.isfile(resolved):
            os.unlink(resolved)
            return True
    except OSError:
        return False
    return False


def _documents_delete_s3_key_quiet(s3_key: str | None) -> bool:
    if not s3_bucket or not s3_key:
        return False
    try:
        s3_client = boto3.client(service_name="s3", region_name=bedrock_region)
        s3_client.delete_object(Bucket=s3_bucket, Key=s3_key)
        return True
    except Exception:
        return False


def delete_documents_document(
    user_id: str | None,
    filename: str,
    *,
    kind: str = "project",
) -> dict:
    """Remove one Documents entry: local source + sidecars + list entry (+ S3)."""
    import shutil
    from pathlib import Path as _Path

    name = nfc_filename(filename)
    if not name or name in {".", ".."}:
        raise ValueError("Invalid document name")

    kind_norm = (kind or "project").strip().lower()
    if kind_norm not in {"project", "drawing"}:
        raise ValueError(f"Unsupported kind: {kind}")

    _ensure_documents_on_path()
    from doc_list import DRAWINGS, PROJECTS, get_document, remove_document

    registry = {"project": PROJECTS, "drawing": DRAWINGS}[kind_norm]
    root = ensure_user_documents_dir(user_id)
    artifacts_root = ensure_user_artifacts_dir(user_id)
    registry_root = {
        "project": documents_projects_dir(user_id),
        "drawing": documents_drawings_dir(user_id),
    }[kind_norm]
    sources_dir = {
        "project": documents_projects_docs_dir(user_id),
        "drawing": documents_drawings_docs_dir(user_id),
    }[kind_norm]
    md_dir = {
        "project": documents_projects_markdown_dir(user_id),
        "drawing": documents_drawings_markdown_dir(user_id),
    }[kind_norm]
    json_folder = {
        "project": documents_projects_json_dir(user_id),
        "drawing": documents_drawings_json_dir(user_id),
    }[kind_norm]

    entry = get_document(root, filename=name, registry=registry)
    if entry is None:
        stem = os.path.splitext(name)[0]
        entry = {
            "filename": name,
            "source_path": os.path.join(sources_dir, name),
            "md_path": os.path.join(md_dir, f"{stem}.md"),
            "json_path": os.path.join(json_folder, f"{stem}.json"),
        }
        exists = any(
            p and os.path.isfile(p)
            for p in (
                entry["source_path"],
                entry.get("md_path"),
                entry.get("json_path"),
                os.path.join(registry_root, name),
                os.path.join(registry_root, f"{stem}.md"),
                os.path.join(registry_root, f"{stem}.json"),
            )
        )
        if not exists:
            raise FileNotFoundError(f"Document not found: {name}")

    stem = os.path.splitext(str(entry.get("filename") or name))[0] or os.path.splitext(
        name
    )[0]
    deleted_files: list[str] = []
    allow_roots = (root, artifacts_root, registry_root, sources_dir, md_dir, json_folder)

    paths_to_delete: list[str] = []
    for key in ("source_path", "md_path", "json_path"):
        raw = str(entry.get(key) or "").strip()
        if raw:
            paths_to_delete.append(raw)

    for sibling in (f"{stem}.pdf", f"{stem}.md", f"{stem}.json", name):
        paths_to_delete.append(os.path.join(sources_dir, sibling))
        paths_to_delete.append(os.path.join(md_dir, sibling))
        paths_to_delete.append(os.path.join(json_folder, sibling))
        paths_to_delete.append(os.path.join(registry_root, sibling))
    md_file = str(entry.get("md_file") or "").strip()
    if md_file:
        md_base = os.path.basename(md_file)
        paths_to_delete.append(os.path.join(md_dir, md_base))
        paths_to_delete.append(os.path.join(md_dir, f"{md_base}.metadata.json"))
        paths_to_delete.append(
            documents_md_local_artifacts_path(
                md_file, user_id=user_id, kind=kind_norm
            )
        )
    else:
        paths_to_delete.append(
            documents_md_local_artifacts_path(
                f"{stem}.md", user_id=user_id, kind=kind_norm
            )
        )
    paths_to_delete.append(os.path.join(md_dir, f"{stem}.md.metadata.json"))
    paths_to_delete.append(
        documents_json_local_path(f"{stem}.json", user_id=user_id, kind=kind_norm)
    )

    seen: set[str] = set()
    for path in paths_to_delete:
        try:
            resolved = str(_Path(path).expanduser().resolve())
        except OSError:
            continue
        if resolved in seen:
            continue
        seen.add(resolved)
        if _documents_unlink_under_roots(resolved, *allow_roots):
            deleted_files.append(resolved)

    pages_root = _Path(documents_converted_dir(user_id)) / ".pdf_pages"
    deleted_dirs: list[str] = []
    if pages_root.is_dir() and stem:
        for work in pages_root.iterdir():
            if not work.is_dir():
                continue
            if work.name == stem or work.name.startswith(f"{stem}_"):
                try:
                    shutil.rmtree(work)
                    deleted_dirs.append(str(work))
                except OSError:
                    logger.warning("Failed to remove pdf_pages dir: %s", work)

    s3_deleted: list[str] = []
    entry_s3 = str(entry.get("s3_key") or "").strip()
    if entry_s3 and _documents_delete_s3_key_quiet(entry_s3):
        s3_deleted.append(entry_s3)

    s3_candidates = [
        documents_pdf_s3_key_for_kind(f"{stem}.pdf", user_id=user_id, kind=kind_norm),
        documents_pdf_s3_key_for_kind(name, user_id=user_id, kind=kind_norm),
        _documents_legacy_flat_s3_key(f"{stem}.pdf", user_id=user_id, kind=kind_norm),
        _documents_legacy_flat_s3_key(name, user_id=user_id, kind=kind_norm),
        documents_md_artifacts_s3_key(f"{stem}.md", user_id=user_id, kind=kind_norm),
        documents_markdown_metadata_s3_key(
            f"{stem}.md", user_id=user_id, kind=kind_norm
        ),
        documents_json_s3_key(f"{stem}.json", user_id=user_id, kind=kind_norm),
        documents_md_runtime_workspace_s3_key(
            f"{stem}.md", user_id=user_id, kind=kind_norm
        ),
        documents_json_runtime_workspace_s3_key(
            f"{stem}.json", user_id=user_id, kind=kind_norm
        ),
        # Legacy artifacts path
        f"artifacts/{(projectName or 'default').strip().strip('/') or 'default'}/"
        f"{sanitize_user_path_segment(user_id) or 'default'}/md/{stem}.md",
    ]
    for key in s3_candidates:
        if key and key not in s3_deleted and _documents_delete_s3_key_quiet(key):
            s3_deleted.append(key)

    removed = remove_document(root, filename=name, registry=registry)
    if not removed and entry.get("source_path"):
        removed = remove_document(
            root, source_path=str(entry.get("source_path")), registry=registry
        )

    if not removed and not deleted_files and not deleted_dirs:
        raise FileNotFoundError(f"Document not found: {name}")

    return {
        "ok": True,
        "filename": name,
        "kind": kind_norm,
        "removed_from_list": bool(removed),
        "deleted_files": deleted_files,
        "deleted_dirs": deleted_dirs,
        "s3_deleted": s3_deleted,
    }
