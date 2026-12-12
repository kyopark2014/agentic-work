"""LLM Wiki client for the llm-wiki MCP (S3 mirror → local cache → graph query).

The web app's LLM Wiki Sync mirrors ``{user}/documents/llm-wiki/`` to
``s3://{bucket}/{user}/documents/llm-wiki/``
(``application.utils.sync_user_wiki_to_runtime_storage``). The corpus it was built
from is the Documents OCR output ``{user}/documents/markdown/``. This module pulls
the graph plus those markdown sources (for excerpts) into a local cache and runs
the same ``query_user_graph`` traversal as ``POST /api/wiki/query``.

Modes:
  1. ``S3_BUCKET`` / ``LLM_WIKI_S3_BUCKET`` → pull into ``SESSION_STORAGE_DIR``
     cache, then query (AgentCore Runtime).
  2. No bucket → read ``{SESSION_STORAGE_DIR}/{user}/documents/llm-wiki`` directly
     (local run).
"""

from __future__ import annotations

import json
import logging
import os
import sys
import threading
import time
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime
from pathlib import Path
from typing import Any, Dict, List

logger = logging.getLogger("llm-wiki-mcp")

_HERE = Path(__file__).resolve().parent
if str(_HERE) not in sys.path:
    sys.path.insert(0, str(_HERE))

STATUS_NAME = ".wiki_sync_status.json"
MAX_EXCERPTS = 12

# Only what recall_wiki reads: graph + embeddings + converted markdown under
# documents/llm-wiki, and the Documents OCR markdown (documents/markdown/*.md)
# the graph was extracted from (used for source excerpts).
LLM_WIKI_PARTS = ("documents", "llm-wiki")
MARKDOWN_PARTS = ("documents", "markdown")
NOTES_DIR = "notes"  # answers saved by save_to_wiki (documents/llm-wiki/notes)
_MD_EXTS = {".md", ".markdown"}
_MAX_RAW_BYTES = int(os.environ.get("LLM_WIKI_MAX_RAW_BYTES") or 5 * 1024 * 1024)
_PULL_TTL_SEC = float(os.environ.get("LLM_WIKI_S3_PULL_TTL_SEC") or "30")

_pull_lock = threading.Lock()
_pull_cache: dict[str, float] = {}


# ---------------------------------------------------------------------------
# Identity / paths
# ---------------------------------------------------------------------------


def user_segment(user_id: str | None) -> str:
    """Same rule as ``application.utils.sanitize_user_path_segment`` (S3 prefix)."""
    segment = str(user_id or "").strip()
    if "@" in segment:
        segment = segment.split("@", 1)[0].strip()
    segment = segment.replace("/", "_").replace("\\", "_").replace("..", "_")
    return segment


def resolve_actor_id(actor_id: str = "") -> str:
    """Wiki owner. Falls back to LLM_WIKI_DEFAULT_ACTOR_ID only when configured."""
    raw = (actor_id or "").strip() or (
        os.environ.get("LLM_WIKI_DEFAULT_ACTOR_ID") or ""
    ).strip()
    if not user_segment(raw):
        raise ValueError(
            "actor_id is required (login id of the wiki owner, e.g. 'ksdyb')."
        )
    return raw


def s3_bucket_name() -> str | None:
    bucket = (
        os.environ.get("S3_BUCKET") or os.environ.get("LLM_WIKI_S3_BUCKET") or ""
    ).strip()
    return bucket or None


def session_storage_dir() -> str:
    explicit = (os.environ.get("SESSION_STORAGE_DIR") or "").strip()
    if explicit:
        return explicit
    if s3_bucket_name():
        return "/tmp/llm-wiki-session"
    return str(_HERE.parents[1] / "application" / ".session_storage")


def wiki_root(user_id: str) -> Path:
    return Path(session_storage_dir()) / user_segment(user_id) / Path(*LLM_WIKI_PARTS)


