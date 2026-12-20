"""Durable LangGraph checkpoints in S3 (no shared filesystem mount).

The working SQLite DB lives on local disk (``/tmp``). After each request a pruned
copy is uploaded as one object per session::

    checkpoints/{runtime_session_id}/langgraph_checkpoints.sqlite

On a cold start (no local DB) it is downloaded again. Nothing is read from or
written to a shared mount, so one tenant's agent code cannot reach another
session's checkpoint through the filesystem.

Only the newest checkpoint per (thread, namespace) is kept in the uploaded copy:
the app never rewinds to older checkpoints, and history is what made these files
grow to hundreds of MB.
"""

from __future__ import annotations

import logging
import hashlib
import os
import re
import shutil
import sqlite3
import tempfile
from typing import Any

logger = logging.getLogger("checkpoint_s3")

KEY_PREFIX = "checkpoints"
DB_NAME = "langgraph_checkpoints.sqlite"
_SESSION_ID_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9_.-]{0,127}$")
# S3 PutObject limit is 5 GiB; stay far below it and refuse absurd uploads.
MAX_UPLOAD_BYTES = 512 * 1024 * 1024


_UNBOUND_USERS = {"", "agent", "default"}


def user_segment(user_id: str | None) -> str | None:
    """Opaque, path-safe segment for a user (None when no real user is bound)."""
    uid = (user_id or "").strip()
    if uid.lower() in _UNBOUND_USERS:
        return None
    return hashlib.sha256(uid.encode("utf-8")).hexdigest()[:32]


def s3_key(session_id: str, user_id: str | None = None) -> str | None:
    """Object key ``checkpoints/{user}/{session}/...`` bound to the owner.

    None when the session id is not a safe single segment or no user is bound,
    so a session id alone never addresses another user's checkpoint.
    """
    sid = (session_id or "").strip()
    if not _SESSION_ID_RE.match(sid) or ".." in sid:
        return None
    user = user_segment(user_id)
    if not user:
        return None
    return f"{KEY_PREFIX}/{user}/{sid}/{DB_NAME}"


def _client(region: str | None):
    import boto3

    return boto3.client("s3", region_name=region or "us-west-2")


def db_ready(path: str) -> bool:
    return os.path.isfile(path) and os.path.getsize(path) > 0


def restore(
    session_id: str,
    local_db: str,
    *,
    bucket: str | None,
    region: str | None,
    user_id: str | None = None,
) -> bool:
    """Download the session checkpoint when there is no usable local DB.

    Returns True when ``local_db`` is usable afterwards. A local DB always wins:
    while the microVM lives, ``/tmp`` is newer than anything in S3.
    """
    if db_ready(local_db):
        return True
    key = s3_key(session_id, user_id)
    if not bucket or not key:
        return False
    os.makedirs(os.path.dirname(local_db), exist_ok=True)
    tmp = local_db + ".download"
    try:
        _client(region).download_file(bucket, key, tmp)
    except Exception as exc:  # noqa: BLE001
        code = getattr(exc, "response", {}).get("Error", {}).get("Code", "")
        # Without s3:ListBucket a missing key is reported as 403, not 404.
        if code in {"404", "NoSuchKey", "NotFound", "403", "AccessDenied"}:
            logger.info("No stored checkpoint for session %s (%s)", session_id, code)
        else:
            logger.warning("Checkpoint restore failed for %s: %s", session_id, exc)
        _silent_remove(tmp)
        return False
    if not _is_valid_checkpoint_db(tmp):
        logger.warning("Ignoring invalid stored checkpoint for session %s", session_id)
        _silent_remove(tmp)
        return False
    os.replace(tmp, local_db)
    logger.info(
        "Restored checkpoint for session %s from s3://%s/%s (%d KB)",
        session_id,
        bucket,
        key,
        os.path.getsize(local_db) // 1024,
    )
    return True


def prune_copy(src_db: str, dst_db: str) -> dict[str, Any]:
    """Write a pruned, vacuumed copy of ``src_db`` to ``dst_db``.

    ``src_db`` must already be checkpointed (WAL flushed). The source is only
    read. Keeps the newest checkpoint of every (thread_id, checkpoint_ns) and the
    pending writes that belong to it.
    """
    shutil.copyfile(src_db, dst_db)
    conn = sqlite3.connect(dst_db)
    try:
        before = conn.execute("select count(*) from checkpoints").fetchone()[0]
        conn.execute(
            """
            delete from checkpoints
            where checkpoint_id not in (
                select max(checkpoint_id) from checkpoints
                group by thread_id, checkpoint_ns
            )
            """
        )
        conn.execute(
            """
            delete from writes
            where not exists (
                select 1 from checkpoints c
                where c.thread_id = writes.thread_id
                  and c.checkpoint_ns = writes.checkpoint_ns
                  and c.checkpoint_id = writes.checkpoint_id
            )
            """
        )
        after = conn.execute("select count(*) from checkpoints").fetchone()[0]
        conn.commit()
        conn.execute("vacuum")
    finally:
        conn.close()
    return {
        "rows_before": before,
        "rows_after": after,
        "bytes": os.path.getsize(dst_db),
    }


def upload(
    session_id: str,
    local_db: str,
    *,
    bucket: str | None,
    region: str | None,
    user_id: str | None = None,
) -> bool:
    """Upload a pruned copy of the (already flushed) local DB. Never raises."""
    key = s3_key(session_id, user_id)
    if not bucket or not key or not db_ready(local_db):
        return False
    tmp_dir = tempfile.mkdtemp(prefix="cp-upload-")
    pruned = os.path.join(tmp_dir, DB_NAME)
    try:
        info = prune_copy(local_db, pruned)
        if info["bytes"] > MAX_UPLOAD_BYTES:
            logger.warning(
                "Checkpoint for %s is %d MB after pruning; not uploaded",
                session_id,
                info["bytes"] // (1024 * 1024),
            )
            return False
        _client(region).upload_file(
            pruned,
            bucket,
            key,
            ExtraArgs={"ServerSideEncryption": "AES256"},
        )
        logger.info(
            "Checkpoint uploaded: s3://%s/%s rows %d->%d %d KB",
            bucket,
            key,
            info["rows_before"],
            info["rows_after"],
            info["bytes"] // 1024,
        )
        return True
    except Exception as exc:  # noqa: BLE001
        logger.warning("Checkpoint upload failed for %s: %s", session_id, exc)
        return False
    finally:
        shutil.rmtree(tmp_dir, ignore_errors=True)


def _is_valid_checkpoint_db(path: str) -> bool:
    try:
        conn = sqlite3.connect(f"file:{path}?mode=ro", uri=True)
        try:
            names = {
                r[0] for r in conn.execute("select name from sqlite_master where type='table'")
            }
            return {"checkpoints", "writes"} <= names and conn.execute(
                "pragma quick_check"
            ).fetchone()[0] == "ok"
        finally:
            conn.close()
    except sqlite3.Error:
        return False


def _silent_remove(path: str) -> None:
    try:
        os.remove(path)
    except OSError:
        pass
