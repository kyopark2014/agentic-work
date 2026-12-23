"""AWS Context API helpers for agentic-work-context MCP."""

from __future__ import annotations

import json
import logging
import os
import re
from datetime import date, datetime
from decimal import Decimal
from pathlib import Path
from typing import Any

import boto3
from botocore.config import Config

logger = logging.getLogger("agentic-work-context.client")

_ROOT = Path(__file__).resolve().parent
_REPO_ROOT = _ROOT.parent.parent  # agentic-work/
_DEFAULT_CANDIDATES = (
    _ROOT / "config.json",
    _REPO_ROOT / "aws_context_config.json",
    _REPO_ROOT / "application" / "config.json",
)


def config_path() -> Path:
    env = os.environ.get("AWS_CONTEXT_CONFIG")
    if env:
        return Path(env)
    for candidate in _DEFAULT_CANDIDATES:
        if candidate.is_file():
            return candidate
    return _DEFAULT_CANDIDATES[0]


def load_config() -> dict[str, Any]:
    path = config_path()
    if not path.is_file():
        raise FileNotFoundError(
            f"config.json not found at {path}. Run agentic-work installer "
            "(--aws-context-only) then MCP/agentic-work-context/installer.py, "
            "or set AWS_CONTEXT_CONFIG."
        )
    with path.open(encoding="utf-8") as f:
        cfg = json.load(f)
    if not cfg.get("agent_context_id"):
        raise RuntimeError(
            "agent_context_id missing in config.json — run installer.py first."
        )
    return cfg


def to_json(payload: Any) -> str:
    return json.dumps(_jsonable(payload), ensure_ascii=False, indent=2)


def _jsonable(obj: Any) -> Any:
    if isinstance(obj, dict):
        return {k: _jsonable(v) for k, v in obj.items() if k != "ResponseMetadata"}
    if isinstance(obj, list):
        return [_jsonable(v) for v in obj]
    if isinstance(obj, (datetime, date)):
        return obj.isoformat()
    if isinstance(obj, Decimal):
        return float(obj)
    if isinstance(obj, bytes):
        return obj.decode("utf-8", errors="replace")
    return obj


def context_client(region: str | None = None):
    cfg = load_config()
    return boto3.client(
        "context",
        region_name=region or cfg.get("region") or "us-west-2",
        config=Config(read_timeout=180, retries={"max_attempts": 5}),
    )


def bedrock_runtime_client(region: str | None = None):
    cfg = load_config()
    return boto3.client(
        "bedrock-agent-runtime",
        region_name=region or cfg.get("region") or "us-west-2",
        config=Config(read_timeout=180, retries={"max_attempts": 5}),
    )


def is_acl_enabled(cfg: dict[str, Any] | None = None) -> bool:
    """Whether Managed KB DS was installed with aclEnabled=true.

    Defaults to True (fail closed): the shared Managed KB holds every user's
    Documents DS, so without aclEnabled=true Retrieve would cross tenants.
    Operators disable it only by setting access_control.acl_enabled=false (or
    CONTEXT_ACL_ENABLED=0) explicitly.
    """
    if cfg is None:
        try:
            cfg = load_config()
        except Exception:
            cfg = {}
    env = os.environ.get("CONTEXT_ACL_ENABLED")
    if env is not None and str(env).strip() != "":
        return str(env).strip().lower() in ("1", "true", "yes", "on", "enabled")
    if "acl_enabled" in (cfg or {}):
        return bool(cfg.get("acl_enabled"))
    access = (cfg or {}).get("access_control")
    if isinstance(access, dict) and "acl_enabled" in access:
        return bool(access.get("acl_enabled"))
    # Fall back to parent aws_context_config.
    parent = _REPO_ROOT / "aws_context_config.json"
    if parent.is_file():
        try:
            with parent.open(encoding="utf-8") as f:
                parent_cfg = json.load(f)
            if "acl_enabled" in parent_cfg:
                return bool(parent_cfg.get("acl_enabled"))
            pac = parent_cfg.get("access_control")
            if isinstance(pac, dict) and "acl_enabled" in pac:
                return bool(pac.get("acl_enabled"))
        except Exception:
            pass
    return True


