"""Conversation content must not reach CloudWatch, and the runtime role must not read logs."""

import ast
import os
import re

HERE = os.path.dirname(os.path.abspath(__file__))


def _read(name):
    with open(os.path.join(HERE, name), encoding="utf-8") as f:
        return f.read()


def _summarize():
    tree = ast.parse(_read("langgraph_agent.py"))
    fn = next(n for n in tree.body if isinstance(n, ast.FunctionDef) and n.name == "_summarize_for_log")
    ns = {}
    exec(compile(ast.Module([fn], []), "x", "exec"), ns)
    return ns["_summarize_for_log"]


def test_summary_never_echoes_content():
    out = _summarize()("ZX-CANARY-4711 secret prompt")
    assert "ZX-CANARY-4711" not in out
    assert "len=" in out and "sha256=" in out


def test_raw_content_log_lines_are_gone():
    agent = _read("langgraph_agent.py")
    assert 'logger.info(f"last message: {last_message}")' not in agent
    assert 'logger.info(f"response of call_model: {response}")' not in agent
    assert "bash: {command}" not in agent
    assert 'logger.info(f"query: {query}")' not in _read("agent.py")


def test_runtime_role_has_no_cross_tenant_log_read():
    inst = _read("installer.py")
    assert "QaAdviserLogsRead" not in inst
    assert not re.search(r"logs:(FilterLogEvents|GetLogEvents|StartLiveTail)", inst)
