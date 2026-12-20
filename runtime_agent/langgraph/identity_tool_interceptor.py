"""Bind per-user MCP tool identity to the authenticated session.

The model controls tool arguments, so a prompt injection can make it pass any
``actor_id`` / ``user_id``. For tools that use that argument as the data owner
or ACL principal (wikis, aws-context), always overwrite it with the user id
the runtime received from the authenticated web tier, and fail closed when
there is none.
"""

from __future__ import annotations

import logging
from typing import Any

logger = logging.getLogger("identity-interceptor")

_UNSET_USER_IDS = {"", "agent", "default"}

_current_user_id: str = ""


def set_current_user_id(user_id: str | None) -> None:
    """Called by chat.update() with the userId from the invocation payload."""
    global _current_user_id
    _current_user_id = (user_id or "").strip()


def get_current_user_id() -> str:
    return _current_user_id


# tool-name matcher -> argument that carries the owner / ACL principal
_WIKI_TOOLS = {"recall_wiki", "save_to_wiki"}
_AWS_CONTEXT_TOOLS = {
    "context_search",
    "context_kb_retrieve",
    "context_agentic_retrieve",
}


def _is_wiki_tool(name: str) -> bool:
    return name in _WIKI_TOOLS or name.startswith("wiki_")


def _is_aws_context_acl_tool(name: str) -> bool:
    return name in _AWS_CONTEXT_TOOLS


def _bind(arg_name: str):
    def sanitize(tool_name: str, args: dict[str, Any]) -> dict[str, Any]:
        uid = get_current_user_id()
        if uid.lower() in _UNSET_USER_IDS:
            raise PermissionError(
                f"{tool_name}: no authenticated user for this request; refusing."
            )
        supplied = args.get(arg_name)
        if supplied and str(supplied).strip() != uid:
            logger.warning(
                "%s: overriding model-supplied %s=%r with session user",
                tool_name,
                arg_name,
                supplied,
            )
        return {**args, arg_name: uid}

    return sanitize


def register_identity_sanitizers(register) -> None:
    register(_is_wiki_tool, _bind("actor_id"))
    register(_is_aws_context_acl_tool, _bind("user_id"))
