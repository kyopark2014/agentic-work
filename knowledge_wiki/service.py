"""Knowledge Wiki service — upload / parse / list / delete under ``knowledge-wiki/``.

Layout (local + S3)::

    {user}/documents/knowledge-wiki/_legacy/
      docs/                 # originals
      markdown/             # {stem}.md + {stem}.md.metadata.json
      json/                 # {stem}.json
      document_list.json
"""

from __future__ import annotations

import json
import logging
import os
import threading
import traceback
from datetime import datetime, timezone
from pathlib import Path
from typing import Any
from urllib.parse import quote

from knowledge_wiki.backend import get_backend
from knowledge_wiki.filenames import (
    content_disposition,
    decode_upload_filename,
    nfc,
    sanitize_filename,
)
from knowledge_wiki.metadata import build_metadata_document
from knowledge_wiki.paths import (
    DOCS_SUBDIR,
    JSON_SUBDIR,
    CONVERTED_SUBDIR,
    converted_dir,
    docs_dir,
    ensure_layout,
    get_user_wiki_dir,
    json_dir,
    list_path,
    s3_key,
    s3_uri,
)

logger = logging.getLogger("knowledge_wiki.service")

ALLOWED_EXTENSIONS = {
    ".pdf",
    ".md",
    ".txt",
    ".text",
    ".rst",
    ".markdown",
    ".docx",
    ".pptx",
    ".csv",
    ".json",
    ".html",
    ".htm",
}
_NATIVE_MARKDOWN_EXTS = {".md", ".markdown"}
_MAX_BYTES = 80 * 1024 * 1024

_SETTINGS_FMP = "knowledge_wiki_foundation_model_parser_enabled"
_SETTINGS_PARALLEL = "knowledge_wiki_parallel_processing_enabled"

_parse_lock = threading.Lock()
_parse_jobs: dict[str, dict[str, Any]] = {}
_sync_lock = threading.Lock()
_sync_states: dict[str, dict[str, Any]] = {}
_sync_running: set[str] = set()

# Re-export for routes
__all__ = [
    "KnowledgeWikiServiceError",
    "content_disposition",
    "decode_upload_filename",
    "sanitize_filename",
    "nfc",
    "get_config",
    "put_config",
    "get_sync_status",
    "start_sync",
    "upload_document",
    "list_documents",
    "delete_document",
    "enrich_document",
    "resolve_source_path",
    "resolve_markdown_path",
    "markdown_viewer_html",
]


class KnowledgeWikiServiceError(Exception):
    def __init__(self, detail: str, status_code: int = 400):
        super().__init__(detail)
        self.detail = detail
        self.status_code = status_code


def _user_key(user_id: str | None) -> str:
    return get_backend().user_segment(user_id) or "default"


def _now_iso() -> str:
    return datetime.now(timezone.utc).isoformat()


def _default_sync_state(user_id: str) -> dict[str, Any]:
    return {
        "user_id": user_id,
        "status": "idle",
        "message": None,
        "error": None,
        "last_success_at": None,
        "progress": {
            "file": None,
            "file_i": None,
            "file_n": None,
            "page": None,
            "page_n": None,
            "pct": None,
            "aggregated": False,
        },
    }


def _get_sync_state(user_id: str) -> dict[str, Any]:
    key = _user_key(user_id)
    with _sync_lock:
        state = _sync_states.get(key)
        if state is None:
            state = _default_sync_state(user_id)
            _sync_states[key] = state
        return dict(state)


def _update_sync_state(user_id: str, **updates: Any) -> dict[str, Any]:
    key = _user_key(user_id)
    with _sync_lock:
        state = _sync_states.get(key)
        if state is None:
            state = _default_sync_state(user_id)
            _sync_states[key] = state
        progress = updates.pop("progress", None)
        state.update(updates)
        if progress is not None and isinstance(progress, dict):
            merged = dict(state.get("progress") or {})
            merged.update(progress)
            state["progress"] = merged
        return dict(state)