def resolve_acl_user(user_id: str | None = None) -> str | None:
    """Email used for Managed KB ACL filtering (userContext.userId).

    The principal comes only from the explicit ``user_id`` argument, which the
    agent runtime overwrites with the authenticated session user. The global
    fallbacks (CONTEXT_ACL_USER / AGENTCORE_USER_ID / config context_acl_user)
    would make every caller share one identity, so they are used only for
    single-user/local runs when CONTEXT_ALLOW_DEFAULT_ACL_USER=1.
    """
    candidates: list[Any] = [user_id]
    if os.environ.get("CONTEXT_ALLOW_DEFAULT_ACL_USER", "").strip().lower() in {
        "1",
        "true",
        "yes",
        "on",
    }:
        candidates += [
            os.environ.get("CONTEXT_ACL_USER"),
            os.environ.get("AGENTCORE_USER_ID"),
        ]
        cfg = load_config()
        candidates.append(cfg.get("context_acl_user"))
        access = cfg.get("access_control")
        if isinstance(access, dict):
            candidates.append(access.get("acl_user"))
        parent = _REPO_ROOT / "aws_context_config.json"
        if parent.is_file() and config_path().resolve() != parent.resolve():
            try:
                with parent.open(encoding="utf-8") as f:
                    parent_cfg = json.load(f)
                candidates.append(parent_cfg.get("context_acl_user"))
                pac = parent_cfg.get("access_control")
                if isinstance(pac, dict):
                    candidates.append(pac.get("acl_user"))
            except Exception:
                pass

    for value in candidates:
        text = (str(value).strip() if value is not None else "")
        if text and "@" in text:
            return text
    return None


def knowledge_base_id(cfg: dict[str, Any] | None = None) -> str | None:
    cfg = cfg or load_config()
    return cfg.get("knowledge_base_id") or cfg.get("context_knowledge_base_id")


def _cell_value(cell: dict[str, Any]) -> Any:
    for key in (
        "stringValue",
        "longValue",
        "doubleValue",
        "booleanValue",
        "nullValue",
    ):
        if key in cell:
            return None if key == "nullValue" else cell[key]
    return cell


def rows_to_table(resp: dict[str, Any]) -> dict[str, Any]:
    columns = [c.get("name") for c in resp.get("columnMetadata", [])]
    rows = []
    for row in resp.get("rows", []):
        values = row.get("values") or []
        rows.append([_cell_value(v) if isinstance(v, dict) else v for v in values])
    return {"columns": columns, "rows": rows}


def search(
    query: str,
    *,
    search_type: str = "AUTO",
    max_results: int = 10,
    user_id: str | None = None,
) -> dict[str, Any]:
    cfg = load_config()
    client = context_client(cfg.get("region"))
    resp = client.search_agent_context(
        agentContextId=cfg["agent_context_id"],
        query=query,
        searchType=search_type or "AUTO",
        maxResults=max(1, min(int(max_results), 50)),
    )
    items = _jsonable(resp.get("items") or [])
    # Context Search has no userContext; without TIP, ACL KB docs are omitted.
    # Supplement with Bedrock Retrieve only when the caller has a verified ACL
    # user: with ACL on, Retrieve without userContext would cross tenants.
    kb_items: list[dict[str, Any]] = []
    acl_on = is_acl_enabled(cfg)
    acl_user = resolve_acl_user(user_id) if acl_on else None
    if knowledge_base_id(cfg) and acl_user:
        try:
            kb = kb_retrieve(query, user_id=acl_user, max_results=max_results)
            kb_items = kb.get("items") or []
        except Exception as exc:
            logger.warning("kb_retrieve supplement failed: %s", exc)
    return {
        "ok": True,
        "agent_context_id": cfg["agent_context_id"],
        "acl_enabled": acl_on,
        "acl_user": acl_user,
        "items": items,
        "kbItems": kb_items,
        "nextToken": resp.get("nextToken"),
    }


_DEFAULT_VAULT_URL = "https://vault.my-agentic-ai.click"
# ``{user-segment}/vault/{note/path.md}`` (Obsidian vault mirror on ob-note S3).
_VAULT_KEY_RE = re.compile(
    r"^[^/]+/vault/(.+\.(?:md|markdown))$", re.IGNORECASE
)
# Documents under cowork ``sharing_url`` (no CF S3 behavior) → SPA trap.
# Flat + legacy projects/drawings layouts.
_DOCUMENTS_MARKDOWN_KEY_RE = re.compile(
    r"^(?:session-uploads/)?"
    r"[^/]+/documents/(?:(?:projects|drawings)/)?markdown/"
    r"([^/]+\.(?:md|markdown))$",
    re.IGNORECASE,
)
_DOCUMENTS_DOCS_KEY_RE = re.compile(
    r"^(?:session-uploads/)?"
    r"[^/]+/documents/(?:(?:projects|drawings)/)?docs/"
    r"([^/]+)$",
    re.IGNORECASE,
)


