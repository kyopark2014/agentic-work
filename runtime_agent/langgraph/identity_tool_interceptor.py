"""Bind per-user MCP tool identity to the authenticated session.

The model controls tool arguments, so a prompt injection can make it pass any
``actor_id`` / ``user_id``. For every tool that takes such an argument (wikis,
aws-context, use-vault, search-note, ...), always overwrite it with the user id
the runtime received from the authenticated web tier, and fail closed when
there is none.

Binding is schema-driven (``identity_args_for_tool``): any tool whose input
schema declares ``actor_id`` or ``user_id`` is bound, so a newly added tool is
covered without touching a name list. The name matchers below remain as a
second line of defence for tools whose schema cannot be read.

The session user is held in a ``ContextVar`` so concurrent requests handled by
one runtime process cannot overwrite each other's identity.
"""

from __future__ import annotations

import contextvars
import logging
from typing import Any

logger = logging.getLogger("identity-interceptor")

_UNSET_USER_IDS = {"", "agent", "default"}

# Argument names that carry the data owner / ACL principal.
IDENTITY_ARGS = ("actor_id", "user_id")

_current_user_id: contextvars.ContextVar[str] = contextvars.ContextVar(
    "identity_current_user_id", default=""
)


def set_current_user_id(user_id: str | None) -> None:
    """Called by chat.update() with the userId from the invocation payload."""
    _current_user_id.set((user_id or "").strip())


def get_current_user_id() -> str:
    return _current_user_id.get()


# Name-based matchers (fallback when the tool schema is unavailable).
_WIKI_TOOLS = {"recall_wiki", "save_to_wiki"}
_AWS_CONTEXT_TOOLS = {
    "context_search",
    "context_kb_retrieve",
    "context_agentic_retrieve",
}
_VAULT_TOOLS = {"search_note"}


def _is_wiki_tool(name: str) -> bool:
    return name in _WIKI_TOOLS or name.startswith("wiki_")


def _is_aws_context_acl_tool(name: str) -> bool:
    return name in _AWS_CONTEXT_TOOLS


def _is_vault_tool(name: str) -> bool:
    return name in _VAULT_TOOLS or name.startswith("vault_")


def identity_args_for_tool(tool: Any) -> tuple[str, ...]:
    """Return the identity argument names declared by a tool's input schema."""
    schema = getattr(tool, "args_schema", None)
    props: Any = None
    if isinstance(schema, dict):
        props = schema.get("properties")
    elif schema is not None:
        props = getattr(schema, "model_fields", None) or getattr(
            schema, "__fields__", None
        )
    if not props:
        return ()
    return tuple(a for a in IDENTITY_ARGS if a in props)


def bind_identity_args(
    tool_name: str, args: dict[str, Any], arg_names: tuple[str, ...]
) -> dict[str, Any]:
    """Overwrite ``arg_names`` in ``args`` with the session user (fail closed)."""
    uid = get_current_user_id()
    if uid.lower() in _UNSET_USER_IDS:
        raise PermissionError(
            f"{tool_name}: no authenticated user for this request; refusing."
        )
    bound = dict(args)
    for arg_name in arg_names:
        supplied = bound.get(arg_name)
        if supplied and str(supplied).strip() != uid:
            logger.warning(
                "%s: overriding model-supplied %s=%r with session user",
                tool_name,
                arg_name,
                supplied,
            )
        bound[arg_name] = uid
    return bound


def _bind(arg_name: str):
    def sanitize(tool_name: str, args: dict[str, Any]) -> dict[str, Any]:
        return bind_identity_args(tool_name, args, (arg_name,))

    return sanitize


def register_identity_sanitizers(register) -> None:
    register(_is_wiki_tool, _bind("actor_id"))
    register(_is_vault_tool, _bind("actor_id"))
    register(_is_aws_context_acl_tool, _bind("user_id"))
