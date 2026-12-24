"""_find_agent_runtime_arn calls ListAgentRuntimes once per (region, names)."""
import mcp_config


class _FakeClient:
    def __init__(self, calls, runtimes, fail=False):
        self.calls, self.runtimes, self.fail = calls, runtimes, fail

    def list_agent_runtimes(self, **kwargs):
        self.calls.append(kwargs)
        if self.fail:
            raise RuntimeError("throttled")
        return {"agentRuntimes": self.runtimes}


def _patch(monkeypatch, runtimes, fail=False):
    calls = []
    monkeypatch.setattr(mcp_config, "_RUNTIME_ARN_CACHE", {})
    monkeypatch.setattr(
        mcp_config.boto3, "client", lambda *a, **k: _FakeClient(calls, runtimes, fail)
    )
    return calls


RT = [{"agentRuntimeName": "agentic_work_context-V9", "agentRuntimeArn": "arn:x:ctx"}]


def test_lookup_is_cached(monkeypatch):
    calls = _patch(monkeypatch, RT)
    for _ in range(3):
        assert mcp_config._find_aws_context_runtime_arn("us-west-2") == "arn:x:ctx"
    assert len(calls) == 1


def test_cache_is_per_region_and_names(monkeypatch):
    calls = _patch(monkeypatch, RT)
    assert mcp_config._find_aws_context_runtime_arn("us-west-2") == "arn:x:ctx"
    assert mcp_config._find_aws_context_runtime_arn("us-east-1") == "arn:x:ctx"
    assert mcp_config._find_agent_runtime_arn("us-west-2", ("nope",)) is None
    assert len(calls) == 3


def test_failures_and_misses_are_not_cached(monkeypatch):
    calls = _patch(monkeypatch, [], fail=True)
    assert mcp_config._find_aws_context_runtime_arn("us-west-2") is None
    assert mcp_config._find_aws_context_runtime_arn("us-west-2") is None
    assert len(calls) == 2