def _vault_base_url(cfg: dict[str, Any] | None = None) -> str:
    cfg = cfg or {}
    env = (os.environ.get("OB_DOCS_URL") or os.environ.get("OB_NOTE_URL") or "").strip()
    return (
        env
        or str(cfg.get("ob_docs_url") or cfg.get("ob_note_url") or "").strip()
        or _DEFAULT_VAULT_URL
    ).rstrip("/")


def _is_ob_note_bucket(bucket: str, cfg: dict[str, Any] | None = None) -> bool:
    b = (bucket or "").strip()
    if not b:
        return False
    cfg = cfg or {}
    configured = str(cfg.get("ob_note_s3_bucket") or "").strip()
    if configured and b == configured:
        return True
    return b.startswith("storage-for-ob-note")


def _vault_note_path_from_key(key: str, cfg: dict[str, Any] | None = None) -> str | None:
    """Return vault-relative note path from an S3 object key, if it is a vault .md."""
    raw = (key or "").lstrip("/")
    if not raw:
        return None
    cfg = cfg or {}
    prefix = str(cfg.get("ob_note_s3_prefix") or "").lstrip("/")
    if prefix and not prefix.endswith("/"):
        prefix = f"{prefix}/"
    if prefix and raw.startswith(prefix):
        rest = raw[len(prefix) :]
        if rest.lower().endswith((".md", ".markdown")):
            return rest
    match = _VAULT_KEY_RE.match(raw)
    return match.group(1) if match else None


def _vault_note_viewer_url(note_path: str, cfg: dict[str, Any] | None = None) -> str:
    from urllib.parse import quote

    note = (note_path or "").lstrip("/")
    return f"{_vault_base_url(cfg)}/?note={quote(note, safe='')}"


def _sharing_base(
    sharing_url: str | None = None, cfg: dict[str, Any] | None = None
) -> str:
    cfg = cfg or {}
    return (
        (sharing_url or "").strip()
        or str(cfg.get("sharing_url") or "").strip()
        or ""
    ).rstrip("/")


def _documents_viewer_url_from_key(
    key: str,
    *,
    sharing_url: str | None = None,
    cfg: dict[str, Any] | None = None,
    origin: str | None = None,
) -> str | None:
    """Map Documents S3 keys to authenticated ``/api/documents/...`` viewers.

    CloudFront only exposes ``/docs/*`` / ``/artifacts/*`` / ``/images/*``;
    ``/{user}/documents/...`` falls through to the React SPA.
    """
    from urllib.parse import quote

    raw = (key or "").lstrip("/")
    if not raw or raw.lower().startswith("api/documents/"):
        return None
    base = (origin or "").rstrip("/") or _sharing_base(sharing_url, cfg)
    md = _DOCUMENTS_MARKDOWN_KEY_RE.match(raw)
    if md:
        name = md.group(1)
        path = f"/api/documents/{quote(name, safe='')}/markdown"
        return f"{base}{path}" if base else path
    docs = _DOCUMENTS_DOCS_KEY_RE.match(raw)
    if docs:
        name = docs.group(1)
        path = f"/api/documents/{quote(name, safe='')}/pdf"
        return f"{base}{path}" if base else path
    return None


def _normalize_document_http_url(
    url: str,
    *,
    cfg: dict[str, Any] | None = None,
    sharing_url: str | None = None,
) -> str:
    """Rewrite cowork SPA-trap links to vault / Documents API viewers."""
    from urllib.parse import unquote, urlparse

    u = (url or "").strip()
    if not u.startswith(("http://", "https://")):
        return u
    parsed = urlparse(u)
    path = unquote(parsed.path or "").lstrip("/")
    if path.lower().startswith("api/documents/"):
        return u

    note = _vault_note_path_from_key(path, cfg)
    if note:
        # Already a vault app deep-link.
        if "note=" in (parsed.query or ""):
            return u
        host = (parsed.hostname or "").lower()
        vault_host = urlparse(_vault_base_url(cfg)).hostname or ""
        # Only rewrite when the URL is clearly not already on the vault host,
        # or when the path is the raw S3-style vault key (SPA trap on cowork).
        if not (host and vault_host and host == vault_host.lower()):
            return _vault_note_viewer_url(note, cfg)

    origin = ""
    if parsed.scheme and parsed.netloc:
        origin = f"{parsed.scheme}://{parsed.netloc}"
    docs_viewer = _documents_viewer_url_from_key(
        path, sharing_url=sharing_url, cfg=cfg, origin=origin
    )
    if docs_viewer:
        return docs_viewer
    return u


