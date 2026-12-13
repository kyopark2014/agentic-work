"""Publish / pull Knowledge Wiki trees to/from S3.

Layout mirrors local storage::

    s3://{bucket}/{user_segment}/documents/knowledge-wiki/<wiki pages>
"""

from __future__ import annotations

import logging
import mimetypes
from pathlib import Path
from typing import Any

from knowledge_wiki.backend import get_backend
from knowledge_wiki.paths import (
    DOCUMENTS_MARKDOWN_PATH,
    DOCUMENTS_VAULT_PATH,
    ROOT_NAME,
    documents_markdown_dir,
    documents_vault_dir,
    ensure_layout,
    get_user_wiki_dir,
)

logger = logging.getLogger("knowledge_wiki.s3_sync")



def _content_type(path: Path) -> str:
    guessed, _ = mimetypes.guess_type(path.name)
    if guessed:
        return guessed
    suffix = path.suffix.lower()
    if suffix in {".md", ".markdown"}:
        return "text/markdown; charset=utf-8"
    if suffix == ".json":
        return "application/json"
    return "application/octet-stream"


def _prefix(user_id: str | None) -> str:
    backend = get_backend()
    segment = backend.user_segment(user_id) or "default"
    return f"{segment}/{ROOT_NAME}/"


def publish_user_wiki_to_s3(user_id: str | None) -> dict[str, Any]:
    """Upload the local ``documents/knowledge-wiki/`` tree (wiki pages) to S3."""
    backend = get_backend()
    bucket = (backend.s3_bucket() or "").strip()
    if not bucket:
        logger.info("s3_bucket not configured; skip publish for %s", user_id)
        return {"ok": False, "skipped": True, "reason": "no_bucket", "uploaded": 0}

    root = get_user_wiki_dir(user_id)
    if not root.is_dir():
        return {"ok": False, "skipped": True, "reason": "no_local_wiki", "uploaded": 0}

    prefix = _prefix(user_id)
    uploaded = 0
    errors: list[str] = []
    for path in sorted(root.rglob("*")):
        if not path.is_file() or any(part.startswith(".") for part in path.relative_to(root).parts):
            continue
        rel = path.relative_to(root).as_posix()
        key = f"{prefix}{rel}"
        try:
            result = backend.s3_put(
                key=key,
                body=path.read_bytes(),
                content_type=_content_type(path),
                inline_pdf=path.suffix.lower() == ".pdf",
            )
            if result:
                uploaded += 1
            else:
                errors.append(key)
        except Exception as exc:
            logger.warning("publish failed %s: %s", key, exc)
            errors.append(f"{key}: {exc}")

    ok = uploaded > 0 and not errors
    logger.info(
        "publish_user_wiki_to_s3 user=%s bucket=%s uploaded=%s errors=%s",
        user_id,
        bucket,
        uploaded,
        len(errors),
    )
    return {
        "ok": ok or (uploaded > 0 and len(errors) == 0),
        "bucket": bucket,
        "prefix": prefix,
        "uploaded": uploaded,
        "errors": errors[:20],
    }


def pull_documents_markdown_from_s3(
    user_id: str | None,
    *,
    s3_client: Any = None,
    bucket: str | None = None,
    region: str | None = None,
) -> dict[str, Any]:
    """Fetch ``{user}/documents/markdown/*.md`` (Documents OCR output) into the local cache.

    Only newer-or-missing files are downloaded. Sidecars and non-markdown are skipped.
    """
    import boto3

    backend = get_backend()
    bucket_name = (bucket or backend.s3_bucket() or "").strip()
    if not bucket_name:
        return {"ok": False, "skipped": True, "reason": "no_bucket", "downloaded": 0}
    client = s3_client or boto3.client(
        "s3", region_name=region or backend.bedrock_region()
    )
    segment = backend.user_segment(user_id) or "default"
    prefix = f"{segment}/{DOCUMENTS_MARKDOWN_PATH}/"
    dest_dir = documents_markdown_dir(user_id)
    dest_dir.mkdir(parents=True, exist_ok=True)

    downloaded = 0
    total = 0
    for page in client.get_paginator("list_objects_v2").paginate(
        Bucket=bucket_name, Prefix=prefix
    ):
        for obj in page.get("Contents") or []:
            key = obj.get("Key") or ""
            rel = key[len(prefix):]
            if not rel or "/" in rel or ".." in rel or not rel.lower().endswith(".md"):
                continue
            total += 1
            dest = dest_dir / rel
            last = obj.get("LastModified")
            try:
                if dest.is_file() and last is not None and dest.stat().st_mtime >= last.timestamp():
                    continue
            except OSError:
                pass
            client.download_file(bucket_name, key, str(dest))
            downloaded += 1
    logger.info(
        "pull_documents_markdown user=%s prefix=%s files=%s downloaded=%s",
        user_id, prefix, total, downloaded,
    )
    return {"ok": True, "prefix": prefix, "files": total, "downloaded": downloaded}


