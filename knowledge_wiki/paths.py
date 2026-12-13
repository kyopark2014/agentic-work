"""Per-user Knowledge Wiki storage layout helpers."""

from __future__ import annotations

from pathlib import Path

from knowledge_wiki.backend import get_backend

# Lives under the user's Documents area: {user}/documents/knowledge-wiki/ (local + S3).
ROOT_NAME = "documents/knowledge-wiki"
# Wiki pages (entities/, relations/, _index.md, ...) live directly in
# {user}/documents/knowledge-wiki/. The shared docs/, json/, markdown/ belong to
# Documents (one level up); each wiki keeps only its own results in its folder.
# The legacy upload/convert API keeps its working files under _legacy/ so they
# never mix with wiki pages.
LEGACY_SUBDIR = "_legacy"
DOCS_SUBDIR = f"{LEGACY_SUBDIR}/docs"
WIKI_SUBDIR = ""  # wiki pages = the knowledge-wiki root itself
CONVERTED_SUBDIR = f"{LEGACY_SUBDIR}/markdown"  # legacy convert API output ({stem}.md)
JSON_SUBDIR = f"{LEGACY_SUBDIR}/json"
LIST_NAME = f"{LEGACY_SUBDIR}/document_list.json"


def get_user_wiki_dir(user_id: str | None) -> Path:
    backend = get_backend()
    return Path(backend.session_root(user_id)) / ROOT_NAME


DOCUMENTS_MARKDOWN_PATH = "documents/markdown"
DOCUMENTS_VAULT_PATH = "documents/vault"


def documents_markdown_dir(user_id: str | None) -> Path:
    """Documents OCR output ``{user}/documents/markdown`` - Distill input corpus."""
    backend = get_backend()
    return Path(backend.session_root(user_id)) / DOCUMENTS_MARKDOWN_PATH


def documents_vault_dir(user_id: str | None) -> Path:
    """ob-note vault mirror from Documents Note Sync (``{user}/documents/vault``)."""
    backend = get_backend()
    return Path(backend.session_root(user_id)) / DOCUMENTS_VAULT_PATH


def ensure_layout(user_id: str | None) -> Path:
    root = get_user_wiki_dir(user_id)
    for sub in (DOCS_SUBDIR, JSON_SUBDIR):
        (root / sub).mkdir(parents=True, exist_ok=True)
    return root


def docs_dir(user_id: str | None) -> Path:
    return ensure_layout(user_id) / DOCS_SUBDIR


def wiki_dir(user_id: str | None) -> Path:
    return ensure_layout(user_id)


def converted_dir(user_id: str | None) -> Path:
    """Legacy upload/convert API markdown output (never wiki pages)."""
    path = ensure_layout(user_id) / CONVERTED_SUBDIR
    path.mkdir(parents=True, exist_ok=True)
    return path


def json_dir(user_id: str | None) -> Path:
    return ensure_layout(user_id) / JSON_SUBDIR


def list_path(user_id: str | None) -> Path:
    path = ensure_layout(user_id) / LIST_NAME
    path.parent.mkdir(parents=True, exist_ok=True)
    return path


def s3_key(user_id: str | None, subdir: str, file_name: str) -> str:
    from knowledge_wiki.filenames import sanitize_filename

    backend = get_backend()
    segment = backend.user_segment(user_id) or "default"
    safe = sanitize_filename(file_name)
    parts = [segment, ROOT_NAME, subdir.strip("/"), safe]
    return "/".join(p for p in parts if p)


def s3_uri(user_id: str | None, subdir: str, file_name: str) -> str:
    backend = get_backend()
    bucket = (backend.s3_bucket() or "").strip()
    key = s3_key(user_id, subdir, file_name)
    if not bucket:
        return key
    return f"s3://{bucket}/{key}"