def markdown_root(user_id: str) -> Path:
    """Documents OCR markdown: the LLM Wiki corpus (read-only here)."""
    return Path(session_storage_dir()) / user_segment(user_id) / Path(*MARKDOWN_PARTS)


def graph_json_path(user_id: str) -> Path:
    return wiki_root(user_id) / "graphify-out" / "graph.json"


def status_path(user_id: str) -> Path:
    return wiki_root(user_id) / "graphify-out" / STATUS_NAME


def app_config() -> dict[str, Any]:
    """MCP config.json (shipped in the image; ``APP_CONFIG_PATH`` may override)."""
    path = Path(os.environ.get("APP_CONFIG_PATH") or (_HERE / "config.json"))
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
        return data if isinstance(data, dict) else {}
    except (OSError, json.JSONDecodeError):
        return {}


def hybrid_search_enabled() -> bool:
    raw = str(app_config().get("hybrid_graph_search") or "").strip().lower()
    return raw in {"enable", "enabled", "on", "true", "1", "yes"}


# ---------------------------------------------------------------------------
# S3 pull
# ---------------------------------------------------------------------------


def _s3_client():
    import boto3

    return boto3.client("s3", region_name=os.environ.get("AWS_REGION") or "us-west-2")


def _want(rel: str, size: int) -> bool:
    """``rel`` is relative to the user root (``documents/...``)."""
    parts = rel.split("/")
    if parts[:2] == list(LLM_WIKI_PARTS):
        sub = parts[2:]
        if sub and sub[0] == NOTES_DIR:
            return len(sub) > 1 and Path(rel).suffix.lower() in _MD_EXTS
        if not sub or sub[0] != "graphify-out":
            return False
        if len(sub) > 1 and sub[1] == "cache":
            return False
        return not rel.lower().endswith(".html")
    if parts[:2] == list(MARKDOWN_PARTS):
        return (
            len(parts) > 2
            and Path(rel).suffix.lower() in _MD_EXTS
            and 0 <= size <= _MAX_RAW_BYTES
        )
    return False


def _download(client, bucket: str, key: str, dest: Path, mtime: float) -> None:
    dest.parent.mkdir(parents=True, exist_ok=True)
    tmp = dest.with_name(dest.name + ".part")
    client.download_file(bucket, key, str(tmp))
    os.replace(tmp, dest)
    os.utime(dest, (mtime, mtime))


def pull_from_s3(user_id: str, *, client: Any = None, bucket: str | None = None) -> dict:
    """Mirror the graph (``documents/llm-wiki``) and corpus markdown into the cache."""
    bucket_name = (bucket or s3_bucket_name() or "").strip()
    if not bucket_name:
        return {"ok": False, "skipped": True, "reason": "no_bucket"}
    s3 = client or _s3_client()
    seg = user_segment(user_id)
    user_root = Path(session_storage_dir()) / seg
    prefixes = [f"{seg}/{'/'.join(LLM_WIKI_PARTS)}/", f"{seg}/{'/'.join(MARKDOWN_PARTS)}/"]

    wanted: Dict[str, tuple[str, float]] = {}
    for prefix in prefixes:
        for page in s3.get_paginator("list_objects_v2").paginate(
            Bucket=bucket_name, Prefix=prefix
        ):
            for obj in page.get("Contents") or []:
                key = obj.get("Key") or ""
                rel = key[len(f"{seg}/"):]
                if not rel or rel.endswith("/") or ".." in rel.split("/"):
                    continue
                if _want(rel, int(obj.get("Size") or 0)):
                    last = obj.get("LastModified")
                    mtime = last.timestamp() if isinstance(last, datetime) else time.time()
                    wanted[rel] = (key, mtime)

    todo: List[tuple[str, str, Path, float]] = []
    for rel, (key, mtime) in sorted(wanted.items()):
        dest = user_root / rel
        try:
            if dest.is_file() and abs(dest.stat().st_mtime - mtime) < 1.0:
                continue
        except OSError:
            pass
        todo.append((rel, key, dest, mtime))

    # graph.json must land before node_embeddings.json so mtimes keep S3 order.
    def _one(item: tuple[str, str, Path, float]) -> None:
        _rel, key, dest, mtime = item
        _download(s3, bucket_name, key, dest, mtime)

    with ThreadPoolExecutor(max_workers=8) as pool:
        list(pool.map(_one, todo))

    removed = 0
    status_rel = "/".join((*LLM_WIKI_PARTS, "graphify-out", STATUS_NAME))
    for base in (wiki_root(user_id) / "graphify-out", markdown_root(user_id)):
        if not base.is_dir():
            continue
        for path in base.rglob("*"):
            if not path.is_file() or path.name.endswith(".part"):
                continue
            rel = path.relative_to(user_root).as_posix()
            if rel not in wanted and "/graphify-out/cache/" not in f"/{rel}":
                if rel == status_rel:
                    continue  # managed by refresh_status()
                try:
                    path.unlink()
                    removed += 1
                except OSError:
                    pass

    logger.info(
        "pull s3://%s/%s wanted=%d downloaded=%d removed=%d",
        bucket_name, seg, len(wanted), len(todo), removed,
    )
    return {
        "ok": True,
        "bucket": bucket_name,
        "prefixes": prefixes,
        "files": len(wanted),
        "downloaded": len(todo),
        "removed": removed,
    }