def get_config(user_id: str | None) -> dict[str, bool]:
    settings = get_backend().read_settings(user_id)
    return {
        "foundation_model_parser_enabled": bool(settings.get(_SETTINGS_FMP, True)),
        "parallel_processing_enabled": bool(settings.get(_SETTINGS_PARALLEL, True)),
    }


def put_config(
    user_id: str | None,
    *,
    foundation_model_parser_enabled: bool | None = None,
    parallel_processing_enabled: bool | None = None,
) -> dict[str, bool]:
    if not get_backend().user_segment(user_id):
        raise KnowledgeWikiServiceError("Invalid user_id", 400)
    raw = dict(get_backend().read_settings(user_id))
    if foundation_model_parser_enabled is not None:
        raw[_SETTINGS_FMP] = bool(foundation_model_parser_enabled)
    if parallel_processing_enabled is not None:
        raw[_SETTINGS_PARALLEL] = bool(parallel_processing_enabled)
    get_backend().write_settings(user_id, raw)
    return get_config(user_id)


def get_sync_status(user_id: str) -> dict[str, Any]:
    state = _get_sync_state(user_id)
    cfg = get_config(user_id)
    key = _user_key(user_id)
    with _parse_lock:
        active = [v for k, v in _parse_jobs.items() if k.startswith(f"{key}:")]
    if active and state.get("status") not in {"queued", "running"}:
        first = active[0]
        state = _update_sync_state(
            user_id,
            status="running",
            message="Knowledge Wiki 동기화를 백그라운드에서 실행 중입니다.",
            progress={
                "file": first.get("filename"),
                "file_i": 1,
                "file_n": len(active),
                "pct": None,
            },
        )
    return {
        **state,
        "foundation_model_parser_enabled": cfg["foundation_model_parser_enabled"],
        "parallel_processing_enabled": cfg["parallel_processing_enabled"],
    }


def _load_list(user_id: str | None) -> dict[str, Any]:
    path = list_path(user_id)
    if not path.is_file():
        return {"documents": [], "updated_at": None}
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
        if not isinstance(data, dict):
            return {"documents": [], "updated_at": None}
        docs = data.get("documents")
        if not isinstance(docs, list):
            data["documents"] = []
        return data
    except (OSError, json.JSONDecodeError) as exc:
        logger.warning("Failed to load wiki list %s: %s", path, exc)
        return {"documents": [], "updated_at": None}


def _save_list(user_id: str | None, data: dict[str, Any]) -> None:
    path = list_path(user_id)
    data["updated_at"] = _now_iso()
    path.write_text(
        json.dumps(data, ensure_ascii=False, indent=2) + "\n",
        encoding="utf-8",
    )


def _upsert_entry(user_id: str | None, entry: dict[str, Any]) -> dict[str, Any]:
    data = _load_list(user_id)
    docs = list(data.get("documents") or [])
    key = nfc(entry.get("filename") or "")
    replaced = False
    for i, prev in enumerate(docs):
        if nfc(prev.get("filename") or "") == key:
            merged = {**prev, **entry}
            docs[i] = merged
            entry = merged
            replaced = True
            break
    if not replaced:
        docs.append(entry)
    data["documents"] = docs
    _save_list(user_id, data)
    return entry


def _remove_entry(user_id: str | None, filename: str) -> bool:
    data = _load_list(user_id)
    key = nfc(filename)
    docs = [
        d for d in (data.get("documents") or []) if nfc(d.get("filename") or "") != key
    ]
    if len(docs) == len(data.get("documents") or []):
        return False
    data["documents"] = docs
    _save_list(user_id, data)
    return True


def _public_url_for_key(s3_key_value: str | None) -> str | None:
    sharing = get_backend().sharing_url()
    if not s3_key_value or not sharing:
        return None
    parts = [quote(p) for p in s3_key_value.split("/")]
    return f"{sharing.rstrip('/')}/{'/'.join(parts)}"


def _resolve_local_markdown(user_id: str | None, stem: str) -> Path | None:
    primary = converted_dir(user_id) / f"{stem}.md"
    if primary.is_file():
        return primary
    return None


def _is_native_markdown(path: Path | str) -> bool:
    return Path(path).suffix.lower() in _NATIVE_MARKDOWN_EXTS


