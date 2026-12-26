"""Failed MCP servers are retried after a cooldown instead of pinning the cached agent."""
import importlib
import types

import pytest


@pytest.fixture
def chat_mod(monkeypatch):
    # chat.py imports heavy deps at module load; only the retry helper is under test.
    src = open(__file__.replace("test_mcp_retry.py", "chat.py"), encoding="utf-8").read()
    helper_start = src.index("def _failed_servers_due_for_retry")
    helper_end = src.index("def _notion_mcp_requested")
    ns = {"time": importlib.import_module("time")}
    exec(
        "_failed_mcp_servers = {}\n_MCP_RETRY_COOLDOWN_SECONDS = 60.0\n"
        + src[helper_start:helper_end],
        ns,
    )
    mod = types.SimpleNamespace(**ns)
    return mod


def test_no_failures_means_no_retry(chat_mod):
    assert chat_mod._failed_servers_due_for_retry(["gmail"]) == []


def test_retry_waits_for_cooldown(chat_mod):
    t = chat_mod.time.monotonic()
    chat_mod._failed_mcp_servers["gmail"] = t  # just failed
    assert chat_mod._failed_servers_due_for_retry(["gmail"]) == []
    chat_mod._failed_mcp_servers["gmail"] = t - 61  # cooldown passed
    assert chat_mod._failed_servers_due_for_retry(["gmail"]) == ["gmail"]


def test_only_selected_servers_are_retried(chat_mod):
    chat_mod._failed_mcp_servers["gmail"] = chat_mod.time.monotonic() - 120
    assert chat_mod._failed_servers_due_for_retry(["drive", "use-vault"]) == []
    assert chat_mod._failed_servers_due_for_retry(["GMAIL"]) == ["gmail"]
