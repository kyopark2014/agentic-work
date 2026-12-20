"""One-way mirror: ob-note vault S3 → ``{user}/documents/vault/``.

Vault notes are already markdown. Sync pulls ``*.md`` / ``*.markdown`` only,
skips ``.vault/`` and binaries, and prunes local orphans after a full remote
listing succeeds (delete / rename / move in vault → local cleanup).
"""

from __future__ import annotations

import logging
import os
import threading
import time
import unicodedata
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Callable

import boto3
from botocore.exceptions import BotoCoreError, ClientError

from application import utils

logger = logging.getLogger("vault_note_sync")

VAULT_SUBDIR = "vault"
_MD_SUFFIXES = (".md", ".markdown")
ProgressCb = Callable[[str, dict[str, Any] | None], None]

# Probe cache: avoid S3 round-trips on every Documents modal open.
_ACCESS_TTL_SEC = 60.0
_access_lock = threading.Lock()
_access_cache: dict[str, tuple[float, bool, str | None]] = {}


def _nfc(value: str) -> str:
    """Normalize path segments so macOS NFD and S3 NFC keys compare equal."""
    return unicodedata.normalize("NFC", value or "")


def documents_vault_dir(user_id: str | None) -> Path:
    """Local mirror root: ``{user}/documents/vault``."""
    segment = utils.sanitize_user_path_segment(user_id) or "default"
    root = Path(utils.SESSION_STORAGE_DIR) / segment / "documents" / VAULT_SUBDIR
    root.mkdir(parents=True, exist_ok=True)
    return root


def resolve_ob_note_vault_location(
    user_id: str | None,
) -> tuple[str, str] | None:
    """Return ``(bucket, prefix)`` or ``None`` when bucket is not configured."""
    cfg = utils.load_config() or {}
    bucket = str(cfg.get("ob_note_s3_bucket") or "").strip()
    if not bucket:
        account = str(cfg.get("accountId") or cfg.get("account_id") or "").strip()
        region = str(
            cfg.get("region") or os.environ.get("AWS_REGION") or "us-west-2"
        ).strip()
        if account:
            bucket = f"storage-for-ob-note-{account}-{region}"
    if not bucket:
        return None
    # The ob-note service owns this bucket and still keys vaults by the email
    # local-part; keep that rule here until its vaults are migrated, otherwise
    # Note Sync would look under an empty full-email prefix.
    segment = utils.sanitize_user_path_segment(user_id) or "default"
    segment = segment.split("@", 1)[0].strip() or "default"
    prefix = f"{segment}/vault/"
    return bucket, prefix


def ob_note_vault_location(user_id: str | None) -> tuple[str, str]:
    """Return ``(bucket, prefix)`` for this user's ob-note vault.

    Prefix is always ``{local-part}/vault/`` so multi-user Note Sync does not
    depend on the demo KB prefix in ``ob_note_s3_prefix``.
    """
    loc = resolve_ob_note_vault_location(user_id)
    if not loc:
        raise RuntimeError(
            "ob_note_s3_bucket is not configured (application/config.json)"
        )
    return loc


def _s3_region() -> str:
    cfg = utils.load_config() or {}
    return str(
        cfg.get("region")
        or cfg.get("bedrock_region")
        or os.environ.get("AWS_REGION")
        or "us-west-2"
    ).strip()


