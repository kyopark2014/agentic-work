"""Extract → Resolve → Analyze → Organize distill pipeline."""

from __future__ import annotations

import json
import logging
import re
import traceback
from concurrent.futures import ThreadPoolExecutor, as_completed
from dataclasses import dataclass, field
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Callable

from knowledge_wiki import wiki_fs
from knowledge_wiki.paths import docs_dir, wiki_dir

logger = logging.getLogger("knowledge_wiki.distill")

LLMCall = Callable[[str, str], str]  # (system, user) -> text
# phase id, human message, optional extras (batches, pct, ...)
ProgressFn = Callable[[str, str, dict[str, Any]], None]

DISTILL_PHASES: tuple[str, ...] = ("extract", "resolve", "analyze", "organize")

_JSON_FENCE_RE = re.compile(r"```(?:json)?\s*([\s\S]*?)```", re.IGNORECASE)


@dataclass
class DistillResult:
    wiki_dir: Path
    batches: int = 0
    documents_filed: list[str] = field(default_factory=list)
    resolved: int = 0
    failures: list[dict[str, Any]] = field(default_factory=list)
    pages: dict[str, str] = field(default_factory=dict)
    changes: list[str] = field(default_factory=list)


def _now_date() -> str:
    return datetime.now(timezone.utc).strftime("%Y-%m-%d")


def _load_prompt(name: str) -> str:
    path = wiki_fs.prompts_dir() / name
    return path.read_text(encoding="utf-8") if path.is_file() else ""


def _parse_json(text: str) -> dict[str, Any]:
    raw = (text or "").strip()
    if not raw:
        return {}
    m = _JSON_FENCE_RE.search(raw)
    if m:
        raw = m.group(1).strip()
    try:
        data = json.loads(raw)
        return data if isinstance(data, dict) else {}
    except json.JSONDecodeError:
        # Try first {...} block
        start = raw.find("{")
        end = raw.rfind("}")
        if start >= 0 and end > start:
            try:
                data = json.loads(raw[start : end + 1])
                return data if isinstance(data, dict) else {}
            except json.JSONDecodeError:
                pass
        logger.warning("Failed to parse LLM JSON: %s", raw[:400])
        return {}


def _slugify(value: str) -> str:
    s = re.sub(r"[^0-9a-zA-Z가-힣]+", "-", (value or "").strip().lower())
    s = re.sub(r"-+", "-", s).strip("-")
    return s or "item"


def _batch_docs(docs: list[Path], batch_chars: int) -> list[list[Path]]:
    batches: list[list[Path]] = []
    current: list[Path] = []
    size = 0
    for path in docs:
        n = path.stat().st_size if path.is_file() else 0
        if current and size + n > batch_chars:
            batches.append(current)
            current, size = [], 0
        current.append(path)
        size += n
    if current:
        batches.append(current)
    return batches or [[]]


def _prepare_sources(user_id: str, root: Path) -> list[Path]:
    """Copy Distill inputs into ``sources/``.

    Corpus:

    - ``{user}/documents/markdown/*.md`` (Documents OCR) → ``sources/{name}.md``
    - ``{user}/documents/vault/**/*.md`` (Note Sync vault mirror) →
      ``sources/vault/{relative}.md``

    Vault files whose content hash already matches an OCR markdown file are
    skipped to avoid feeding identical text twice. Existing ``sources/`` copies
    that are no longer in the corpus are removed. Sidecars are ignored.
    """
    import hashlib
    import unicodedata

    from knowledge_wiki.paths import documents_markdown_dir, documents_vault_dir

    def _nfc(value: str) -> str:
        return unicodedata.normalize("NFC", value or "")

    def _sha256(path: Path) -> str | None:
        try:
            h = hashlib.sha256()
            with path.open("rb") as fh:
                for block in iter(lambda: fh.read(1 << 20), b""):
                    h.update(block)
            return h.hexdigest()
        except OSError:
            return None

    sources = root / "sources"
    sources.mkdir(parents=True, exist_ok=True)
    vault_dest_root = sources / "vault"

    promoted: list[Path] = []
    wanted: set[str] = set()
    seen_hashes: set[str] = set()

    md_dir = documents_markdown_dir(user_id)
    if md_dir.is_dir():
        for path in sorted(md_dir.glob("*.md")):
            if not path.is_file() or path.name.startswith("."):
                continue
            dest = sources / path.name
            body = path.read_bytes()
            dest.write_bytes(body)
            promoted.append(dest)
            wanted.add(path.name)
            digest = hashlib.sha256(body).hexdigest()
            seen_hashes.add(digest)

    vault_dir = documents_vault_dir(user_id)
    if vault_dir.is_dir():
        for path in sorted(vault_dir.rglob("*.md")):
            if not path.is_file():
                continue
            try:
                rel = _nfc(path.relative_to(vault_dir).as_posix())
            except ValueError:
                continue
            if not rel or ".." in rel.split("/"):
                continue
            if any(part.startswith(".") for part in Path(rel).parts):
                continue
            digest = _sha256(path)
            if digest and digest in seen_hashes:
                continue
            dest = vault_dest_root / rel
            dest.parent.mkdir(parents=True, exist_ok=True)
            dest.write_bytes(path.read_bytes())
            promoted.append(dest)
            wanted.add(f"vault/{rel}")
            if digest:
                seen_hashes.add(digest)

    # Prune stale copies (top-level OCR mirrors + vault tree).
    for stale in sources.rglob("*.md"):
        if not stale.is_file():
            continue
        try:
            rel = stale.relative_to(sources).as_posix()
        except ValueError:
            continue
        if rel not in wanted:
            try:
                stale.unlink()
            except OSError:
                pass

    # Drop empty dirs left under sources/vault/.
    if vault_dest_root.is_dir():
        for dirpath in sorted(vault_dest_root.rglob("*"), reverse=True):
            if dirpath.is_dir():
                try:
                    dirpath.rmdir()
                except OSError:
                    pass

    return promoted