def _s3_uri_to_http(
    uri: str | None,
    sharing_url: str | None,
    *,
    cfg: dict[str, Any] | None = None,
) -> str | None:
    """Map ``s3://bucket/key`` → viewer/sharing HTTPS URL when available.

    Ob-note vault markdown goes to ``{ob_docs_url}/?note=…`` (vault app viewer).
    Documents markdown/docs go to ``/api/documents/...`` (SPA trap avoidance).
    Other agentic-work keys (``/docs/*``, artifacts) keep ``sharing_url`` + key.
    """
    if not uri or not isinstance(uri, str):
        return None
    u = uri.strip()
    if u.startswith("http://") or u.startswith("https://"):
        return _normalize_document_http_url(
            u, cfg=cfg, sharing_url=sharing_url
        )
    if not u.startswith("s3://"):
        return None
    rest = u[5:]
    slash = rest.find("/")
    if slash < 0:
        return None
    bucket = rest[:slash]
    key = rest[slash + 1 :]
    if not key:
        return None

    # Vault notes live on the ob-note bucket; cowork CF has no /{user}/vault/* behavior.
    if _is_ob_note_bucket(bucket, cfg) or _vault_note_path_from_key(key, cfg):
        note = _vault_note_path_from_key(key, cfg)
        if note:
            return _vault_note_viewer_url(note, cfg)

    docs_viewer = _documents_viewer_url_from_key(
        key, sharing_url=sharing_url, cfg=cfg
    )
    if docs_viewer:
        return docs_viewer

    base = _sharing_base(sharing_url, cfg)
    if not base:
        return None
    from urllib.parse import quote

    parts = [quote(p, safe="") for p in key.split("/")]
    return f"{base}/{'/'.join(parts)}"


def _title_from_document_id(document_id: str | None) -> str:
    if not document_id:
        return "Document"
    name = str(document_id).rstrip("/").split("/")[-1] or "Document"
    for suffix in (".md.metadata.json", ".metadata.json"):
        if name.endswith(suffix):
            name = name[: -len(suffix)]
            break
    return name


def _prop_string(props: dict[str, Any], key: str) -> str | None:
    raw = props.get(key)
    if isinstance(raw, dict):
        value = raw.get("stringValue")
        if isinstance(value, str) and value.strip():
            return value.strip()
        return None
    if isinstance(raw, str) and raw.strip():
        return raw.strip()
    return None


def _extract_s3_uri(value: str | None) -> str | None:
    """Return an ``s3://…`` URI embedded in a Context document id / property."""
    if not value or not isinstance(value, str):
        return None
    text = value.strip()
    if text.startswith("s3://"):
        return text
    idx = text.find("s3://")
    if idx >= 0:
        return text[idx:]
    return None


def _normalize_original_url(
    raw: str | None, *, doc_s3_uri: str | None = None
) -> str | None:
    """Ensure original_url is a full ``s3://bucket/key`` when possible."""
    if not raw or not isinstance(raw, str):
        return None
    text = raw.strip()
    if not text:
        return None
    if text.startswith("s3://") or text.startswith("http://") or text.startswith(
        "https://"
    ):
        return text
    # Legacy relative key (e.g. ksdyb/documents/docs/foo.pdf) → s3://bucket/key
    if doc_s3_uri and doc_s3_uri.startswith("s3://"):
        rest = doc_s3_uri[5:]
        slash = rest.find("/")
        if slash > 0:
            bucket = rest[:slash]
            return f"s3://{bucket}/{text.lstrip('/')}"
    return text