def _extract_text_body(
    src: Path,
    *,
    user_id: str,
    use_fmp: bool,
    parallel: bool,
) -> tuple[str, Path | None]:
    suffix = src.suffix.lower()
    work_dir: Path | None = None
    if suffix == ".pdf":
        from knowledge_wiki import pdf2text

        work_dir = ensure_layout(user_id) / "out" / ".pdf_pages" / src.stem
        work_dir.mkdir(parents=True, exist_ok=True)
        body = pdf2text.pdf_to_text(
            src,
            use_foundation_model=use_fmp,
            work_dir=work_dir,
            parallel_pages=bool(parallel and use_fmp),
        )
        return body, work_dir

    if suffix in {
        ".md",
        ".markdown",
        ".txt",
        ".text",
        ".rst",
        ".html",
        ".htm",
        ".csv",
        ".json",
    }:
        return src.read_text(encoding="utf-8", errors="replace"), None

    try:
        return src.read_text(encoding="utf-8", errors="replace"), None
    except Exception:
        return f"# {src.name}\n\n(텍스트 추출을 지원하지 않는 형식입니다.)\n", None


def _write_meta_and_markdown(
    user_id: str,
    src: Path,
    body: str,
    *,
    use_fmp: bool,
    work_dir: Path | None,
) -> tuple[Path, Path, Path]:
    extracted_at = _now_iso()
    md_dir = converted_dir(user_id)
    j_dir = json_dir(user_id)
    md_name = f"{src.stem}.md"
    json_name = f"{src.stem}.json"
    md_path = md_dir / md_name
    json_path = j_dir / json_name
    meta_sidecar = md_dir / f"{md_name}.metadata.json"

    if _is_native_markdown(src):
        if src.is_file():
            md_path.write_bytes(src.read_bytes())
        else:
            md_path.write_text((body or "").rstrip() + "\n", encoding="utf-8")
    else:
        header = (
            f"---\nsource_file: \"{src.name}\"\n"
            f"extracted_by: \"{user_id}\"\n"
            f"extracted_at: \"{extracted_at}\"\n---\n\n"
        )
        md_path.write_text(header + (body or "").strip() + "\n", encoding="utf-8")

    page_count = 0
    if work_dir is not None:
        pages = work_dir / "pages"
        if pages.is_dir():
            page_count = len(list(pages.glob("page_*.png")))

    meta: dict[str, Any] = {
        "filename": md_name,
        "json_filename": json_name,
        "metadata_filename": f"{md_name}.metadata.json",
        "extracted_at": extracted_at,
        "extracted_by": user_id,
        "source": {
            "filename": src.name,
            "bytes": src.stat().st_size if src.is_file() else 0,
            "suffix": src.suffix.lower(),
        },
        "page_count": page_count,
        "char_count": (
            md_path.stat().st_size
            if _is_native_markdown(src) and md_path.is_file()
            else len(body or "")
        ),
        "foundation_model_parser": bool(use_fmp and src.suffix.lower() == ".pdf"),
        "native_markdown": _is_native_markdown(src),
        "markdown_path": str(md_path.resolve()),
        "json_path": str(json_path.resolve()),
    }
    json_path.write_text(
        json.dumps(meta, ensure_ascii=False, indent=2) + "\n",
        encoding="utf-8",
    )

    owners = [get_backend().user_segment(user_id) or str(user_id)]
    kb_meta = build_metadata_document(
        owners=owners,
        original_url=s3_uri(user_id, DOCS_SUBDIR, src.name),
    )
    meta_sidecar.write_text(
        json.dumps(kb_meta, ensure_ascii=False, indent=2) + "\n",
        encoding="utf-8",
    )
    return md_path, json_path, meta_sidecar


