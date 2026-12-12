"""Knowledge Wiki API — Settings list / register / view / delete."""

from __future__ import annotations

import logging
from urllib.parse import unquote

from fastapi import APIRouter, File, Form, HTTPException, Query, Request, UploadFile
from fastapi.responses import FileResponse, HTMLResponse, Response
from pydantic import BaseModel

from application.api.routes_auth import require_user_id
from application.services import knowledge_wiki_host as kw_host
from application.services.knowledge_wiki_host import ensure_configured

logger = logging.getLogger("routes_knowledge_wiki")

router = APIRouter(prefix="/api/knowledge-wiki", tags=["knowledge-wiki"])


class KnowledgeWikiConfigPut(BaseModel):
    foundation_model_parser_enabled: bool | None = None
    parallel_processing_enabled: bool | None = None


class DistillBody(BaseModel):
    filenames: list[str] | None = None
    resolve_limit: int | None = 10
    max_concurrency: int | None = 2


def _svc():
    ensure_configured()
    from knowledge_wiki import service as svc

    return svc


def _query():
    ensure_configured()
    from knowledge_wiki import wiki_query

    return wiki_query


def _safe_name(name: str) -> str:
    svc = _svc()
    cleaned = svc.nfc(unquote(name or ""))
    cleaned = cleaned.replace("\\", "/").split("/")[-1]
    if not cleaned or cleaned in {".", ".."}:
        raise HTTPException(status_code=400, detail="Invalid document name")
    return cleaned


def _resolve_upload_filename(
    file: UploadFile,
    original_filename: str | None,
) -> str:
    svc = _svc()
    candidates = [
        (original_filename or "").strip(),
        svc.decode_upload_filename(file.filename),
        (file.filename or "").strip(),
    ]
    for raw in candidates:
        if not raw:
            continue
        safe = svc.sanitize_filename(raw)
        if any(ord(c) > 127 for c in safe):
            return safe
    for raw in candidates:
        if raw:
            return svc.sanitize_filename(raw)
    return svc.sanitize_filename("upload.bin")


@router.get("/config")
def get_config(request: Request):
    user_id = require_user_id(request)
    return _svc().get_config(user_id)


@router.put("/config")
def put_config(request: Request, body: KnowledgeWikiConfigPut):
    user_id = require_user_id(request)
    return _svc().put_config(
        user_id,
        foundation_model_parser_enabled=body.foundation_model_parser_enabled,
        parallel_processing_enabled=body.parallel_processing_enabled,
    )


@router.get("/status")
def get_status(request: Request):
    user_id = require_user_id(request)
    return _svc().get_sync_status(user_id)


@router.post("/sync")
def sync_knowledge_wiki(request: Request):
    user_id = require_user_id(request)
    return _svc().start_sync(user_id)


@router.get("/list")
def list_documents(request: Request):
    user_id = require_user_id(request)
    documents = _svc().list_documents(user_id)
    return {
        "documents": documents,
        "doc_count": len(documents),
    }


@router.post("/distill")
def distill_wiki(request: Request, body: DistillBody | None = None):
    """Queue extract → resolve → analyze → organize (poll GET /distill/status)."""
    user_id = require_user_id(request)
    payload = body or DistillBody()
    try:
        return kw_host.start_distill(
            user_id,
            filenames=payload.filenames,
            resolve_limit=int(payload.resolve_limit or 10),
            max_concurrency=int(payload.max_concurrency or 2),
        )
    except Exception as exc:
        logger.exception("distill failed to start")
        raise HTTPException(status_code=500, detail=str(exc)) from exc


@router.get("/distill/status")
def distill_status(request: Request):
    user_id = require_user_id(request)
    return kw_host.get_distill_status(user_id)


@router.get("/wiki/tree")
def wiki_tree(request: Request):
    user_id = require_user_id(request)
    return _query().tree(user_id)


@router.get("/wiki/list")
def wiki_list(
    request: Request,
    prefix: str = Query(""),
    ext: str = Query("md"),
):
    user_id = require_user_id(request)
    return _query().list_files(user_id, prefix=prefix, ext=ext)