def _original_url_by_document(
    items: list[Any],
) -> dict[str, str]:
    """Map markdown/document ``s3://`` URI → ``original_url`` from NODE attributes."""
    out: dict[str, str] = {}
    for item in items:
        if not isinstance(item, dict):
            continue
        if str(item.get("entityType") or "").upper() != "NODE":
            continue
        props = item.get("properties") or {}
        if not isinstance(props, dict):
            continue
        doc_s3 = _extract_s3_uri(
            _prop_string(props, "documentId")
            or _prop_string(props, "sourceUri")
            or _prop_string(props, "url")
        )
        attrs_raw = _prop_string(props, "attributes")
        if not attrs_raw:
            continue
        try:
            attrs = json.loads(attrs_raw)
        except (json.JSONDecodeError, TypeError):
            continue
        if not isinstance(attrs, dict):
            continue
        original = _normalize_original_url(
            attrs.get("original_url")
            if isinstance(attrs.get("original_url"), str)
            else None,
            doc_s3_uri=doc_s3,
        )
        if not original:
            continue
        keys: list[str] = []
        if doc_s3:
            keys.append(doc_s3)
        # Also index by basename stem so DOCUMENT chunks can match.
        for key in keys:
            out[key] = original
            # match without query / trailing slash variants
            out[key.rstrip("/")] = original
    return out


def _lookup_original_url(
    doc_id: str | None, mapping: dict[str, str]
) -> str | None:
    if not doc_id:
        return None
    key = str(doc_id).strip()
    if key in mapping:
        return mapping[key]
    embedded = _extract_s3_uri(key)
    if embedded and embedded in mapping:
        return mapping[embedded]
    return None


def _is_junk_chunk_text(text: str | None) -> bool:
    """True for Bedrock extracted-text URL blobs / URL-only chunks."""
    t = (text or "").strip()
    if not t:
        return True
    lower = t.lower()
    if "fmkb-ing-extracted-text" in lower:
        return True
    # Presigned / raw S3 object URLs with little prose.
    first_line = t.split("\n", 1)[0].strip()
    if first_line.startswith(("http://", "https://")):
        remainder = t[len(first_line) :].strip()
        if not remainder or len(remainder) < 40:
            return True
        if "amazonaws.com" in first_line and (
            "X-Amz-" in first_line or "response-content" in first_line
        ):
            return True
    return False


_SOURCE_FILE_RE = re.compile(
    r'(?m)^source_file:\s*"([^"]+)"\s*$'
)


def _s3_key_parts(s3_uri: str | None) -> tuple[str, list[str]] | None:
    s3 = _extract_s3_uri(s3_uri)
    if not s3 or not s3.startswith("s3://"):
        return None
    rest = s3[5:]
    slash = rest.find("/")
    if slash < 0:
        return None
    bucket = rest[:slash]
    key = rest[slash + 1 :]
    if not key:
        return None
    return bucket, key.split("/")


def _looks_like_mistaken_docs_markdown(
    original: str | None, doc_id: str | None
) -> bool:
    """True when original is ``…/docs/<same-stem>.md`` as the markdown docId.

    That pattern usually means a markdown→docs path swap kept the ``.md``
    extension (or stale ASCII-sanitized KB metadata), not a real upload.
    """
    orig_parts = _s3_key_parts(original)
    doc_parts = _s3_key_parts(doc_id)
    if not orig_parts or not doc_parts:
        return False
    _, o_parts = orig_parts
    _, d_parts = doc_parts
    if len(o_parts) < 3 or len(d_parts) < 3:
        return False
    if o_parts[-2] != "docs" or d_parts[-2] != "markdown":
        return False
    o_name = o_parts[-1]
    d_name = d_parts[-1]
    if not o_name.lower().endswith(".md"):
        return False
    return o_name == d_name


def _infer_original_url_from_markdown(
    doc_id: str | None, text: str | None = None
) -> str | None:
    """Infer ``s3://…/documents/docs/<file>`` from markdown documentId + frontmatter."""
    parsed = _s3_key_parts(doc_id)
    if not parsed:
        return None
    bucket, parts = parsed
    # Expect ``{user}/documents/markdown/{stem}.md``
    if len(parts) < 3 or parts[-2] != "markdown":
        return None
    docs_prefix = "/".join(parts[:-2] + ["docs"])
    source_file = None
    if text:
        match = _SOURCE_FILE_RE.search(text)
        if match:
            source_file = match.group(1).strip()
    if not source_file:
        stem = parts[-1]
        if stem.endswith(".md"):
            stem = stem[: -len(".md")]
        if not stem:
            return None
        # Default: PDF extraction pipeline; native .md uploads set source_file.
        source_file = f"{stem}.pdf"
    # source_file may already be a relative key; keep basename only.
    source_file = source_file.replace("\\", "/").split("/")[-1]
    return f"s3://{bucket}/{docs_prefix}/{source_file}"