def probe_ob_note_vault_access(
    user_id: str | None,
    *,
    force: bool = False,
    s3_client: Any = None,
) -> dict[str, Any]:
    """Lightweight check that ListBucket on the user's vault prefix works.

    Result is cached briefly so Documents UI can poll config without hammering S3.
    """
    loc = resolve_ob_note_vault_location(user_id)
    if not loc:
        return {
            "ok": False,
            "enabled": False,
            "reason": "ob_note_s3_bucket_not_configured",
            "bucket": None,
            "prefix": None,
        }
    bucket, prefix = loc
    cache_key = f"{bucket}|{prefix}"
    now = time.monotonic()
    with _access_lock:
        cached = _access_cache.get(cache_key)
        if (
            not force
            and cached is not None
            and (now - cached[0]) < _ACCESS_TTL_SEC
        ):
            ok, reason = cached[1], cached[2]
            return {
                "ok": ok,
                "enabled": ok,
                "reason": reason,
                "bucket": bucket,
                "prefix": prefix,
                "cached": True,
            }

    client = s3_client or boto3.client("s3", region_name=_s3_region())
    ok = False
    reason: str | None = None
    try:
        client.list_objects_v2(Bucket=bucket, Prefix=prefix, MaxKeys=1)
        ok = True
    except ClientError as exc:
        code = str((exc.response or {}).get("Error", {}).get("Code") or "")
        reason = code or "ClientError"
        logger.info(
            "ob-note vault inaccessible bucket=%s prefix=%s code=%s",
            bucket,
            prefix,
            reason,
        )
    except (BotoCoreError, OSError) as exc:
        reason = type(exc).__name__
        logger.info(
            "ob-note vault probe failed bucket=%s prefix=%s err=%s",
            bucket,
            prefix,
            exc,
        )

    with _access_lock:
        _access_cache[cache_key] = (time.monotonic(), ok, reason)
    return {
        "ok": ok,
        "enabled": ok,
        "reason": reason,
        "bucket": bucket,
        "prefix": prefix,
        "cached": False,
    }


def is_ob_note_vault_accessible(user_id: str | None, *, force: bool = False) -> bool:
    """True when Note Sync can list the user's ob-note vault prefix."""
    return bool(probe_ob_note_vault_access(user_id, force=force).get("enabled"))


def _is_vault_markdown_key(rel: str) -> bool:
    if not rel or rel.endswith("/"):
        return False
    parts = Path(rel).parts
    if any(p == ".vault" or p.startswith(".") for p in parts[:-1]):
        return False
    name = parts[-1]
    if name.startswith("."):
        return False
    lower = name.lower()
    return lower.endswith(_MD_SUFFIXES)


def _safe_rel_path(rel: str) -> Path | None:
    """Reject path traversal; return a relative Path under the vault root."""
    cleaned = _nfc(rel.replace("\\", "/").lstrip("/"))
    if not cleaned or ".." in cleaned.split("/"):
        return None
    path = Path(cleaned)
    if path.is_absolute():
        return None
    return path


def _list_remote_markdown(
    client: Any,
    bucket: str,
    prefix: str,
) -> dict[str, dict[str, Any]]:
    """Map vault-relative path → {etag, last_modified, size, key}."""
    remote: dict[str, dict[str, Any]] = {}
    paginator = client.get_paginator("list_objects_v2")
    for page in paginator.paginate(Bucket=bucket, Prefix=prefix):
        for obj in page.get("Contents") or []:
            key = str(obj.get("Key") or "")
            if not key.startswith(prefix):
                continue
            rel = key[len(prefix) :]
            if not _is_vault_markdown_key(rel):
                continue
            safe = _safe_rel_path(rel)
            if safe is None:
                continue
            rel_posix = safe.as_posix()
            last = obj.get("LastModified")
            remote[rel_posix] = {
                "key": key,
                "etag": str(obj.get("ETag") or "").strip('"'),
                "last_modified": last,
                "size": int(obj.get("Size") or 0),
            }
    return remote


def _local_markdown_rels(dest_root: Path) -> set[str]:
    rels: set[str] = set()
    if not dest_root.is_dir():
        return rels
    for path in dest_root.rglob("*"):
        if not path.is_file():
            continue
        try:
            rel = _nfc(path.relative_to(dest_root).as_posix())
        except ValueError:
            continue
        if _is_vault_markdown_key(rel):
            rels.add(rel)
    return rels


def _needs_download(dest: Path, meta: dict[str, Any]) -> bool:
    if not dest.is_file():
        return True
    last = meta.get("last_modified")
    if last is None:
        return True
    try:
        mtime = dest.stat().st_mtime
    except OSError:
        return True
    # S3 LastModified is timezone-aware; compare as UTC epoch seconds.
    if isinstance(last, datetime):
        remote_ts = last.timestamp()
    else:
        return True
    # Re-download when remote is strictly newer (1s skew tolerance).
    return remote_ts > (mtime + 1.0)


