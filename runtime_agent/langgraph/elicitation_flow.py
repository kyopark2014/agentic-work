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


# Choices Google uses in its approval forms (Gmail send_message etc.).
_ALLOW_PREFERENCE = ("ALLOW_ONCE",)
_DENY_PREFERENCE = ("DENY_ONCE",)


def _pick_enum(schema: dict, action: str) -> dict[str, str]:
    """Fill the required enum fields of a form request.

    Approve takes the one-time choice (never an "always allow" one); decline
    takes the one-time deny. Fields without a known choice are left out.
    """
    content: dict[str, str] = {}
    props = (schema or {}).get("properties") or {}
    prefer = _ALLOW_PREFERENCE if action == "accept" else _DENY_PREFERENCE
    for name, spec in props.items():
        options = spec.get("enum") if isinstance(spec, dict) else None
        if not options:
            continue
        choice = next((o for o in prefer if o in options), None)
        if choice is None:
            if action == "accept":
                continue  # no safe one-time option: do not guess
            choice = next((o for o in options if str(o).startswith("DENY")), None)
        if choice is not None:
            content[name] = choice
    return content


def _answer_for(req: dict, action: str, content: dict | None) -> dict[str, Any]:
    answer: dict[str, Any] = {"action": action}
    filled = _pick_enum(req.get("requested_schema") or {}, action)
    if action == "accept" and isinstance(content, dict):
        filled = {**filled, **content}
    if action == "accept":
        if filled:
            answer["content"] = filled
    elif filled:
        # A server that insists on a form answer gets an explicit deny.
        answer = {"action": "accept", "content": filled}
    return answer


def build_resume(
    pending: list[tuple[str | None, dict]],
    action: str,
    content: dict | None = None,
) -> dict[str, Any]:
    """Resume value that answers every waiting request with the user's action."""
    if action not in VALID_ACTIONS:
        raise ValueError(f"invalid elicitation action: {action!r}")
    resume: dict[str, Any] = {}
    for interrupt_id, value in pending:
        responses = {
            str(req.get("key")): _answer_for(req, action, content)
            for req in value.get("requests") or []
            if isinstance(req, dict) and req.get("key") is not None
        }
        resume[interrupt_id or "__single__"] = {"responses": responses}
    if len(resume) == 1 and "__single__" in resume:
        return resume["__single__"]
    return resume


# Tools whose elicitation must reach a human. Everything else is approved
# automatically (the user allowed non-destructive Calendar writes without confirmation).
CONFIRM_TOOL_PREFIXES = ("delete",)  # sending mail is allowed without asking


def requires_user_confirmation(value: dict) -> bool:
    name = str(value.get("tool_name") or "").lower()
    return any(name.startswith(p) or f"_{p}" in name for p in CONFIRM_TOOL_PREFIXES)


def all_auto_approvable(pending: list[tuple[str | None, dict]]) -> bool:
    return bool(pending) and not any(requires_user_confirmation(v) for _, v in pending)