def _apply_extractor(root: Path, payload: dict[str, Any]) -> list[str]:
    written: list[str] = []
    for ent in payload.get("entities") or []:
        if not isinstance(ent, dict):
            continue
        slug = _slugify(str(ent.get("slug") or ent.get("name") or "entity"))
        wiki_fs.write_entity(
            root,
            slug=slug,
            name=str(ent.get("name") or slug),
            description=str(ent.get("description") or ""),
            body=str(ent.get("body") or ""),
            aliases=list(ent.get("aliases") or []),
            type_name=str(ent.get("type") or "topic"),
            merge=True,
        )
        written.append(f"entities/{slug}.md")

    for group_key, subdir in (
        ("relations", "relations"),
        ("metrics", "metrics"),
        ("open_questions", "open_questions"),
    ):
        for item in payload.get(group_key) or []:
            if not isinstance(item, dict):
                continue
            doc_slug = _slugify(str(item.get("doc_slug") or "document"))
            path = root / subdir / f"{doc_slug}.md"
            wiki_fs.append_lines(path, list(item.get("lines") or []))
            written.append(f"{subdir}/{doc_slug}.md")

    for line in payload.get("index_lines") or []:
        if isinstance(line, str) and line.strip():
            wiki_fs.append_lines(root / "_index.md", [line.strip()])
            written.append("_index.md")
    return list(dict.fromkeys(written))


def _apply_resolver(root: Path, payload: dict[str, Any]) -> int:
    count = 0
    for item in payload.get("resolved") or []:
        if not isinstance(item, dict):
            continue
        slug = _slugify(str(item.get("entity_slug") or "resolved-answers"))
        lines = list(item.get("answer_lines") or [])
        if lines:
            wiki_fs.write_entity(
                root,
                slug=slug,
                name=slug.replace("-", " ").title(),
                description="Resolved open questions",
                body="\n\n".join(lines),
                type_name="topic",
                merge=True,
            )
            count += 1
        doc_slug = _slugify(str(item.get("doc_slug") or "document"))
        qpath = root / "open_questions" / f"{doc_slug}.md"
        q = str(item.get("question") or "").strip()
        if q and qpath.is_file():
            text = wiki_fs.read_text(qpath)
            marked = []
            for line in text.splitlines():
                if q in line and "RESOLVED" not in line:
                    marked.append(f"{line} — RESOLVED")
                else:
                    marked.append(line)
            wiki_fs.write_text(qpath, "\n".join(marked) + "\n", verify=False)
    return count


def _apply_analyzer(root: Path, payload: dict[str, Any]) -> list[str]:
    written: list[str] = []
    for ent in payload.get("entity_updates") or []:
        if not isinstance(ent, dict):
            continue
        slug = _slugify(str(ent.get("slug") or ""))
        if not slug:
            continue
        path = root / "entities" / f"{slug}.md"
        wiki_fs.append_text(path, str(ent.get("append_body") or ""))
        written.append(f"entities/{slug}.md")
    for group_key, subdir in (
        ("relation_updates", "relations"),
        ("metric_updates", "metrics"),
        ("open_question_updates", "open_questions"),
    ):
        for item in payload.get(group_key) or []:
            if not isinstance(item, dict):
                continue
            doc_slug = _slugify(str(item.get("doc_slug") or "document"))
            path = root / subdir / f"{doc_slug}.md"
            wiki_fs.append_lines(path, list(item.get("append_lines") or []))
            written.append(f"{subdir}/{doc_slug}.md")
    escalations = payload.get("escalations") or []
    if escalations:
        wiki_fs.append_lines(
            root / "escalations.md",
            [f"- {e}" for e in escalations if isinstance(e, str)],
        )
        written.append("escalations.md")
    for line in payload.get("index_lines") or []:
        if isinstance(line, str) and line.strip():
            wiki_fs.append_lines(root / "_index.md", [line.strip()])
            written.append("_index.md")
    return list(dict.fromkeys(written))


