"""Measure how client-side tool search interacts with Bedrock prompt caching.

Calls the real Bedrock API (ChatBedrock + the same cache_control the Claude path
in langgraph_agent.call_model uses). Three scenarios, each with its own cold
cache (unique nonce in the system prompt):

  A  all tools bound (current behaviour)            : create -> read -> read
  B  tool search on, nothing loaded                  : create -> read -> read
  C  tool search on, tools loaded at call 2          : create -> (tools change) -> ...

Usage:
  cd runtime_agent/langgraph
  python test_tool_search_caching.py
  python test_tool_search_caching.py --model-id us.anthropic.claude-sonnet-5 --region us-west-2

This is a manual probe, not a unit test: it makes 9 real Bedrock calls. It
defines no ``test_*`` functions, so pytest collects nothing from it.
"""

from __future__ import annotations

import argparse
import os
import sys
import uuid

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

from langchain_core.messages import AIMessage, HumanMessage, ToolMessage
from langchain_core.tools import StructuredTool

import langgraph_agent as lg
import test_prompt_caching as pc
import tool_search as ts

# server -> tool names (counts follow the real servers; descriptions are synthetic)
FAKE_SERVERS = {
    "use-vault": [
        "vault_append", "vault_backlinks", "vault_delete", "vault_graph", "vault_health",
        "vault_list", "vault_mkdir", "vault_read", "vault_rebuild", "vault_rename",
        "vault_search", "vault_str_replace", "vault_tree", "vault_upload", "vault_write",
    ],
    "knowledge-wiki": [
        "wiki_search", "wiki_read", "wiki_list", "wiki_links", "wiki_tags",
        "wiki_recent", "wiki_stats", "wiki_export",
    ],
    "agentic-work-context": [
        "context_search", "context_read", "context_list", "context_sql", "context_schema",
        "context_sources",
    ],
    "clinicaltrial": [
        "ct_search", "ct_get_study", "ct_conditions", "ct_interventions", "ct_sponsors",
        "ct_locations",
    ],
    "pubmed": ["pubmed_search", "pubmed_fetch", "pubmed_related", "pubmed_cited_by", "pubmed_mesh"],
    "arxiv": ["arxiv_search", "arxiv_get", "arxiv_categories", "arxiv_recent"],
}


def _fake_tool(name: str, server: str) -> StructuredTool:
    def fn(**kwargs) -> str:  # never executed
        return name

    desc = (
        f"{name.replace('_', ' ')} for the {server} server. Accepts a free-text query "
        f"and optional filters, returns structured results with identifiers, titles, "
        f"snippets and metadata. Use this when the user asks about {server} content; "
        f"prefer narrow queries and set limit to keep results small."
    )
    return StructuredTool.from_function(
        func=fn,
        name=name,
        description=desc,
        args_schema={
            "type": "object",
            "properties": {
                "query": {"type": "string", "description": "Free-text search query."},
                "path": {"type": "string", "description": "Optional path or identifier."},
                "limit": {"type": "integer", "description": "Maximum number of results."},
            },
            "required": ["query"],
        },
    )


def _all_tools() -> tuple[list, dict[str, str]]:
    tools = list(pc._build_tools())
    tool_servers: dict[str, str] = {}
    for server, names in FAKE_SERVERS.items():
        for n in names:
            tools.append(_fake_tool(n, server))
            tool_servers[n] = server
    return tools, tool_servers


def _model(model_id: str, region: str, tools: list):
    chat_model = pc._build_chatbedrock(model_id, region)
    return chat_model.bind_tools(tools).bind(cache_control=lg.PROMPT_CACHE_CONTROL)


def _ai_call(name: str, args: dict, call_id: str) -> AIMessage:
    return AIMessage(
        content="",
        tool_calls=[{"name": name, "args": args, "id": call_id, "type": "tool_call"}],
    )