def _resolve_original_url(
    doc_id: str | None,
    *,
    text: str | None = None,
    mapping: dict[str, str] | None = None,
) -> str | None:
    found = _lookup_original_url(doc_id, mapping or {})
    if found and not _looks_like_mistaken_docs_markdown(found, doc_id):
        return found
    inferred = _infer_original_url_from_markdown(doc_id, text)
    if inferred:
        return inferred
    return found


def _slim_retrieved_context(
    items: list[Any],
    *,
    sharing_url: str | None = None,
    original_url_by_doc: dict[str, str] | None = None,
    cfg: dict[str, Any] | None = None,
) -> list[dict[str, Any]]:
    """Flatten retrievedContext for tool-result UI (citations / text first)."""
    mapping = original_url_by_doc or {}
    out: list[dict[str, Any]] = []
    for item in items:
        if not isinstance(item, dict):
            continue
        # Skip graph NODE rows — metadata is applied onto DOCUMENT chunks.
        if str(item.get("entityType") or "").upper() == "NODE":
            continue
        content = item.get("content") or {}
        text = ""
        mime = None
        if isinstance(content, dict):
            text = content.get("text") or ""
            mime = content.get("mimeType")
        elif isinstance(content, str):
            text = content
        # Drop Bedrock extracted-text URL blobs — they pollute Reference snippets.
        if _is_junk_chunk_text(text):
            continue
        doc_id = item.get("documentId")
        uri = item.get("uri") or (
            doc_id if isinstance(doc_id, str) and doc_id.startswith("s3://") else None
        )
        original_url = _resolve_original_url(
            str(uri or doc_id) if (uri or doc_id) else None,
            text=text,
            mapping=mapping,
        )
        # Document (markdown) URL for the main Reference link; original_url is separate.
        url = item.get("url") or _s3_uri_to_http(
            uri or doc_id, sharing_url, cfg=cfg
        )
        if url:
            url = _s3_uri_to_http(url, sharing_url, cfg=cfg) or url
        entry: dict[str, Any] = {
            "documentId": doc_id,
            "entityType": item.get("entityType"),
            "text": text,
            "title": item.get("title")
            or _title_from_document_id(str(doc_id) if doc_id else None),
        }
        if uri:
            entry["uri"] = uri
        if url:
            entry["url"] = url
        if original_url:
            entry["original_url"] = original_url
        if mime:
            entry["mimeType"] = mime
        for key in ("score", "source", "location"):
            if item.get(key) is not None:
                entry[key] = item[key]
        out.append(entry)
    return out


def _sources_for_groundness(
    citations: list[Any],
    retrieved: list[dict[str, Any]],
    *,
    sharing_url: str | None = None,
    cfg: dict[str, Any] | None = None,
) -> list[dict[str, Any]]:
    """Deduped source list for UI ### Reference / model groundness."""
    by_id: dict[str, dict[str, Any]] = {}

    def _better_snippet(candidate: str, current: str) -> bool:
        if _is_junk_chunk_text(candidate):
            return False
        if _is_junk_chunk_text(current):
            return True
        return len(candidate) > len(current)

    def _upsert(
        doc_id: str | None,
        *,
        text: str = "",
        title: str | None = None,
        original_url: str | None = None,
        url: str | None = None,
    ) -> None:
        if not doc_id:
            return
        key = str(doc_id)
        snippet = "" if _is_junk_chunk_text(text) else (text or "")
        if key not in by_id:
            uri = key if key.startswith("s3://") else None
            resolved_original = original_url or _resolve_original_url(
                key, text=text
            )
            resolved_url = _s3_uri_to_http(
                url or uri or key, sharing_url, cfg=cfg
            )
            entry = {
                "documentId": key,
                "title": title or _title_from_document_id(key),
                "uri": uri,
                "url": resolved_url,
                "content": snippet[:300],
            }
            if resolved_original:
                entry["original_url"] = resolved_original
            by_id[key] = entry
            return
        existing = by_id[key]
        if snippet and _better_snippet(snippet, existing.get("content") or ""):
            existing["content"] = snippet[:300]
        if title and existing.get("title") in (None, "", "Document"):
            existing["title"] = title
        if url and not existing.get("url"):
            existing["url"] = _s3_uri_to_http(url, sharing_url, cfg=cfg)
        if original_url and not existing.get("original_url"):
            existing["original_url"] = original_url
        elif not existing.get("original_url"):
            inferred = _resolve_original_url(key, text=text)
            if inferred:
                existing["original_url"] = inferred

    for item in retrieved:
        if not isinstance(item, dict):
            continue
        _upsert(
            item.get("documentId") or item.get("uri"),
            text=str(item.get("text") or ""),
            title=item.get("title"),
            original_url=item.get("original_url")
            if isinstance(item.get("original_url"), str)
            else None,
            url=item.get("url") if isinstance(item.get("url"), str) else None,
        )

    for cite in citations:
        if not isinstance(cite, dict):
            continue
        for ref in cite.get("references") or []:
            if not isinstance(ref, dict):
                continue
            _upsert(ref.get("documentId") or ref.get("uri"))

    return list(by_id.values())


