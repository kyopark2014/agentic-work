"""Knowledge Wiki API — Settings list / register / view / delete."""

from __future__ import annotations

import logging
from urllib.parse import unquote

from fastapi import APIRouter, File, Form, HTTPException, Query, Request, UploadFile
from fastapi.responses import FileResponse, HTMLResponse, Response

from application.viewer_html import VIEWER_HEADERS
from pydantic import BaseModel, Field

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
    max_concurrency: int | None = 4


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
            max_concurrency=int(payload.max_concurrency or 4),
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


class GraphPatternPatch(BaseModel):
    pattern: str = Field(..., min_length=1, max_length=32)


class GraphQueryBody(BaseModel):
    question: str = Field(..., min_length=1, max_length=500)
    mode: str = "bfs"
    budget: int = Field(2000, ge=200, le=8000)


_EMPTY_GRAPH_HTML = (
    "<!doctype html><html lang='ko'><head><meta charset='UTF-8' />"
    "<title>Knowledge Wiki Graph</title></head><body style='"
    "font-family:system-ui,sans-serif;background:#0d1117;color:#e6edf3;"
    "padding:48px;max-width:640px;margin:0 auto;'>"
    "<h1>Knowledge Wiki Graph 없음</h1>"
    "<p>표시할 위키링크가 없습니다. Settings → Wiki → Knowledge Wiki → Sync로 "
    "먼저 위키를 만드세요.</p></body></html>"
)


@router.get("/graph")
def wiki_graph_html(request: Request):
    """LLM Wiki와 동일한 pattern UI(Force Atlas / Neo4j / Holistic)로 위키링크 그래프 표시."""
    user_id = require_user_id(request)
    ensure_configured()
    from knowledge_wiki import graph_html

    if not graph_html.republish(user_id):
        return HTMLResponse(_EMPTY_GRAPH_HTML, status_code=404)
    return FileResponse(
        graph_html.html_path(user_id),
        media_type="text/html; charset=utf-8",
        headers={"Cache-Control": "no-store", "Content-Disposition": "inline"},
    )


@router.patch("/graph/pattern")
def wiki_graph_pattern(body: GraphPatternPatch, request: Request):
    user_id = require_user_id(request)
    ensure_configured()
    from knowledge_wiki import graph_html

    pid = graph_html.set_pattern(user_id, body.pattern)
    if not graph_html.republish(user_id, pattern=pid):
        raise HTTPException(status_code=404, detail="표시할 위키링크가 없습니다.")
    return {"exists": True, "pattern": pid, "status": "ready"}


@router.post("/graph/query")
def wiki_graph_query(body: GraphQueryBody, request: Request):
    """Ask panel inside the graph HTML: BFS/DFS over the wikilink graph."""
    user_id = require_user_id(request)
    ensure_configured()
    from application.graph_query import query_user_graph
    from knowledge_wiki import graph_html, wiki_fs

    json_path = graph_html.graph_json_path(user_id)
    if not json_path.is_file():
        graph_html.republish(user_id)
    if not json_path.is_file():
        raise HTTPException(status_code=404, detail="그래프가 아직 없습니다.")
    root = wiki_fs.ensure_graph_layout(user_id)
    try:
        return query_user_graph(
            json_path,
            body.question,
            mode=body.mode,
            budget=body.budget,
            allowed_roots=[root],
            use_embeddings=False,
        )
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc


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
    return HTMLResponse(html_doc, headers=VIEWER_HEADERS)