def _publish_outputs(
    user_id: str,
    src: Path,
    md_path: Path,
    json_path: Path,
    meta_sidecar: Path,
) -> dict[str, str | None]:
    backend = get_backend()
    content_type = backend.content_type(src.name)
    doc_key = s3_key(user_id, DOCS_SUBDIR, src.name)
    md_key = s3_key(user_id, CONVERTED_SUBDIR, md_path.name)
    json_key = s3_key(user_id, JSON_SUBDIR, json_path.name)
    meta_key = s3_key(user_id, CONVERTED_SUBDIR, meta_sidecar.name)

    backend.s3_put(
        key=doc_key,
        body=src.read_bytes(),
        content_type=content_type if isinstance(content_type, str) else None,
        inline_pdf=src.suffix.lower() == ".pdf",
    )
    backend.s3_put(
        key=md_key,
        body=md_path.read_bytes(),
        content_type="text/markdown; charset=utf-8",
    )
    backend.s3_put(
        key=json_key,
        body=json_path.read_bytes(),
        content_type="application/json",
    )
    backend.s3_put(
        key=meta_key,
        body=meta_sidecar.read_bytes(),
        content_type="application/json",
    )
    return {
        "doc_s3_key": doc_key,
        "md_s3_key": md_key,
        "json_s3_key": json_key,
        "meta_s3_key": meta_key,
        "pdf_url": _public_url_for_key(doc_key) if src.suffix.lower() == ".pdf" else None,
        "md_url": _public_url_for_key(md_key),
    }


def _bind_progress_hook(
    user_id: str, *, file_i: int | None = None, file_n: int | None = None
):
    from knowledge_wiki import pdf2text

    def _hook(**kwargs: Any) -> None:
        file_name = kwargs.get("file")
        page = kwargs.get("page")
        page_n = kwargs.get("page_n")
        pct = kwargs.get("pct")
        aggregated = bool(kwargs.get("aggregated"))
        detail = (kwargs.get("detail") or "").strip()
        message = (
            kwargs.get("message") or detail or "Knowledge Wiki 동기화 진행 중…"
        ).strip()
        progress = {
            "file": file_name,
            "file_i": kwargs.get("file_i")
            if kwargs.get("file_i") is not None
            else file_i,
            "file_n": kwargs.get("file_n")
            if kwargs.get("file_n") is not None
            else file_n,
            "page": page,
            "page_n": page_n,
            "pct": pct,
            "aggregated": aggregated,
        }
        _update_sync_state(
            user_id,
            status="running",
            message=message,
            progress=progress,
        )

    pdf2text.set_progress_hook(_hook)


def _clear_progress_hook() -> None:
    from knowledge_wiki import pdf2text

    pdf2text.set_progress_hook(None)


def _parse_and_finalize(
    user_id: str,
    filename: str,
    *,
    use_fmp: bool,
    parallel: bool,
    file_i: int | None = None,
    file_n: int | None = None,
) -> dict[str, Any]:
    src = docs_dir(user_id) / filename
    if not src.is_file():
        raise KnowledgeWikiServiceError(f"Document not found: {filename}", 404)

    _upsert_entry(
        user_id,
        {"filename": filename, "status": "extracting", "updated_at": _now_iso()},
    )
    native_md = _is_native_markdown(src)
    _update_sync_state(
        user_id,
        status="running",
        message=(
            f"{filename} 마크다운 등록 중…" if native_md else f"{filename} 변환 중…"
        ),
        progress={
            "file": filename,
            "file_i": file_i,
            "file_n": file_n,
            "page": None,
            "page_n": None,
            "pct": 0 if native_md else None,
            "aggregated": False,
        },
    )
    if not native_md:
        _bind_progress_hook(user_id, file_i=file_i, file_n=file_n)
    try:
        if native_md:
            body = ""
            work_dir = None
        else:
            body, work_dir = _extract_text_body(
                src, user_id=user_id, use_fmp=use_fmp, parallel=parallel
            )
        md_path, json_path, meta_sidecar = _write_meta_and_markdown(
            user_id, src, body, use_fmp=use_fmp, work_dir=work_dir
        )
        published = _publish_outputs(user_id, src, md_path, json_path, meta_sidecar)
        entry = {
            "filename": filename,
            "display_name": filename,
            "original_filename": filename,
            "status": "extracted",
            "bytes": src.stat().st_size,
            "md_file": md_path.name,
            "md_path": str(md_path),
            "json_path": str(json_path),
            "md_bytes": md_path.stat().st_size,
            "extracted_at": _now_iso(),
            "created_at": _now_iso(),
            "foundation_model_parser": use_fmp and src.suffix.lower() == ".pdf",
            "parallel_processing": parallel and use_fmp,
            "native_markdown": native_md,
            **published,
        }
        return _upsert_entry(user_id, entry)
    except Exception as exc:
        logger.error("Parse failed for %s: %s", filename, traceback.format_exc())
        _upsert_entry(
            user_id,
            {
                "filename": filename,
                "status": "error",
                "error": str(exc),
                "updated_at": _now_iso(),
            },
        )
        raise
    finally:
        if not native_md:
            _clear_progress_hook()