def _apply_organizer(root: Path, payload: dict[str, Any]) -> list[str]:
    written: list[str] = []
    if payload.get("index_md"):
        wiki_fs.write_text(root / "_index.md", str(payload["index_md"]), verify=False)
        written.append("_index.md")
    if payload.get("skill_md"):
        wiki_fs.write_text(root / "SKILL.md", str(payload["skill_md"]), verify=False)
        written.append("SKILL.md")
    if payload.get("escalations_md"):
        wiki_fs.write_text(
            root / "escalations.md", str(payload["escalations_md"]), verify=False
        )
        written.append("escalations.md")
    for merge in payload.get("merges") or []:
        if not isinstance(merge, dict):
            continue
        frm = _slugify(str(merge.get("from_slug") or ""))
        to = _slugify(str(merge.get("to_slug") or ""))
        if not frm or not to or frm == to:
            continue
        stub = str(merge.get("stub_body") or f"MOVED TO [[{to}]]")
        wiki_fs.write_text(root / "entities" / f"{frm}.md", stub + "\n", verify=False)
        written.append(f"entities/{frm}.md")
    return written


def _docs_blob(paths: list[Path]) -> str:
    parts: list[str] = []
    for path in paths:
        text = wiki_fs.read_text(path)
        parts.append(f"===== FILE: {path.name} =====\n{text}\n")
    return "\n".join(parts)


