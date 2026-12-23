"""ACL defaults ON and KB retrieval fails closed without a verified user."""

from __future__ import annotations

import importlib.util
from pathlib import Path

import pytest

_CLIENT_PATH = Path(__file__).resolve().parent / "context_client.py"
_SPEC = importlib.util.spec_from_file_location("aws_context_client", _CLIENT_PATH)
assert _SPEC and _SPEC.loader
_client = importlib.util.module_from_spec(_SPEC)
_SPEC.loader.exec_module(_client)


_BASE_CFG = {
    "knowledge_base_id": "kb-test-1234",
    "agent_context_id": "ac-test-1234",
    "region": "us-west-2",
}


@pytest.fixture
def no_acl_override(monkeypatch):
    monkeypatch.delenv("CONTEXT_ACL_ENABLED", raising=False)
    monkeypatch.delenv("CONTEXT_ALLOW_DEFAULT_ACL_USER", raising=False)
    monkeypatch.setattr(_client, "load_config", lambda: dict(_BASE_CFG))
    parent = _client._REPO_ROOT / "aws_context_config.json"
    if parent.is_file():
        monkeypatch.setattr(_client, "_REPO_ROOT", _client._ROOT)
    return _BASE_CFG


def test_acl_defaults_on_when_unconfigured(no_acl_override):
    assert _client.is_acl_enabled(no_acl_override) is True


def test_kb_retrieve_refuses_without_verified_user(no_acl_override, monkeypatch):
    def _must_not_be_called(*_a, **_kw):
        raise AssertionError("bedrock_runtime_client must not be called")

    monkeypatch.setattr(_client, "bedrock_runtime_client", _must_not_be_called)
    with pytest.raises(RuntimeError) as exc:
        _client.kb_retrieve("marker-secret-zeta", user_id=None)
    assert "ACL user" in str(exc.value)


def test_search_supplement_skipped_without_verified_user(
    no_acl_override, monkeypatch
):
    class _Ctx:
        def search_agent_context(self, **_kw):
            return {"items": []}

    monkeypatch.setattr(_client, "context_client", lambda *a, **kw: _Ctx())

    def _must_not_be_called(*_a, **_kw):
        raise AssertionError("bedrock_runtime_client must not be called")

    monkeypatch.setattr(_client, "bedrock_runtime_client", _must_not_be_called)

    out = _client.search("marker-secret-zeta", user_id=None)
    assert out["kbItems"] == []
    assert out["acl_enabled"] is True
    assert out["acl_user"] is None


def test_kb_retrieve_binds_user_context_for_verified_user(
    no_acl_override, monkeypatch
):
    captured: dict = {}

    class _Bedrock:
        def retrieve(self, **kwargs):
            captured.update(kwargs)
            return {
                "retrievalResults": [
                    {
                        "content": {"text": "hello"},
                        "location": {"s3Location": {"uri": "doc-key-1"}},
                        "metadata": {},
                    }
                ]
            }

    monkeypatch.setattr(_client, "bedrock_runtime_client", lambda *a, **kw: _Bedrock())

    acl_email = "alice@example.test"
    out = _client.kb_retrieve("marker-secret-zeta", user_id=acl_email, max_results=3)
    assert captured["knowledgeBaseId"] == "kb-test-1234"
    assert captured["userContext"] == {"userId": acl_email}
    assert captured["retrievalQuery"] == {"text": "marker-secret-zeta"}
    assert out["acl_user"] == acl_email
    assert len(out["items"]) == 1