def _pending_sync_filenames(user_id: str) -> list[str]:
    data = _load_list(user_id)
    pending: list[str] = []
    for doc in data.get("documents") or []:
        status = (doc.get("status") or "").strip()
        filename = (doc.get("filename") or "").strip()
        if not filename:
            continue
        if status in {"uploaded", "extracting", "error"}:
            if (docs_dir(user_id) / filename).is_file():
                pending.append(filename)
            continue
        if status == "extracted":
            stem = Path(filename).stem
            if not _resolve_local_markdown(user_id, stem) and (
                docs_dir(user_id) / filename
            ).is_file():
                pending.append(filename)
    return pending


def _run_sync_job(user_id: str, *, filenames: list[str] | None = None) -> None:
    key = _user_key(user_id)
    cfg = get_config(user_id)
    use_fmp = cfg["foundation_model_parser_enabled"]
    parallel = cfg["parallel_processing_enabled"]
    try:
        targets = list(filenames or _pending_sync_filenames(user_id))
        if not targets:
            _update_sync_state(
                user_id,
                status="unchanged",
                message="No files changed since last run. Nothing to update.",
                error=None,
                progress={
                    "file": None,
                    "file_i": None,
                    "file_n": None,
                    "page": None,
                    "page_n": None,
                    "pct": None,
                    "aggregated": False,
                },
            )
            return

        _update_sync_state(
            user_id,
            status="running",
            message="Knowledge Wiki 동기화를 백그라운드에서 실행 중입니다.",
            error=None,
            progress={
                "file": targets[0],
                "file_i": 1,
                "file_n": len(targets),
                "page": None,
                "page_n": None,
                "pct": 0,
                "aggregated": False,
            },
        )

        errors: list[str] = []
        for i, filename in enumerate(targets, start=1):
            job_key = f"{key}:{filename}"
            with _parse_lock:
                _parse_jobs[job_key] = {
                    "filename": filename,
                    "started_at": _now_iso(),
                    "status": "extracting",
                }
            try:
                _parse_and_finalize(
                    user_id,
                    filename,
                    use_fmp=bool(use_fmp),
                    parallel=bool(parallel),
                    file_i=i,
                    file_n=len(targets),
                )
            except Exception as exc:
                errors.append(f"{filename}: {exc}")
            finally:
                with _parse_lock:
                    _parse_jobs.pop(job_key, None)

        if errors and len(errors) >= len(targets):
            _update_sync_state(
                user_id,
                status="error",
                error="; ".join(errors),
                message="Knowledge Wiki 동기화에 실패했습니다.",
                progress={
                    "file": None,
                    "file_i": len(targets),
                    "file_n": len(targets),
                    "pct": 100,
                },
            )
        elif errors:
            _update_sync_state(
                user_id,
                status="ready",
                error="; ".join(errors),
                message="Knowledge Wiki 변환이 일부 완료되었습니다.",
                last_success_at=_now_iso(),
                progress={
                    "file": None,
                    "file_i": len(targets),
                    "file_n": len(targets),
                    "page": None,
                    "page_n": None,
                    "pct": 100,
                    "aggregated": False,
                },
            )
            try:
                from knowledge_wiki.s3_sync import publish_user_wiki_to_s3

                publish_user_wiki_to_s3(user_id)
            except Exception:
                logger.warning("S3 publish after partial sync failed", exc_info=True)
        else:
            _update_sync_state(
                user_id,
                status="ready",
                message="Knowledge Wiki 동기화가 완료되었습니다.",
                error=None,
                last_success_at=_now_iso(),
                progress={
                    "file": None,
                    "file_i": len(targets),
                    "file_n": len(targets),
                    "page": None,
                    "page_n": None,
                    "pct": 100,
                    "aggregated": False,
                },
            )
            try:
                from knowledge_wiki.s3_sync import publish_user_wiki_to_s3

                publish_user_wiki_to_s3(user_id)
            except Exception:
                logger.warning("S3 publish after sync failed", exc_info=True)
    finally:
        with _sync_lock:
            _sync_running.discard(key)