def pull_documents_vault_from_s3(
    user_id: str | None,
    *,
    s3_client: Any = None,
    bucket: str | None = None,
    region: str | None = None,
) -> dict[str, Any]:
    """Fetch ``{user}/documents/vault/**/*.md`` (Note Sync mirror) into the local cache.

    Nested paths are preserved. Only newer-or-missing files are downloaded.
    """
    import boto3

    backend = get_backend()
    bucket_name = (bucket or backend.s3_bucket() or "").strip()
    if not bucket_name:
        return {"ok": False, "skipped": True, "reason": "no_bucket", "downloaded": 0}
    client = s3_client or boto3.client(
        "s3", region_name=region or backend.bedrock_region()
    )
    segment = backend.user_segment(user_id) or "default"
    prefix = f"{segment}/{DOCUMENTS_VAULT_PATH}/"
    dest_dir = documents_vault_dir(user_id)
    dest_dir.mkdir(parents=True, exist_ok=True)

    downloaded = 0
    total = 0
    for page in client.get_paginator("list_objects_v2").paginate(
        Bucket=bucket_name, Prefix=prefix
    ):
        for obj in page.get("Contents") or []:
            key = obj.get("Key") or ""
            rel = key[len(prefix) :]
            if (
                not rel
                or ".." in rel.split("/")
                or not rel.lower().endswith(".md")
                or any(part.startswith(".") for part in Path(rel).parts)
            ):
                continue
            total += 1
            dest = dest_dir / rel
            last = obj.get("LastModified")
            try:
                if (
                    dest.is_file()
                    and last is not None
                    and dest.stat().st_mtime >= last.timestamp()
                ):
                    continue
            except OSError:
                pass
            dest.parent.mkdir(parents=True, exist_ok=True)
            client.download_file(bucket_name, key, str(dest))
            downloaded += 1
    logger.info(
        "pull_documents_vault user=%s prefix=%s files=%s downloaded=%s",
        user_id,
        prefix,
        total,
        downloaded,
    )
    return {"ok": True, "prefix": prefix, "files": total, "downloaded": downloaded}


def pull_user_wiki_from_s3(
    user_id: str | None,
    *,
    s3_client: Any = None,
    bucket: str | None = None,
    region: str | None = None,
    only_newer: bool = False,
) -> dict[str, Any]:
    """Download S3 ``{user}/documents/knowledge-wiki/`` into the local wiki dir.

    With ``only_newer`` an object is fetched only when it is missing locally or
    newer in S3 than the local copy, so local edits are never clobbered.
    """
    import boto3

    backend = get_backend()
    bucket_name = (bucket or backend.s3_bucket() or "").strip()
    if not bucket_name:
        raise RuntimeError("S3_BUCKET / s3_bucket is not configured")

    client = s3_client or boto3.client(
        "s3", region_name=region or backend.bedrock_region()
    )
    prefix = _prefix(user_id)
    ensure_layout(user_id)
    root = get_user_wiki_dir(user_id)

    downloaded = 0
    paginator = client.get_paginator("list_objects_v2")
    for page in paginator.paginate(Bucket=bucket_name, Prefix=prefix):
        for obj in page.get("Contents") or []:
            key = obj.get("Key") or ""
            if not key or key.endswith("/"):
                continue
            rel = key[len(prefix) :]
            if not rel or ".." in rel.split("/"):
                continue
            dest = root / rel
            if only_newer and dest.is_file():
                last = obj.get("LastModified")
                try:
                    if last is not None and dest.stat().st_mtime >= last.timestamp():
                        continue
                except OSError:
                    pass
            dest.parent.mkdir(parents=True, exist_ok=True)
            client.download_file(bucket_name, key, str(dest))
            downloaded += 1

    logger.info(
        "pull_user_wiki_from_s3 user=%s bucket=%s prefix=%s downloaded=%s",
        user_id,
        bucket_name,
        prefix,
        downloaded,
    )
    return {
        "ok": True,
        "bucket": bucket_name,
        "prefix": prefix,
        "downloaded": downloaded,
        "wiki_dir": str(root),
    }