def kb_retrieve(
    query: str,
    *,
    user_id: str | None = None,
    max_results: int = 10,
) -> dict[str, Any]:
    """Managed KB Retrieve; passes userContext only when ACL is enabled."""
    cfg = load_config()
    kb_id = knowledge_base_id(cfg)
    if not kb_id:
        raise RuntimeError(
            "knowledge_base_id missing in config — cannot call Bedrock Retrieve."
        )
    acl_on = is_acl_enabled(cfg)
    acl_user = resolve_acl_user(user_id) if acl_on else None
    if acl_on and not acl_user:
        raise RuntimeError(
            "ACL user email required for Managed KB retrieve "
            "(access_control.acl_enabled=true). "
            "The host must supply the authenticated user_id."
        )

    client = bedrock_runtime_client(cfg.get("region"))
    n = max(1, min(int(max_results), 50))
    kwargs: dict[str, Any] = {
        "knowledgeBaseId": kb_id,
        "retrievalQuery": {"text": query},
        "retrievalConfiguration": {
            "managedSearchConfiguration": {"numberOfResults": n},
        },
    }
    if acl_on and acl_user:
        kwargs["userContext"] = {"userId": acl_user}
    resp = client.retrieve(**kwargs)

    sharing_url = (cfg.get("sharing_url") or "").strip() or None
    items: list[dict[str, Any]] = []
    for result in resp.get("retrievalResults") or []:
        content = result.get("content") or {}
        text = content.get("text") if isinstance(content, dict) else ""
        loc = result.get("location") or {}
        s3 = loc.get("s3Location") if isinstance(loc, dict) else {}
        uri = ""
        if isinstance(s3, dict):
            uri = s3.get("uri") or ""
        metadata = result.get("metadata") or {}
        doc_id = None
        if isinstance(metadata, dict):
            doc_id = metadata.get("x-amz-bedrock-kb-source-uri") or metadata.get(
                "sourceUri"
            )
        document_id = doc_id or uri or None
        item_uri = uri or doc_id
        items.append(
            {
                "documentId": document_id,
                "uri": item_uri,
                "url": _s3_uri_to_http(
                    item_uri or document_id, sharing_url, cfg=cfg
                ),
                "title": _title_from_document_id(
                    str(document_id) if document_id else None
                ),
                "text": text or "",
                "score": result.get("score"),
                "metadata": _jsonable(metadata) if metadata else {},
            }
        )

    sources = _sources_for_groundness(
        [], items, sharing_url=sharing_url, cfg=cfg
    )
    return {
        "ok": True,
        "knowledge_base_id": kb_id,
        "acl_user": acl_user,
        "sourceCount": len(sources),
        "sources": sources,
        "items": items,
        "retrievedCount": len(items),
    }


def traverse(
    node_id: str,
    *,
    direction: str = "BOTH",
    max_depth: int = 1,
    max_results: int = 20,
) -> dict[str, Any]:
    cfg = load_config()
    client = context_client(cfg.get("region"))
    resp = client.traverse_agent_context(
        agentContextId=cfg["agent_context_id"],
        nodeId=node_id,
        maxResults=max(1, min(int(max_results), 50)),
        traversalStrategy={
            "direction": direction or "BOTH",
            "maxDepth": max(1, min(int(max_depth), 3)),
        },
    )
    return {
        "ok": True,
        "nodeId": node_id,
        "items": _jsonable(resp.get("items") or []),
        "nextToken": resp.get("nextToken"),
    }


def execute_sql(
    statement: str,
    *,
    table_arns: list[str] | None = None,
    connection_id: str | None = None,
) -> dict[str, Any]:
    cfg = load_config()
    client = context_client(cfg.get("region"))
    arns = table_arns or [cfg["glue_query_table_arn"]]
    conn = connection_id or cfg["glue_connection_id"]
    resp = client.execute_sql(
        agentContextId=cfg["agent_context_id"],
        connectionId=conn,
        query={
            "sql": {
                "statement": statement,
                "tables": [{"glueTableArn": arn} for arn in arns],
            }
        },
    )
    table = rows_to_table(resp)
    return {
        "ok": True,
        "connection_id": conn,
        "tables": arns,
        **table,
    }