def start_sync(
    user_id: str,
    *,
    filenames: list[str] | None = None,
) -> dict[str, Any]:
    """Enqueue markdown extraction into ``wiki/`` (no KB / no distill)."""
    key = _user_key(user_id)
    with _sync_lock:
        if key in _sync_running:
            return get_sync_status(user_id)
        _sync_running.add(key)

    _update_sync_state(
        user_id,
        status="queued",
        message="Knowledge Wiki 동기화 대기 중…",
        error=None,
        progress={
            "file": None,
            "file_i": None,
            "file_n": None,
            "page": None,
            "page_n": None,
            "pct": None,
            "aggregated": False,
        },
    )
    threading.Thread(
        target=_run_sync_job,
        kwargs={"user_id": user_id, "filenames": filenames},
        daemon=True,
    ).start()
    return get_sync_status(user_id)


def upload_document(
    user_id: str,
    file_bytes: bytes,
    file_name: str,
    *,
    use_fmp: bool | None = None,
    parallel: bool | None = None,
    parse_async: bool = True,
) -> dict[str, Any]:
    if not file_bytes:
        raise KnowledgeWikiServiceError("Empty file", 400)
    if len(file_bytes) > _MAX_BYTES:
        raise KnowledgeWikiServiceError(
            f"파일이 너무 큽니다 (최대 {_MAX_BYTES // (1024 * 1024)}MB).",
            400,
        )
    safe_name = sanitize_filename(file_name)
    ext = Path(safe_name).suffix.lower()
    if ext not in ALLOWED_EXTENSIONS:
        raise KnowledgeWikiServiceError(
            f"Unsupported file type: {ext or '(none)'}", 400
        )

    cfg = get_config(user_id)
    if use_fmp is None:
        use_fmp = cfg["foundation_model_parser_enabled"]
    if parallel is None:
        parallel = cfg["parallel_processing_enabled"]

    dest = docs_dir(user_id) / safe_name
    dest.write_bytes(file_bytes)

    backend = get_backend()
    content_type = backend.content_type(safe_name)
    doc_key = s3_key(user_id, DOCS_SUBDIR, safe_name)
    uploaded = backend.s3_put(
        key=doc_key,
        body=file_bytes,
        content_type=content_type if isinstance(content_type, str) else None,
        inline_pdf=ext == ".pdf",
    )

    entry = {
        "filename": safe_name,
        "display_name": safe_name,
        "original_filename": file_name,
        "status": "uploaded",
        "bytes": len(file_bytes),
        "created_at": _now_iso(),
        "doc_s3_key": doc_key,
        "pdf_url": (uploaded or {}).get("url") if ext == ".pdf" else None,
        "pdf_available": ext == ".pdf",
    }
    entry = _upsert_entry(user_id, entry)

    if parse_async:
        start_sync(user_id, filenames=[safe_name])
        entry["status"] = "extracting"
        entry = _upsert_entry(user_id, entry)
        return entry

    return entry


