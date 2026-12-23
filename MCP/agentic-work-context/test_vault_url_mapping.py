"""Unit tests: vault + Documents URLs avoid cowork SPA traps."""

from __future__ import annotations

import importlib.util
from pathlib import Path

_CLIENT_PATH = Path(__file__).resolve().parent / "context_client.py"
_SPEC = importlib.util.spec_from_file_location("aws_context_client", _CLIENT_PATH)
assert _SPEC and _SPEC.loader
_client = importlib.util.module_from_spec(_SPEC)
_SPEC.loader.exec_module(_client)

CFG = {
    "sharing_url": "https://cowork.my-agentic-ai.click",
    "ob_docs_url": "https://vault.my-agentic-ai.click",
    "ob_note_s3_bucket": "storage-for-ob-note-262976740991-us-west-2",
    "ob_note_s3_prefix": "kyopark2014/vault/",
}

NOTE = "Project/AWSome AI Gateway/Entra ID/Entra ID 설정.md"
S3_URI = (
    "s3://storage-for-ob-note-262976740991-us-west-2/"
    f"kyopark2014/vault/{NOTE}"
)
BROKEN_COWORK = (
    "https://cowork.my-agentic-ai.click/kyopark2014/vault/"
    "Project/AWSome%20AI%20Gateway/Entra%20ID/Entra%20ID%20%EC%84%A4%EC%A0%95.md"
)

DOC_MD_S3 = (
    "s3://storage-for-agentic-work-262976740991-us-west-2/"
    "kyopark2014/documents/projects/markdown/Bedrock_Gateway_Smart_routing.md"
)
DOC_MD_HTTP = (
    "https://cowork.my-agentic-ai.click/kyopark2014/documents/projects/markdown/"
    "Bedrock_Gateway_Smart_routing.md"
)
DOC_FLAT_MD_S3 = (
    "s3://storage-for-agentic-work-262976740991-us-west-2/"
    "kyopark2014/documents/markdown/policy.md"
)
DOC_ORIGINAL_S3 = (
    "s3://storage-for-agentic-work-262976740991-us-west-2/"
    "kyopark2014/documents/docs/policy.pdf"
)


def test_vault_s3_uri_maps_to_note_viewer():
    url = _client._s3_uri_to_http(
        S3_URI, CFG["sharing_url"], cfg=CFG
    )
    assert url is not None
    assert url.startswith("https://vault.my-agentic-ai.click/?note=")
    assert "Entra" in url
    assert "cowork.my-agentic-ai.click" not in url


def test_broken_cowork_vault_url_is_rewritten():
    url = _client._s3_uri_to_http(
        BROKEN_COWORK, CFG["sharing_url"], cfg=CFG
    )
    assert url is not None
    assert url.startswith("https://vault.my-agentic-ai.click/?note=")
    assert "cowork.my-agentic-ai.click" not in url


def test_agentic_work_docs_still_use_sharing_url():
    uri = (
        "s3://storage-for-agentic-work-262976740991-us-west-2/"
        "docs/policy.md"
    )
    url = _client._s3_uri_to_http(uri, CFG["sharing_url"], cfg=CFG)
    assert url == "https://cowork.my-agentic-ai.click/docs/policy.md"


def test_documents_projects_markdown_s3_maps_to_api_viewer():
    url = _client._s3_uri_to_http(DOC_MD_S3, CFG["sharing_url"], cfg=CFG)
    assert (
        url
        == "https://cowork.my-agentic-ai.click/api/documents/"
        "Bedrock_Gateway_Smart_routing.md/markdown"
    )


def test_documents_projects_markdown_http_spa_trap_rewritten():
    url = _client._s3_uri_to_http(DOC_MD_HTTP, CFG["sharing_url"], cfg=CFG)
    assert (
        url
        == "https://cowork.my-agentic-ai.click/api/documents/"
        "Bedrock_Gateway_Smart_routing.md/markdown"
    )


def test_documents_flat_markdown_s3_maps_to_api_viewer():
    url = _client._s3_uri_to_http(DOC_FLAT_MD_S3, CFG["sharing_url"], cfg=CFG)
    assert (
        url
        == "https://cowork.my-agentic-ai.click/api/documents/policy.md/markdown"
    )


def test_documents_original_docs_maps_to_pdf_viewer():
    url = _client._s3_uri_to_http(DOC_ORIGINAL_S3, CFG["sharing_url"], cfg=CFG)
    assert (
        url
        == "https://cowork.my-agentic-ai.click/api/documents/policy.pdf/pdf"
    )


if __name__ == "__main__":
    test_vault_s3_uri_maps_to_note_viewer()
    test_broken_cowork_vault_url_is_rewritten()
    test_agentic_work_docs_still_use_sharing_url()
    test_documents_projects_markdown_s3_maps_to_api_viewer()
    test_documents_projects_markdown_http_spa_trap_rewritten()
    test_documents_flat_markdown_s3_maps_to_api_viewer()
    test_documents_original_docs_maps_to_pdf_viewer()
    print("ok")
