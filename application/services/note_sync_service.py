"""Documents Note Sync — background job for ob-note vault → documents/vault."""

from __future__ import annotations

import logging
import threading
from datetime import datetime, timezone
from typing import Any

from application.services import vault_note_sync

logger = logging.getLogger("note_sync_service")

_lock = threading.Lock()
_running: set[str] = set()
_states: dict[str, dict[str, Any]] = {}


def _user_key(user_id: str | None) -> str:
    return (user_id or "").strip() or "default"


def _now_iso() -> str:
    return datetime.now(timezone.utc).isoformat()


def _default_state(user_id: str) -> dict[str, Any]:
    return {
        "user_id": user_id,
        "status": "idle",
        "message": None,
        "error": None,
        "last_success_at": None,
        "started_at": None,
        "finished_at": None,
        "progress": {
            "file": None,
            "file_i": None,
            "file_n": None,
            "page": None,
            "page_n": None,
            "pct": None,
            "aggregated": False,
        },
        "stats": None,
    }


def _get_state(user_id: str) -> dict[str, Any]:
    key = _user_key(user_id)
    with _lock:
        state = _states.get(key)
        if state is None:
            state = _default_state(user_id)
            _states[key] = state
        return dict(state)


def _update_state(user_id: str, **updates: Any) -> dict[str, Any]:
    key = _user_key(user_id)
    with _lock:
        state = _states.get(key)
        if state is None:
            state = _default_state(user_id)
            _states[key] = state
        progress = updates.pop("progress", None)
        state.update(updates)
        if progress is not None and isinstance(progress, dict):
            merged = dict(state.get("progress") or {})
            merged.update(progress)
            state["progress"] = merged
        return dict(state)


def get_note_sync_status(user_id: str) -> dict[str, Any]:
    return _get_state(user_id)


def start_note_sync(user_id: str) -> dict[str, Any]:
    """Enqueue vault → documents/vault mirror unless already running."""
    if not vault_note_sync.is_ob_note_vault_accessible(user_id, force=True):
        raise RuntimeError(
            "Note Sync를 사용할 수 없습니다. ob-note vault S3에 접근할 수 없습니다."
        )
    key = _user_key(user_id)
    with _lock:
        if key in _running:
            return _get_state(user_id)
        _running.add(key)

    _update_state(
        user_id,
        status="queued",
        message="Note Sync 대기 중…",
        error=None,
        started_at=_now_iso(),
        finished_at=None,
        stats=None,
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
        target=_run_note_sync,
        kwargs={"user_id": user_id},
        name=f"note-sync-{key}",
        daemon=True,
    ).start()
    return get_note_sync_status(user_id)


def _run_note_sync(*, user_id: str) -> None:
    key = _user_key(user_id)
    _update_state(
        user_id,
        status="running",
        message="ob-note vault를 documents/vault로 가져오는 중…",
    )

    def on_progress(message: str, extra: dict[str, Any] | None) -> None:
        prog: dict[str, Any] = {}
        if extra:
            for k in ("file", "file_i", "file_n", "pct"):
                if k in extra:
                    prog[k] = extra[k]
        _update_state(user_id, message=message[:240], progress=prog or None)

    try:
        result = vault_note_sync.pull_vault_notes_to_documents(
            user_id,
            progress=on_progress,
        )
        errors = result.get("errors") or []
        if errors and not result.get("ok"):
            raise RuntimeError(
                f"Note Sync 일부 실패 ({len(errors)}): {errors[0]}"
            )
        unchanged = bool(result.get("unchanged"))
        msg = (
            f"변경 없음 (원격 {result.get('remote_files', 0)}개)."
            if unchanged
            else (
                f"Note Sync 완료: 다운로드 {result.get('downloaded', 0)}, "
                f"삭제 {result.get('deleted', 0)} "
                f"(원격 {result.get('remote_files', 0)}개)."
            )
        )
        _update_state(
            user_id,
            status="unchanged" if unchanged else "ready",
            message=msg,
            error=None,
            finished_at=_now_iso(),
            last_success_at=_now_iso(),
            stats={
                "remote_files": result.get("remote_files"),
                "downloaded": result.get("downloaded"),
                "skipped": result.get("skipped"),
                "deleted": result.get("deleted"),
                "bucket": result.get("bucket"),
                "prefix": result.get("prefix"),
                "vault_dir": result.get("vault_dir"),
            },
            progress={
                "file": None,
                "file_i": result.get("remote_files"),
                "file_n": result.get("remote_files"),
                "pct": 100,
            },
        )
        logger.info("Note Sync finished user=%s unchanged=%s", user_id, unchanged)
    except Exception as exc:
        logger.exception("Note Sync failed user=%s", user_id)
        _update_state(
            user_id,
            status="error",
            error=str(exc),
            message=str(exc)[:500],
            finished_at=_now_iso(),
        )
    finally:
        with _lock:
            _running.discard(key)