def enrich_document(doc: dict[str, Any], user_id: str) -> dict[str, Any]:
    out = dict(doc)
    filename = out.get("filename") or ""
    stem = Path(filename).stem
    md_path = _resolve_local_markdown(user_id, stem)
    j_path = json_dir(user_id) / f"{stem}.json"
    src_path = docs_dir(user_id) / filename

    out["md_available"] = bool(md_path and md_path.is_file())
    out["pdf_available"] = src_path.is_file() and Path(filename).suffix.lower() == ".pdf"
    if md_path and md_path.is_file():
        out["md_file"] = md_path.name
        out["md_path"] = str(md_path)
        out["md_bytes"] = md_path.stat().st_size
        out["md_viewer_url"] = f"/api/knowledge-wiki/{quote(filename)}/markdown"
        if not out.get("md_s3_key"):
            out["md_s3_key"] = s3_key(user_id, CONVERTED_SUBDIR, md_path.name)
        if not out.get("md_url"):
            out["md_url"] = _public_url_for_key(out.get("md_s3_key"))
        out["md_workspace_path"] = str(md_path)
    if j_path.is_file():
        out["json_path"] = str(j_path)
        out["meta_available"] = True
    if src_path.is_file():
        out["bytes"] = out.get("bytes") or src_path.stat().st_size
        out["pdf_api_url"] = f"/api/knowledge-wiki/{quote(filename)}/pdf"
        if not out.get("doc_s3_key"):
            out["doc_s3_key"] = s3_key(user_id, DOCS_SUBDIR, filename)
        if out["pdf_available"] and not out.get("pdf_url"):
            out["pdf_url"] = _public_url_for_key(out.get("doc_s3_key"))
    if out.get("status") == "extracted" and not out.get("md_available"):
        out["status"] = "uploaded"
    elif out.get("md_available") and out.get("status") in {
        "extracting",
        "uploaded",
        "error",
        "queued",
    }:
        out["status"] = "extracted"
        if filename:
            _upsert_entry(
                user_id,
                {
                    "filename": filename,
                    "status": "extracted",
                    "md_file": out.get("md_file"),
                    "md_path": out.get("md_path"),
                    "extracted_at": out.get("extracted_at") or _now_iso(),
                    "updated_at": _now_iso(),
                },
            )
    return out


def list_documents(user_id: str) -> list[dict[str, Any]]:
    ensure_layout(user_id)
    data = _load_list(user_id)
    docs = [enrich_document(d, user_id) for d in (data.get("documents") or [])]
    docs.sort(
        key=lambda d: d.get("extracted_at") or d.get("created_at") or "",
        reverse=True,
    )
    return docs


def delete_document(user_id: str, filename: str) -> None:
    safe = sanitize_filename(filename)
    if safe != nfc(os.path.basename(filename)):
        safe = nfc(os.path.basename(filename))
    stem = Path(safe).stem
    paths = [
        docs_dir(user_id) / safe,
        converted_dir(user_id) / f"{stem}.md",
        converted_dir(user_id) / f"{stem}.md.metadata.json",
        json_dir(user_id) / f"{stem}.json",
    ]
    for path in paths:
        try:
            if path.is_file():
                path.unlink()
        except OSError as exc:
            logger.warning("Failed to delete %s: %s", path, exc)

    backend = get_backend()
    for sub, name in (
        (DOCS_SUBDIR, safe),
        (CONVERTED_SUBDIR, f"{stem}.md"),
        (CONVERTED_SUBDIR, f"{stem}.md.metadata.json"),
        (JSON_SUBDIR, f"{stem}.json"),
    ):
        backend.s3_delete(s3_key(user_id, sub, name))

    if not _remove_entry(user_id, safe):
        _remove_entry(user_id, filename)


def resolve_source_path(user_id: str, filename: str) -> Path:
    safe = nfc(os.path.basename(filename))
    path = (docs_dir(user_id) / safe).resolve()
    try:
        path.relative_to(docs_dir(user_id).resolve())
    except ValueError as exc:
        raise KnowledgeWikiServiceError("Invalid document name", 400) from exc
    if not path.is_file():
        raise KnowledgeWikiServiceError(f"Document not found: {filename}", 404)
    return path


def resolve_markdown_path(user_id: str, filename: str) -> Path:
    safe = nfc(os.path.basename(filename))
    stem = Path(safe).stem
    found = _resolve_local_markdown(user_id, stem)
    if not found:
        raise KnowledgeWikiServiceError(f"Markdown not found: {filename}", 404)
    return found.resolve()


def markdown_viewer_html(md_text: str, title: str) -> str:
    return get_backend().markdown_viewer_html(md_text, title or "Markdown")
