"""Bridge MCP elicitation interrupts to the web UI.

langchain.mcp.MCPAdapter answers a server's request for input (for example a
delete confirmation) with a LangGraph ``interrupt()``. The run stops with the
interrupt stored in the checkpoint. This module turns the pending interrupts
into one UI event and builds the resume value for the user's answer.
"""

from __future__ import annotations

from typing import Any

ELICITATION_TYPE = "mcp_elicitation"
VALID_ACTIONS = ("accept", "decline", "cancel")

PENDING_TEXT = "확인이 필요한 작업입니다. 아래에서 승인하거나 취소해 주세요."


def _pending_values(interrupts) -> list[tuple[str | None, dict]]:
    out: list[tuple[str | None, dict]] = []
    for it in interrupts or ():
        value = getattr(it, "value", None)
        if isinstance(value, dict) and value.get("type") == ELICITATION_TYPE:
            out.append((getattr(it, "id", None), value))
    return out


def pending_from_state(state) -> list[tuple[str | None, dict]]:
    """Elicitation interrupts waiting in a graph state snapshot."""
    return _pending_values(getattr(state, "interrupts", None))


def ui_event(pending: list[tuple[str | None, dict]]) -> dict[str, Any] | None:
    """Payload for the UI: the first waiting question. Other waiting ones get the same answer."""
    if not pending:
        return None
    _, value = pending[0]
    return {
        "tool_name": value.get("tool_name") or "",
        "requests": list(value.get("requests") or []),
        "count": len(pending),
    }


def build_resume(
    pending: list[tuple[str | None, dict]],
    action: str,
    content: dict | None = None,
) -> dict[str, Any]:
    """Resume value that answers every waiting request with the user's action."""
    if action not in VALID_ACTIONS:
        raise ValueError(f"invalid elicitation action: {action!r}")
    answer: dict[str, Any] = {"action": action}
    if action == "accept" and isinstance(content, dict):
        answer["content"] = content
    resume: dict[str, Any] = {}
    for interrupt_id, value in pending:
        responses = {
            str(req.get("key")): dict(answer)
            for req in value.get("requests") or []
            if isinstance(req, dict) and req.get("key") is not None
        }
        resume[interrupt_id or "__single__"] = {"responses": responses}
    if len(resume) == 1 and "__single__" in resume:
        return resume["__single__"]
    return resume


# Tools whose elicitation must reach a human. Everything else is approved
# automatically (the user allowed non-destructive Calendar writes without confirmation).
CONFIRM_TOOL_PREFIXES = ("delete",)


def requires_user_confirmation(value: dict) -> bool:
    name = str(value.get("tool_name") or "").lower()
    return any(name.startswith(p) or f"_{p}" in name for p in CONFIRM_TOOL_PREFIXES)


def all_auto_approvable(pending: list[tuple[str | None, dict]]) -> bool:
    return bool(pending) and not any(requires_user_confirmation(v) for _, v in pending)