def agentic_retrieve(
    message: str,
    *,
    session_id: str | None = None,
    user_id: str | None = None,
) -> dict[str, Any]:
    cfg = load_config()
    client = context_client(cfg.get("region"))
    sharing_url = (cfg.get("sharing_url") or "").strip() or None
    kwargs: dict[str, Any] = {
        "agentContextId": cfg["agent_context_id"],
        "messages": [{"role": "USER", "content": message}],
    }
    if session_id:
        kwargs["sessionId"] = session_id
    resp = client.agentic_retrieve(**kwargs)
    citations = _jsonable(resp.get("citations") or [])
    raw_retrieved = _jsonable(resp.get("retrievedContext") or [])
    original_url_by_doc = _original_url_by_document(raw_retrieved)
    retrieved = _slim_retrieved_context(
        raw_retrieved,
        sharing_url=sharing_url,
        original_url_by_doc=original_url_by_doc,
        cfg=cfg,
    )
    sources = _sources_for_groundness(
        citations, retrieved, sharing_url=sharing_url, cfg=cfg
    )
    # Supplement Managed KB docs via Retrieve only when the caller has a
    # verified ACL user: with ACL on, Retrieve without userContext would cross
    # tenants in the shared Managed KB.
    kb_items: list[dict[str, Any]] = []
    acl_on = is_acl_enabled(cfg)
    acl_user = resolve_acl_user(user_id) if acl_on else None
    if knowledge_base_id(cfg) and acl_user:
        try:
            kb = kb_retrieve(message, user_id=acl_user, max_results=10)
            kb_items = kb.get("items") or []
            for item in kb_items:
                url = item.get("url") or item.get("uri")
                if not url:
                    continue
                if any(s.get("url") == url for s in sources):
                    continue
                sources.append(
                    {
                        "url": url,
                        "original_url": item.get("original_url"),
                        "title": item.get("title") or item.get("documentId"),
                        "snippet": (item.get("text") or "")[:400],
                        "source": "kb_retrieve",
                    }
                )
        except Exception as exc:
            logger.warning("agentic_retrieve kb_retrieve supplement failed: %s", exc)
    return {
        "ok": True,
        "sourceCount": len(sources),
        "citationCount": len(citations),
        "retrievedCount": len(retrieved),
        "sources": sources,
        "citations": citations,
        "retrievedContext": retrieved,
        "answer": resp.get("answer") or "",
        "acl_enabled": acl_on,
        "acl_user": acl_user,
        "kbRetrieveCount": len(kb_items),
    }


def status() -> dict[str, Any]:
    cfg = load_config()
    client = context_client(cfg.get("region"))
    out: dict[str, Any] = {
        "ok": True,
        "config": {
            "agent_context_id": cfg.get("agent_context_id"),
            "agent_context_name": cfg.get("agent_context_name"),
            "region": cfg.get("region"),
            "glue_query_table": cfg.get("glue_query_table"),
            "glue_query_table_arn": cfg.get("glue_query_table_arn"),
            "knowledge_base_id": knowledge_base_id(cfg),
            "acl_enabled": is_acl_enabled(cfg),
            "context_acl_user": resolve_acl_user(),
            "glue_connection_id": cfg.get("glue_connection_id"),
            "kb_connection_id": cfg.get("kb_connection_id"),
        },
    }
    try:
        ac = client.get_agent_context(agentContextId=cfg["agent_context_id"])
        out["agentContext"] = {
            "id": ac.get("id"),
            "name": ac.get("name"),
            "status": ac.get("status"),
        }
    except Exception as e:
        out["agentContextError"] = str(e)

    for key, label in (
        ("glue_connection_id", "glue"),
        ("kb_connection_id", "kb"),
    ):
        cid = cfg.get(key)
        if not cid:
            continue
        try:
            conn = client.get_connection(connectionId=cid)
            out[label] = {
                "id": conn.get("id"),
                "name": conn.get("name"),
                "status": conn.get("status"),
                "type": (conn.get("dataSource") or {}).get("type"),
            }
        except Exception as e:
            out[f"{label}Error"] = str(e)
    return out