def _run(label: str, steps: list[tuple[list, list]], model_id: str, region: str) -> list:
    """steps: [(tools, messages_after_system), ...] -> list[CacheStats]"""
    out = []
    for i, (tools, msgs) in enumerate(steps, 1):
        model = _model(model_id, region, tools)
        r = model.invoke(msgs)
        s = pc._extract_cache_stats(f"{label}-call{i}", r)
        s_tools = f"tools={len(tools)}"
        print(f"  {s_tools:<9}", end="")
        pc._print_stats(s)
        out.append(s)
    return out


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--model-id", default=pc.DEFAULT_CLAUDE_MODEL)
    ap.add_argument("--region", default=None)
    args = ap.parse_args()
    region = args.region or pc._load_region()

    # Set here, not at import, so collecting this module never changes other tests.
    os.environ.setdefault("TOOL_SEARCH_ENABLED", "1")
    os.environ.setdefault("TOOL_SEARCH_MIN_DEFERRED", "5")

    system_base = pc._build_system_prompt(pc.DEFAULT_SKILLS)
    all_tools, tool_servers = _all_tools()

    ts_tools, ts_cfg, hint = ts.apply(all_tools, tool_servers)
    assert ts_cfg is not None, "tool search did not activate; lower TOOL_SEARCH_MIN_DEFERRED"
    core_view = ts.visible_tools(ts_tools, ts_cfg, [])
    loaded = ["vault_read", "vault_write", "vault_search"]
    loaded_view = ts.visible_tools(ts_tools, ts_cfg, loaded)

    ser_all = ts._serialized_chars(all_tools)
    ser_core = ts._serialized_chars(core_view)
    print("=== Tool Search x Prompt Caching ===")
    print(f"region={region} model_id={args.model_id}")
    print(f"tools: all={len(all_tools)} ({ser_all} chars)  core+search={len(core_view)} ({ser_core} chars)")
    print(f"       after loading {loaded}: {len(loaded_view)} tools")
    print(f"system chars={len(system_base)} (+ tool-search hint {len(hint)} chars)")

    def system(nonce: str, with_hint: bool):
        text = system_base + (("\n" + hint) if with_hint else "")
        text += f"\n\n## Cache probe run id\n- run_id: {nonce}\n"
        return lg._system_message_with_bedrock_cache(text)

    u1 = HumanMessage(content="안녕하세요. 간단히 인사만 해주세요.")
    bash_call = _ai_call("bash", {"command": "echo hi"}, "toolu_p1")
    bash_res = ToolMessage(content="hi", tool_call_id="toolu_p1")
    bash_call2 = _ai_call("bash", {"command": "echo hi2"}, "toolu_p2")
    bash_res2 = ToolMessage(content="hi2", tool_call_id="toolu_p2")

    results = {}

    # A: everything bound, plain 3-step tool loop
    n = uuid.uuid4().hex[:8]
    sysA = system(n, with_hint=False)
    print("\n--- A. all tools bound (current) ---")
    results["A"] = _run(
        "A",
        [
            (all_tools, [sysA, u1]),
            (all_tools, [sysA, u1, bash_call, bash_res]),
            (all_tools, [sysA, u1, bash_call, bash_res, bash_call2, bash_res2]),
        ],
        args.model_id, region,
    )

    # B: tool search on, no load: tools stay the same across calls
    n = uuid.uuid4().hex[:8]
    sysB = system(n, with_hint=True)
    print("\n--- B. tool search, nothing loaded ---")
    results["B"] = _run(
        "B",
        [
            (core_view, [sysB, u1]),
            (core_view, [sysB, u1, bash_call, bash_res]),
            (core_view, [sysB, u1, bash_call, bash_res, bash_call2, bash_res2]),
        ],
        args.model_id, region,
    )

    # C: tool search on, load happens before call 2, then two more calls
    n = uuid.uuid4().hex[:8]
    sysC = system(n, with_hint=True)
    search_call = _ai_call("search_tools", {"server": "use-vault"}, "toolu_s1")
    search_res = ToolMessage(
        content=f"{ts.LOADED_MARKER} {', '.join(loaded)}\n- vault_read ...",
        tool_call_id="toolu_s1",
        name="search_tools",
    )
    vault_call = _ai_call("vault_read", {"query": "x"}, "toolu_v1")
    vault_res = ToolMessage(content="ok", tool_call_id="toolu_v1")
    print("\n--- C. tool search, tools loaded before call 2 ---")
    results["C"] = _run(
        "C",
        [
            (core_view, [sysC, u1]),
            (loaded_view, [sysC, u1, search_call, search_res]),
            (loaded_view, [sysC, u1, search_call, search_res, vault_call, vault_res]),
        ],
        args.model_id, region,
    )

    print("\n=== Summary (tokens) ===")
    print(f"{'scenario':<10}{'calls':>6}{'uncached':>10}{'cache_write':>13}{'cache_read':>12}{'total_in':>10}")
    for key, stats in results.items():
        unc = sum(s.input_tokens for s in stats)
        w = sum(s.cache_creation for s in stats)
        r = sum(s.cache_read for s in stats)
        print(f"{key:<10}{len(stats):>6}{unc:>10}{w:>13}{r:>12}{unc + w + r:>10}")

    # Relative cost (Anthropic multipliers): write 1h = 2.0x, read = 0.1x, uncached = 1.0x
    print("\nrelative input cost (uncached 1.0x, 1h write 2.0x, read 0.1x):")
    for key, stats in results.items():
        cost = sum(s.input_tokens * 1.0 + s.cache_creation * 2.0 + s.cache_read * 0.1 for s in stats)
        print(f"  {key}: {cost:,.0f} token-equivalents")


if __name__ == "__main__":
    main()
