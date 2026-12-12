"""Per-user Knowledge Wiki storage layout helpers."""

from __future__ import annotations

from pathlib import Path

from knowledge_wiki.backend import get_backend

ROOT_NAME = "knowledge-wiki"
DOCS_SUBDIR = "docs"
WIKI_SUBDIR = "wiki"
JSON_SUBDIR = "json"
LIST_NAME = "document_list.json"


def get_user_wiki_dir(user_id: str | None) -> Path:
    backend = get_backend()
    return Path(backend.session_root(user_id)) / ROOT_NAME


def ensure_layout(user_id: str | None) -> Path:
    root = get_user_wiki_dir(user_id)
    for sub in (DOCS_SUBDIR, WIKI_SUBDIR, JSON_SUBDIR):
        (root / sub).mkdir(parents=True, exist_ok=True)
    return root


def docs_dir(user_id: str | None) -> Path:
    return ensure_layout(user_id) / DOCS_SUBDIR


def wiki_dir(user_id: str | None) -> Path:
    return ensure_layout(user_id) / WIKI_SUBDIR


def json_dir(user_id: str | None) -> Path:
    return ensure_layout(user_id) / JSON_SUBDIR


def list_path(user_id: str | None) -> Path:
    return ensure_layout(user_id) / LIST_NAME


def s3_key(user_id: str | None, subdir: str, file_name: str) -> str:
    from knowledge_wiki.filenames import sanitize_filename

    backend = get_backend()
    segment = backend.user_segment(user_id) or "default"
    safe = sanitize_filename(file_name)
    return f"{segment}/{ROOT_NAME}/{subdir.strip('/')}/{safe}"


def s3_uri(user_id: str | None, subdir: str, file_name: str) -> str:
    backend = get_backend()
    bucket = (backend.s3_bucket() or "").strip()
    key = s3_key(user_id, subdir, file_name)
    if not bucket:
        return key
    return f"s3://{bucket}/{key}"
