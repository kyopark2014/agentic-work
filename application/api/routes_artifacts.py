"""Artifact markdown/json/csv viewer / download (ess-work style)."""

from __future__ import annotations

import html
import re
import logging
import os
from urllib.parse import quote

import boto3
from botocore.exceptions import ClientError
from fastapi import APIRouter, HTTPException, Request
from fastapi.responses import HTMLResponse, RedirectResponse, Response

from application.api.routes_auth import require_user_id
from application import utils
from application.viewer_html import (
    VIEWER_HEADERS,
    build_csv_viewer_page,
    build_json_viewer_page,
    build_markdown_viewer_page,
)

logger = logging.getLogger("routes_artifacts")

router = APIRouter(prefix="/api/artifacts", tags=["artifacts"])

_MARKDOWN_EXTENSIONS = {".md", ".markdown"}
_JSON_EXTENSIONS = {".json"}
_CSV_EXTENSIONS = {".csv"}
_VIEWER_EXTENSIONS = _MARKDOWN_EXTENSIONS | _JSON_EXTENSIONS | _CSV_EXTENSIONS
_IMAGE_MEDIA_TYPES = {
    ".png": "image/png",
    ".jpg": "image/jpeg",
    ".jpeg": "image/jpeg",
    ".gif": "image/gif",
    ".webp": "image/webp",
}
_TEXT_VIEWER_MAX_BYTES = 8 * 1024 * 1024


def _safe_relative_path(file_path: str) -> str:
    raw = (file_path or "").strip().lstrip("/")
    if not raw:
        raise HTTPException(status_code=400, detail="File path is required")
    parts = [p for p in raw.replace("\\", "/").split("/") if p]
    if not parts or any(p == ".." for p in parts):
        raise HTTPException(status_code=400, detail="Invalid file path")
    return "/".join(parts)


def _normalize_artifact_rest(file_path: str, user_id: str) -> str:
    """Return the path under ``{user}/artifacts/`` (filename or nested rest)."""
    rest = _safe_relative_path(file_path)
    segment = utils.sanitize_user_path_segment(user_id)
    if not segment:
        raise HTTPException(status_code=400, detail="Invalid user session")

    parts = rest.split("/")
    # users/{sid}/{user}/artifacts/... → strip session mount prefix
    if (
        len(parts) >= 5
        and parts[0] == "users"
        and parts[2] == segment
        and parts[3] == "artifacts"
    ):
        from application.agentcore_runtime import workspace_session_id

        if parts[1] != workspace_session_id(user_id):
            raise HTTPException(status_code=403, detail="Artifact access denied")
        rest = "/".join(parts[4:])
        parts = rest.split("/")
    # {user}/artifacts/... → strip prefix
    if len(parts) >= 3 and parts[0] == segment and parts[1] == "artifacts":
        rest = "/".join(parts[2:])
    # Legacy artifacts/{user}/... → strip prefix
    elif len(parts) >= 2 and parts[0] == "artifacts" and parts[1] == segment:
        rest = "/".join(parts[2:])
    # {user}/... → strip user
    elif parts[0] == segment:
        rest = "/".join(parts[1:])
    elif len(parts) >= 2 and parts[0] == "artifacts" and parts[1] != segment:
        # artifacts/{other-user}/... is not this session.
        # A single extra segment may be a legacy flat name (artifacts/file.md).
        if len(parts) >= 3:
            raise HTTPException(status_code=403, detail="Artifact access denied")
        rest = parts[1]
    if not rest:
        raise HTTPException(status_code=400, detail="File path is required")
    return rest


def _s3_key_for_user_artifact(user_id: str, file_path: str) -> tuple[str, str]:
    """Return (s3_key, basename) for the caller's artifact."""
    segment = utils.sanitize_user_path_segment(user_id)
    if not segment:
        raise HTTPException(status_code=400, detail="Invalid user session")
    rest = _normalize_artifact_rest(file_path, user_id)
    basename = os.path.basename(rest)
    keys: list[str] = []
    try:
        from application.agentcore_runtime import workspace_session_id

        sid = workspace_session_id(user_id)
        if sid:
            keys.append(f"users/{sid}/{segment}/artifacts/{rest}")
    except Exception:
        logger.debug("workspace session id unavailable for artifact lookup", exc_info=True)
    keys.extend([f"{segment}/artifacts/{rest}", f"artifacts/{segment}/{rest}"])
    bucket = utils.s3_bucket
    if bucket:
        client = boto3.client("s3", region_name=utils.bedrock_region)
        for key in keys:
            try:
                client.head_object(Bucket=bucket, Key=key)
                return key, basename
            except ClientError:
                continue
    return keys[0], basename


