#!/usr/bin/env python3
"""Manual smoke tests for AWS Context (aws-context client).

Run from repo:
  cd agentic-work && python3 test_aws_context.py
"""

from __future__ import annotations

import json
import sys
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parent
CLIENT_DIR = ROOT / "MCP" / "agentic-work-context"
if str(CLIENT_DIR) not in sys.path:
    sys.path.insert(0, str(CLIENT_DIR))

import context_client as ctx  # noqa: E402


QUERY = "Entra ID 사용법?"


def test_agentic_retrieve_with_acl() -> dict:
    """Call AgenticRetrieve + ACL KB retrieve (userContext) and print summary."""
    acl_user = ctx.resolve_acl_user()
    print(f"calling aws-context agentic_retrieve: {QUERY!r} acl_user={acl_user!r}")
    t0 = time.time()
    out = ctx.agentic_retrieve(QUERY, user_id=acl_user)
    elapsed = time.time() - t0

    assert out.get("ok") is True, out
    citations = out.get("citations") or []
    retrieved = out.get("retrievedContext") or []
    answer = out.get("answer") or ""
    kb_count = out.get("kbRetrieveCount") or 0

    print(f"elapsed_sec={elapsed:.1f}")
    print(
        f"ok={out.get('ok')} "
        f"acl_user={out.get('acl_user')!r} "
        f"kbRetrieveCount={kb_count} "
        f"citationCount={out.get('citationCount', len(citations))} "
        f"retrievedCount={out.get('retrievedCount', len(retrieved))}"
    )
    print(f"payload_bytes={len(json.dumps(out, ensure_ascii=False))}")
    print("--- answer ---")
    print(answer)
    print("--- citations ---")
    print(json.dumps(citations, ensure_ascii=False, indent=2))
    print("--- retrievedContext (documentId + text) ---")
    for i, doc in enumerate(retrieved):
        text = doc.get("text") or ""
        preview = text if len(text) <= 400 else text[:400] + "…"
        print(f"[{i}] documentId={doc.get('documentId')} source={doc.get('source')}")
        print(f"    text={preview}")

    assert acl_user, "expected context_acl_user / ACL email"
    assert answer.strip() or kb_count, "expected answer or ACL KB hits"
    assert citations or retrieved, "expected citations or retrievedContext"
    assert kb_count > 0, (
        "expected ACL Managed KB hits via userContext; "
        f"acl_user={acl_user!r} returned 0. Check ACL Name / ingestion."
    )
    acl_texts = [
        (doc.get("text") or "")
        for doc in retrieved
        if doc.get("source") == "bedrock_retrieve_acl"
    ]
    joined = "\n".join(acl_texts).lower()
    assert "entra" in joined or "azure" in joined or "microsoft" in joined, (
        "expected Entra/Azure-related text in ACL KB retrieve results"
    )
    return out


def main() -> int:
    try:
        test_agentic_retrieve_with_acl()
    except Exception as exc:
        print(f"FAILED: {type(exc).__name__}: {exc}", file=sys.stderr)
        return 1
    print("OK")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