def pull_vault_notes_to_documents(
    user_id: str | None,
    *,
    progress: ProgressCb | None = None,
    s3_client: Any = None,
) -> dict[str, Any]:
    """Mirror ob-note vault markdown into ``documents/vault`` (pull + prune).

    Prune only runs after a complete remote listing so a partial list failure
    cannot wipe the local mirror.
    """
    def _emit(message: str, extra: dict[str, Any] | None = None) -> None:
        if progress:
            progress(message, extra)

    bucket, prefix = ob_note_vault_location(user_id)
    dest_root = documents_vault_dir(user_id)
    cfg = utils.load_config() or {}
    region = str(
        cfg.get("region")
        or cfg.get("bedrock_region")
        or os.environ.get("AWS_REGION")
        or "us-west-2"
    ).strip()
    client = s3_client or boto3.client("s3", region_name=region)

    _emit(
        f"ob-note vault 목록을 읽는 중… (s3://{bucket}/{prefix})",
        {"pct": 5},
    )
    try:
        remote = _list_remote_markdown(client, bucket, prefix)
    except ClientError as exc:
        logger.exception("vault list failed bucket=%s prefix=%s", bucket, prefix)
        raise RuntimeError(
            f"ob-note vault 목록을 가져오지 못했습니다: {exc}"
        ) from exc

    remote_rels = set(remote.keys())
    total = len(remote_rels)
    _emit(f"원격 노트 {total}개 확인. 변경분 동기화 중…", {"file_n": total, "pct": 10})

    downloaded = 0
    skipped = 0
    errors: list[str] = []
    for i, rel in enumerate(sorted(remote_rels), start=1):
        meta = remote[rel]
        dest = dest_root / rel
        if not _needs_download(dest, meta):
            skipped += 1
            continue
        try:
            dest.parent.mkdir(parents=True, exist_ok=True)
            client.download_file(bucket, meta["key"], str(dest))
            last = meta.get("last_modified")
            if isinstance(last, datetime):
                ts = last.timestamp()
                os.utime(dest, (ts, ts))
            downloaded += 1
        except Exception as exc:
            logger.warning("vault download failed %s: %s", meta.get("key"), exc)
            errors.append(f"{rel}: {exc}")
        pct = 10 + int(70 * i / max(total, 1))
        if i == 1 or i == total or i % 25 == 0:
            _emit(
                f"노트 다운로드 {i}/{total}… (+{downloaded})",
                {
                    "file": rel,
                    "file_i": i,
                    "file_n": total,
                    "pct": pct,
                },
            )

    # Prune only when listing succeeded (we are here) — never on list failure.
    local_rels = _local_markdown_rels(dest_root)
    orphans = sorted(local_rels - remote_rels)
    deleted = 0
    for rel in orphans:
        path = dest_root / rel
        try:
            path.unlink(missing_ok=True)
            deleted += 1
            # Best-effort: remove empty parent dirs under vault root.
            parent = path.parent
            while parent != dest_root and parent.is_dir():
                try:
                    parent.rmdir()
                except OSError:
                    break
                parent = parent.parent
        except OSError as exc:
            logger.warning("vault prune failed %s: %s", path, exc)
            errors.append(f"prune {rel}: {exc}")

    _emit(
        f"Note Sync 완료: 다운로드 {downloaded}, 유지 {skipped}, 삭제 {deleted}"
        + (f", 오류 {len(errors)}" if errors else ""),
        {
            "file_i": total,
            "file_n": total,
            "pct": 100,
        },
    )

    unchanged = downloaded == 0 and deleted == 0 and not errors
    result = {
        "ok": not errors,
        "unchanged": unchanged,
        "bucket": bucket,
        "prefix": prefix,
        "vault_dir": str(dest_root),
        "remote_files": total,
        "downloaded": downloaded,
        "skipped": skipped,
        "deleted": deleted,
        "errors": errors[:20],
        "finished_at": datetime.now(timezone.utc).isoformat(),
    }
    logger.info(
        "pull_vault_notes user=%s bucket=%s prefix=%s remote=%s down=%s del=%s err=%s",
        user_id,
        bucket,
        prefix,
        total,
        downloaded,
        deleted,
        len(errors),
    )
    return result