def _read_s3_bytes(s3_key: str, *, max_bytes: int | None = None) -> bytes:
    bucket = utils.s3_bucket
    if not bucket:
        raise HTTPException(status_code=503, detail="S3 bucket is not configured")
    client = boto3.client("s3", region_name=utils.bedrock_region)
    try:
        obj = client.get_object(Bucket=bucket, Key=s3_key)
    except ClientError as exc:
        code = (exc.response.get("Error") or {}).get("Code", "")
        if code in {"404", "NoSuchKey", "NotFound"}:
            raise HTTPException(status_code=404, detail=f"Artifact not found: {s3_key}") from exc
        logger.exception("S3 get_object failed for %s", s3_key)
        raise HTTPException(status_code=502, detail="Failed to read artifact from S3") from exc

    body = obj["Body"]
    if max_bytes is None:
        return body.read()
    data = body.read(max_bytes + 1)
    if len(data) > max_bytes:
        raise HTTPException(
            status_code=413,
            detail=f"Artifact too large to preview (max {max_bytes} bytes)",
        )
    return data


def _ext_of(name: str) -> str:
    return os.path.splitext((name or "").lower())[1]


def _decode_text(data: bytes) -> str:
    for encoding in ("utf-8-sig", "utf-8", "cp949", "euc-kr"):
        try:
            return data.decode(encoding)
        except UnicodeDecodeError:
            continue
    return data.decode("utf-8", errors="replace")


def _content_disposition(file_name: str, *, disposition: str = "attachment") -> str:
    """Build latin-1-safe Content-Disposition (RFC 5987 filename*)."""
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


def _topbar_actions(user_id: str, file_path: str, s3_key: str) -> str:
    rest = _normalize_artifact_rest(file_path, user_id)
    encoded_rest = quote(rest, safe="/")
    download_href = f"/api/artifacts/download/{encoded_rest}"
    actions: list[str] = [
        f'<a class="action" href="{html.escape(download_href, quote=True)}">Download</a>',
    ]
    raw_url = utils.generate_artifact_presigned_get(s3_key, os.path.basename(s3_key))
    if raw_url:
        actions.append(
            f'<a class="action" href="{html.escape(raw_url, quote=True)}" '
            f'target="_blank" rel="noopener noreferrer">Raw</a>'
        )
    return "".join(actions)


@router.get("/view/{file_path:path}")
def view_artifact(file_path: str, request: Request):
    """Render an artifact markdown/json/csv file as HTML (new browser tab)."""
    user_id = require_user_id(request)
    s3_key, file_name = _s3_key_for_user_artifact(user_id, file_path)
    ext = _ext_of(file_name)
    if ext not in _VIEWER_EXTENSIONS:
        raise HTTPException(
            status_code=400,
            detail="Viewer supports .md / .markdown / .json / .csv only",
        )

    data = _read_s3_bytes(s3_key, max_bytes=_TEXT_VIEWER_MAX_BYTES)
    text = _decode_text(data)

    actions = _topbar_actions(user_id, file_path, s3_key)
    if ext in _JSON_EXTENSIONS:
        page = build_json_viewer_page(file_name, text, topbar_right_html=actions)
    elif ext in _CSV_EXTENSIONS:
        page = build_csv_viewer_page(file_name, text, topbar_right_html=actions)
    else:
        page = build_markdown_viewer_page(file_name, text, topbar_right_html=actions)
    return HTMLResponse(
        content=page, media_type="text/html; charset=utf-8", headers=VIEWER_HEADERS
    )


@router.get("/download/{file_path:path}")
def download_artifact(file_path: str, request: Request):
    """Redirect to a fresh presigned GET for the caller's artifact."""
    user_id = require_user_id(request)
    s3_key, file_name = _s3_key_for_user_artifact(user_id, file_path)
    url = utils.generate_artifact_presigned_get(s3_key, file_name)
    if not url:
        raise HTTPException(status_code=502, detail="Failed to create download URL")
    return RedirectResponse(url=url, status_code=302, headers={"Cache-Control": "no-store"})


@router.get("/media/{file_path:path}")
def media_artifact(file_path: str, request: Request):
    """Serve an artifact image inline for chat <img> (session auth, not CloudFront)."""
    user_id = require_user_id(request)
    s3_key, file_name = _s3_key_for_user_artifact(user_id, file_path)
    ext = _ext_of(file_name)
    media_type = _IMAGE_MEDIA_TYPES.get(ext)
    if not media_type:
        raise HTTPException(
            status_code=400,
            detail="Media endpoint supports .png / .jpg / .jpeg / .gif / .webp only",
        )
    data = _read_s3_bytes(s3_key)
    headers = {
        "Content-Disposition": _content_disposition(file_name, disposition="inline"),
        "Cache-Control": "private, max-age=300",
    }
    return Response(content=data, media_type=media_type, headers=headers)