def refresh_status(user_id: str, *, client: Any = None) -> None:
    """Always fetch the sync status file so in-progress Sync is noticed at once."""
    bucket = s3_bucket_name()
    if not bucket:
        return
    s3 = client or _s3_client()
    key = f"{user_segment(user_id)}/{'/'.join(LLM_WIKI_PARTS)}/graphify-out/{STATUS_NAME}"
    dest = status_path(user_id)
    try:
        resp = s3.get_object(Bucket=bucket, Key=key)
        body = resp["Body"].read()
    except Exception as exc:  # noqa: BLE001 — NoSuchKey is the normal case
        code = getattr(exc, "response", {}).get("Error", {}).get("Code", "")
        if code not in ("NoSuchKey", "404", "NotFound"):
            logger.warning("status fetch failed %s: %s", key, exc)
        try:
            dest.unlink()
        except OSError:
            pass
        return
    dest.parent.mkdir(parents=True, exist_ok=True)
    dest.write_bytes(body)


def ensure_local(user_id: str) -> dict | None:
    """Refresh the cache (S3 mode) honoring the pull TTL. None in filesystem mode."""
    if not s3_bucket_name():
        return None
    refresh_status(user_id)
    seg = user_segment(user_id)
    with _pull_lock:
        if time.time() - _pull_cache.get(seg, 0.0) < _PULL_TTL_SEC:
            return {"ok": True, "cached": True}
        result = pull_from_s3(user_id)
        _pull_cache[seg] = time.time()
        return result


# ---------------------------------------------------------------------------
# recall_wiki
# ---------------------------------------------------------------------------


def _load_status(user_id: str) -> dict[str, Any] | None:
    path = status_path(user_id)
    if not path.is_file():
        return None
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError):
        return None
    return data if isinstance(data, dict) else None


def blocked_message(user_id: str) -> str | None:
    """User-facing reason ``recall_wiki`` cannot run yet (Sync running/failed/none)."""
    graph_json = graph_json_path(user_id)
    doc = _load_status(user_id)
    if doc:
        st = str(doc.get("status") or "").strip().lower()
        if st in ("queued", "running"):
            msg = str(doc.get("message") or "").strip() or "Wiki 동기화가 진행 중입니다."
            return (
                f"{msg} 완료 후(보통 1–3분) 다시 검색해 주세요. "
                "Settings → Wiki → LLM Wiki → Graph에서 진행 상태를 확인할 수 있습니다."
            )
        if st == "error" and not graph_json.is_file():
            err = str(doc.get("error") or doc.get("message") or "알 수 없는 오류").strip()
            return (
                f"Wiki 동기화에 실패했습니다: {err}. "
                "Settings → Wiki → LLM Wiki → Sync를 다시 실행하세요."
            )
    if not graph_json.is_file():
        return (
            "Wiki 그래프가 아직 없습니다. Settings → Wiki → LLM Wiki → Sync를 실행한 뒤 "
            "동기화가 완료되면 다시 검색하세요."
        )
    return None