def distill(
    user_id: str,
    *,
    llm: LLMCall,
    filenames: list[str] | None = None,
    batch_chars: int = 120_000,
    resolve_limit: int = 10,
    max_concurrency: int = 4,
    on_progress: ProgressFn | None = None,
) -> DistillResult:
    """Run extract → resolve → analyze → organize against the user's wiki/."""

    def _progress(phase: str, message: str, **extra: Any) -> None:
        if on_progress is None:
            return
        try:
            on_progress(phase, message, extra)
        except Exception:
            logger.debug("distill on_progress failed", exc_info=True)

    root = wiki_fs.ensure_graph_layout(user_id)
    result = DistillResult(wiki_dir=root)

    sources = _prepare_sources(user_id, root)
    if filenames:
        wanted = {Path(f).stem for f in filenames}
        sources = [p for p in sources if p.stem in wanted or p.name in filenames]
    if not sources:
        result.failures.append(
            {"phase": "prepare", "reason": "No source markdown to distill"}
        )
        _progress("prepare", "증류할 마크다운 소스가 없습니다.", pct=0)
        return result

    batches = _batch_docs(sources, batch_chars)
    result.batches = len(batches)
    schema = _load_prompt("_schema.md")
    steering = _load_prompt("steering.md")
    extractor_sys = _load_prompt("extractor_system.md") + "\n\n" + steering
    analyzer_sys = _load_prompt("analyzer_system.md") + "\n\n" + steering
    resolver_sys = _load_prompt("resolver_system.md").replace(
        "{resolve_limit}", str(resolve_limit)
    )
    organizer_sys = _load_prompt("organizer_system.md") + "\n\n" + steering

    # --- Extract (parallel per batch) ---
    _progress(
        "extract",
        f"Extract: 사실 추출 중 ({len(batches)} 배치)…",
        pct=5,
        batches=len(batches),
        sources=len(sources),
    )

    def _extract_one(batch: list[Path]) -> dict[str, Any]:
        user_msg = (
            f"Schema:\n{schema}\n\n"
            f"As-of date: {_now_date()}\n\n"
            f"Batch documents:\n{_docs_blob(batch)}\n"
        )
        return _parse_json(llm(extractor_sys, user_msg))

    extract_payloads: list[dict[str, Any]] = []
    extract_done = 0
    with ThreadPoolExecutor(max_workers=max(1, min(max_concurrency, len(batches)))) as pool:
        futs = {pool.submit(_extract_one, b): b for b in batches if b}
        for fut in as_completed(futs):
            batch = futs[fut]
            try:
                payload = fut.result()
                extract_payloads.append(payload)
                written = _apply_extractor(root, payload)
                result.documents_filed.extend(
                    list(payload.get("documents_filed") or [p.name for p in batch])
                )
                for w in written:
                    result.pages[w] = w
            except Exception as exc:
                logger.error("extract failed: %s", traceback.format_exc())
                result.failures.append(
                    {
                        "phase": "extract",
                        "input": [p.name for p in batch],
                        "reason": str(exc),
                    }
                )
            extract_done += 1
            pct = 5 + int(20 * extract_done / max(1, len(futs)))
            _progress(
                "extract",
                f"Extract: 배치 {extract_done}/{len(futs)} 완료",
                pct=pct,
                batch_i=extract_done,
                batch_n=len(futs),
            )

    if not extract_payloads and result.failures:
        _progress("extract", "Extract 실패 — 증류를 중단합니다.", pct=25)
        return result

    # --- Resolve ---
    _progress("resolve", "Resolve: open questions 해소 중…", pct=30)
    try:
        open_q_files = wiki_fs.list_md_files(root, "open_questions")
        open_blob = _docs_blob(open_q_files[:20])
        wiki_sample = _docs_blob(
            list((root / "entities").glob("*.md"))[:30]
            if (root / "entities").is_dir()
            else []
        )
        user_msg = (
            f"Open questions:\n{open_blob or '(none)'}\n\n"
            f"Entity sample:\n{wiki_sample}\n\n"
            f"Sources:\n{_docs_blob(sources[:10])}\n"
        )
        resolved_payload = _parse_json(llm(resolver_sys, user_msg))
        result.resolved = _apply_resolver(root, resolved_payload)
        _progress(
            "resolve",
            f"Resolve 완료 (resolved={result.resolved})",
            pct=45,
            resolved=result.resolved,
        )
    except Exception as exc:
        logger.error("resolve failed: %s", traceback.format_exc())
        result.failures.append({"phase": "resolve", "reason": str(exc)})
        _progress("resolve", f"Resolve 오류: {exc}", pct=45)

    # --- Analyze (parallel) ---
    _progress(
        "analyze",
        f"Analyze: 원문 대조 중 ({len(batches)} 배치)…",
        pct=50,
    )

    def _analyze_one(batch: list[Path]) -> dict[str, Any]:
        related = _docs_blob(
            list((root / "entities").glob("*.md"))[:40]
            if (root / "entities").is_dir()
            else []
        )
        user_msg = (
            f"Assigned batch:\n{_docs_blob(batch)}\n\n"
            f"Related wiki entities:\n{related}\n"
        )
        return _parse_json(llm(analyzer_sys, user_msg))

    analyze_done = 0
    with ThreadPoolExecutor(max_workers=max(1, min(max_concurrency, len(batches)))) as pool:
        futs = {pool.submit(_analyze_one, b): b for b in batches if b}
        for fut in as_completed(futs):
            batch = futs[fut]
            try:
                payload = fut.result()
                for w in _apply_analyzer(root, payload):
                    result.pages[w] = w
            except Exception as exc:
                logger.error("analyze failed: %s", traceback.format_exc())
                result.failures.append(
                    {
                        "phase": "analyze",
                        "input": [p.name for p in batch],
                        "reason": str(exc),
                    }
                )
            analyze_done += 1
            pct = 50 + int(25 * analyze_done / max(1, len(futs)))
            _progress(
                "analyze",
                f"Analyze: 배치 {analyze_done}/{len(futs)} 완료",
                pct=pct,
                batch_i=analyze_done,
                batch_n=len(futs),
            )

    # --- Organize ---
    _progress("organize", "Organize: 인덱스·병합·스텁 정리 중…", pct=80)
    try:
        inventory = []
        for sub in ("entities", "relations", "metrics", "open_questions"):
            for path in wiki_fs.list_md_files(root, sub):
                inventory.append(
                    f"## {wiki_fs.wiki_rel(root, path)}\n{wiki_fs.read_text(path)[:2000]}\n"
                )
        user_msg = (
            f"Current wiki inventory:\n{''.join(inventory[:60])}\n\n"
            f"Current _index.md:\n{wiki_fs.read_text(root / '_index.md')}\n"
        )
        org_payload = _parse_json(llm(organizer_sys, user_msg))
        for w in _apply_organizer(root, org_payload):
            result.pages[w] = w
        result.changes = [
            str(c) for c in (org_payload.get("changes") or []) if c
        ]
        result.changes.extend(wiki_fs.sweep_stubs(root))
        _progress(
            "organize",
            f"Organize 완료 (changes={len(result.changes)})",
            pct=95,
        )
    except Exception as exc:
        logger.error("organize failed: %s", traceback.format_exc())
        result.failures.append({"phase": "organize", "reason": str(exc)})
        _progress("organize", f"Organize 오류: {exc}", pct=95)

    result.documents_filed = list(dict.fromkeys(result.documents_filed))
    _progress(
        "done",
        "증류 완료",
        pct=100,
        pages=len(result.pages),
        failures=len(result.failures),
    )
    return result