@router.get("/wiki/read")
def wiki_read(
    request: Request,
    path: str = Query(..., description="Wiki-relative path, e.g. entities/acme.md"),
):
    user_id = require_user_id(request)
    try:
        return _query().read(user_id, path)
    except FileNotFoundError as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc


@router.get("/wiki/search")
def wiki_search(
    request: Request,
    q: str = Query(""),
    limit: int = Query(30),
):
    user_id = require_user_id(request)
    return _query().search(user_id, q, limit=limit)


@router.get("/wiki/grep")
def wiki_grep(
    request: Request,
    pattern: str = Query(...),
    limit: int = Query(50),
):
    user_id = require_user_id(request)
    try:
        return _query().grep(user_id, pattern, limit=limit)
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc


@router.get("/wiki/graph")
def wiki_graph(request: Request, limit: int = Query(200)):
    user_id = require_user_id(request)
    return _query().graph(user_id, limit=limit)


@router.get("/wiki/health")
def wiki_health(request: Request):
    user_id = require_user_id(request)
    return _query().health(user_id)


@router.post("/upload")
async def upload_document(
    request: Request,
    file: UploadFile = File(...),
    original_filename: str | None = Form(
        None,
        description="UTF-8 original name from the browser (avoids multipart mangling)",
    ),
    parse: int = Query(
        1,
        description="1=start sync after upload, 0=upload only (caller starts /sync)",
    ),
):
    user_id = require_user_id(request)
    svc = _svc()
    file_name = _resolve_upload_filename(file, original_filename)
    logger.info(
        "Knowledge Wiki upload name resolve: form=%r multipart=%r → %r",
        original_filename,
        file.filename,
        file_name,
    )
    file_bytes = await file.read()
    try:
        entry = svc.upload_document(
            user_id,
            file_bytes,
            file_name,
            parse_async=bool(parse),
        )
        return {"ok": True, "document": entry}
    except svc.KnowledgeWikiServiceError as exc:
        raise HTTPException(status_code=exc.status_code, detail=exc.detail) from exc


@router.delete("/{filename}")
def delete_document(request: Request, filename: str):
    user_id = require_user_id(request)
    svc = _svc()
    name = _safe_name(filename)
    try:
        svc.delete_document(user_id, name)
        return {"ok": True}
    except svc.KnowledgeWikiServiceError as exc:
        raise HTTPException(status_code=exc.status_code, detail=exc.detail) from exc


@router.get("/{filename}/pdf")
def get_pdf(request: Request, filename: str):
    user_id = require_user_id(request)
    svc = _svc()
    name = _safe_name(filename)
    try:
        path = svc.resolve_source_path(user_id, name)
    except svc.KnowledgeWikiServiceError as exc:
        raise HTTPException(status_code=exc.status_code, detail=exc.detail) from exc
    if path.suffix.lower() != ".pdf":
        return FileResponse(
            path,
            media_type="application/octet-stream",
            headers={
                "Content-Disposition": svc.content_disposition(
                    path.name, disposition="attachment"
                )
            },
        )
    return FileResponse(
        path,
        media_type="application/pdf",
        headers={
            "Content-Disposition": svc.content_disposition(
                path.name, disposition="inline"
            )
        },
    )


@router.get("/{filename}/markdown")
def get_markdown(
    request: Request,
    filename: str,
    download: int = Query(0),
):
    user_id = require_user_id(request)
    svc = _svc()
    name = _safe_name(filename)
    try:
        path = svc.resolve_markdown_path(user_id, name)
    except svc.KnowledgeWikiServiceError as exc:
        raise HTTPException(status_code=exc.status_code, detail=exc.detail) from exc
    text = path.read_text(encoding="utf-8", errors="replace")
    if download:
        return Response(
            content=text.encode("utf-8"),
            media_type="text/markdown; charset=utf-8",
            headers={
                "Content-Disposition": svc.content_disposition(
                    path.name, disposition="attachment"
                )
            },
        )
    html_doc = svc.markdown_viewer_html(text, path.name)
    return HTMLResponse(html_doc)