def error_result(message: str) -> Dict[str, Any]:
    return {"status": "error", "content": [{"text": message}]}


def extract_contents(result: dict[str, Any]) -> List[Any]:
    """Flatten ``query_user_graph`` output into citable excerpt items.

    Topic labels/relations are omitted (tokens without source text); related
    entity names stay on each excerpt as ``related_topics``.
    """
    contents: List[Any] = []
    if result.get("message") and not result.get("nodes") and not result.get("sources"):
        logger.info("wiki empty: %s", result.get("message"))
        return contents

    for source in result.get("sources") or []:
        if not source.get("readable", True):
            logger.info(
                "wiki source unreadable: %s (%s)",
                source.get("name") or source.get("path"),
                source.get("error"),
            )
            continue
        name = source.get("name") or Path(str(source.get("path") or "")).name or "unknown"
        labels = [str(lb) for lb in (source.get("matched_labels") or []) if lb][:8]
        for excerpt in source.get("excerpts") or []:
            text = str(excerpt).strip()
            if not text:
                continue
            item: Dict[str, Any] = {"type": "excerpt", "source": name, "text": text}
            if labels:
                item["related_topics"] = labels
            contents.append(item)
            if len(contents) >= MAX_EXCERPTS:
                return contents
    return contents


def recall(
    question: str,
    *,
    actor_id: str = "",
    mode: str = "bfs",
    budget: int = 2000,
) -> Dict[str, Any]:
    """Search the user's Wiki Graph; same semantics as ``POST /api/wiki/query``."""
    try:
        uid = resolve_actor_id(actor_id)
    except ValueError as exc:
        return error_result(str(exc))

    question = (question or "").strip()
    if not question:
        return error_result("question is required")

    try:
        ensure_local(uid)
    except Exception as exc:  # noqa: BLE001
        logger.exception("wiki cache refresh failed")
        return error_result(f"Wiki 저장소를 읽지 못했습니다: {exc}")

    blocked = blocked_message(uid)
    if blocked:
        return error_result(blocked)

    try:
        from graph_query import query_user_graph
    except ImportError as exc:
        logger.error("graph_query import failed: %s", exc)
        return error_result(f"Wiki search unavailable: {exc}")

    root = wiki_root(uid)
    allowed = [
        root,
        root / "graphify-out",
        root / "graphify-out" / "converted",
        markdown_root(uid),
    ]
    logger.info(
        "recall_wiki user=%s question=%r mode=%s budget=%s",
        user_segment(uid), question, mode, budget,
    )
    try:
        result = query_user_graph(
            graph_json_path(uid),
            question,
            mode=mode or "bfs",
            budget=int(budget or 2000),
            allowed_roots=allowed,
            use_embeddings=hybrid_search_enabled(),
        )
    except (ValueError, FileNotFoundError) as exc:
        return error_result(str(exc))
    except Exception as exc:  # noqa: BLE001
        logger.exception("wiki search failed")
        return error_result(f"query failed: {exc}")

    contents = extract_contents(result)
    if contents:
        return {"text": contents}

    if result.get("message"):
        return error_result(str(result["message"]))

    unreadable = [s for s in (result.get("sources") or []) if not s.get("readable", True)]
    if unreadable or result.get("nodes"):
        names = [str(s.get("name") or s.get("path") or "?") for s in unreadable[:3]]
        detail = f" ({', '.join(names)})" if names else ""
        return error_result(
            "Wiki 그래프 노드는 찾았지만 소스 본문을 읽을 수 없습니다"
            f"{detail}. Settings → Wiki → LLM Wiki → Sync를 다시 실행해 "
            "Runtime 저장소로 미러링된 뒤 재시도하세요."
        )
    return {"text": []}


# ---------------------------------------------------------------------------
# save_to_wiki: file good answers back into the wiki (auto-approved)
# ---------------------------------------------------------------------------

_MIN_NOTE_CHARS = int(os.environ.get("LLM_WIKI_NOTE_MIN_CHARS") or "200")
_MAX_NOTE_CHARS = 20000
_NEGATIVE_MARKERS = (
    "찾지 못", "찾을 수 없", "정보가 없", "알 수 없", "그래프가 아직 없",
    "no relevant", "not found", "could not find", "no information",
)


def _note_rejection(question: str, answer: str, sources: List[str]) -> str | None:
    """Auto-approval gate. Returns a reason when the answer must not be saved."""
    if not question:
        return "question is required"
    if len(answer) < _MIN_NOTE_CHARS:
        return f"답변이 너무 짧아 저장하지 않았습니다 (최소 {_MIN_NOTE_CHARS}자)"
    if not sources:
        return "근거 source가 없어 저장하지 않았습니다 (recall_wiki 발췌의 source를 넘겨 주세요)"
    head = answer[:300].lower()
    if any(m in head for m in _NEGATIVE_MARKERS):
        return "근거를 찾지 못한 답변은 저장하지 않았습니다"
    return None


def save_note(
    question: str,
    answer: str,
    *,
    sources: List[str] | None = None,
    actor_id: str = "",
) -> Dict[str, Any]:
    """Save a synthesized answer as ``documents/llm-wiki/notes/<hash>.md``.

    Auto-approved: no user confirmation, but gated by ``_note_rejection``. The
    same question overwrites its previous note. The next LLM Wiki Sync reads the
    notes folder as extra corpus and tags the resulting nodes ``origin=synthesized``.
    """
    import hashlib

    try:
        uid = resolve_actor_id(actor_id)
    except ValueError as exc:
        return error_result(str(exc))

    question = " ".join((question or "").split())
    answer = (answer or "").strip()[:_MAX_NOTE_CHARS]
    srcs = [str(x).strip() for x in (sources or []) if str(x).strip()]
    reason = _note_rejection(question, answer, srcs)
    if reason:
        return {"status": "skipped", "saved": False, "reason": reason}

    digest = hashlib.sha256(question.lower().encode("utf-8")).hexdigest()[:12]
    rel = f"{NOTES_DIR}/{digest}.md"
    body = (
        f"# {question}\n\n"
        "> origin: synthesized — 질문 답변에서 자동 저장된 노트입니다. 원문이 아닙니다.\n"
        f"> saved: {datetime.utcnow().strftime('%Y-%m-%dT%H:%M:%SZ')}\n\n"
        f"{answer}\n\n## 근거 (Sources)\n\n"
        + "\n".join(f"- {x}" for x in srcs)
        + "\n"
    )
    dest = wiki_root(uid) / rel
    dest.parent.mkdir(parents=True, exist_ok=True)
    dest.write_text(body, encoding="utf-8")

    bucket = s3_bucket_name()
    if bucket:
        try:
            key = f"{user_segment(uid)}/{'/'.join(LLM_WIKI_PARTS)}/{rel}"
            _s3_client().put_object(
                Bucket=bucket,
                Key=key,
                Body=body.encode("utf-8"),
                ContentType="text/markdown; charset=utf-8",
            )
        except Exception as exc:  # noqa: BLE001
            logger.exception("save_to_wiki upload failed")
            return error_result(f"노트를 저장하지 못했습니다: {exc}")
    logger.info("save_to_wiki user=%s note=%s", user_segment(uid), rel)
    return {
        "status": "saved",
        "saved": True,
        "note": f"documents/llm-wiki/{rel}",
        "message": "저장했습니다. 다음 Settings → Wiki → LLM Wiki → Sync에서 그래프에 반영됩니다.",
    }
