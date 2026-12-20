"""Common MCP tool argument interceptors.

Apply registered sanitizers before tool invoke. Tool-specific rules live in
their own modules and register via ``register_tool_arg_sanitizer``.
"""

from __future__ import annotations

import logging
from collections.abc import Callable
from typing import Any

logger = logging.getLogger("tool-interceptor")

ToolArgSanitizer = Callable[[str, dict[str, Any]], dict[str, Any]]
ToolNameMatcher = Callable[[str], bool]

_SANITIZERS: list[tuple[ToolNameMatcher, ToolArgSanitizer]] = []


def register_tool_arg_sanitizer(
    match: ToolNameMatcher,
    sanitize: ToolArgSanitizer,
) -> None:
    """Register a sanitizer applied when ``match(tool_name)`` is true."""
    _SANITIZERS.append((match, sanitize))


def sanitize_tool_args(tool_name: str, args: dict[str, Any]) -> dict[str, Any]:
    """Run all matching sanitizers in registration order."""
    sanitized = args
    for match, sanitize in _SANITIZERS:
        if match(tool_name):
            sanitized = sanitize(tool_name, sanitized)
    return sanitized


def _sanitize_args(
    name: str, args: dict[str, Any], identity_args: tuple[str, ...]
) -> dict[str, Any]:
    args = sanitize_tool_args(name, args)
    if identity_args:
        # Schema-driven: any tool declaring actor_id/user_id is bound to the
        # authenticated session user, whatever its name.
        from identity_tool_interceptor import bind_identity_args

        args = bind_identity_args(name, args, identity_args)
    return args


def _sanitize_input(
    name: str, input: Any, identity_args: tuple[str, ...] = ()
) -> Any:
    """Sanitize tool arguments for both invocation shapes.

    LangGraph ``ToolNode`` calls ``tool.ainvoke({"name", "args", "id",
    "type": "tool_call"})``; direct callers pass the bare argument dict. The
    sanitizers must see the arguments in both cases.
    """
    if not isinstance(input, dict):
        return input
    if input.get("type") == "tool_call" and isinstance(input.get("args"), dict):
        return {
            **input,
            "args": _sanitize_args(name, input["args"], identity_args),
        }
    return _sanitize_args(name, input, identity_args)


def wrap_mcp_tools(tools: list) -> list:
    """Wrap tools so registered sanitizers run before invoke/ainvoke.

    Replaces langchain_mcp_adapters tool_interceptors (removed with MCPAdapter).
    Tools with no matching sanitizer are returned unchanged.

    StructuredTool (Pydantic) rejects plain ``tool.ainvoke = ...`` with
    ``object has no field "ainvoke"``, which previously aborted the whole
    Tavily MCP server load. Use ``object.__setattr__`` and fall back to the
    unwrapped tool if patching still fails.
    """
    from identity_tool_interceptor import identity_args_for_tool

    wrapped: list = []
    for tool in tools:
        name = getattr(tool, "name", "") or ""
        identity_args = identity_args_for_tool(tool)
        if not identity_args and not any(match(name) for match, _ in _SANITIZERS):
            wrapped.append(tool)
            continue

        original_ainvoke = tool.ainvoke
        original_invoke = tool.invoke

        async def ainvoke(
            input,
            config=None,
            *,
            _name=name,
            _ids=identity_args,
            _orig=original_ainvoke,
            **kwargs,
        ):
            input = _sanitize_input(_name, input, _ids)
            return await _orig(input, config=config, **kwargs)

        def invoke(
            input,
            config=None,
            *,
            _name=name,
            _ids=identity_args,
            _orig=original_invoke,
            **kwargs,
        ):
            input = _sanitize_input(_name, input, _ids)
            return _orig(input, config=config, **kwargs)

        try:
            # Pydantic BaseModel/StructuredTool blocks normal attribute sets.
            object.__setattr__(tool, "ainvoke", ainvoke)
            object.__setattr__(tool, "invoke", invoke)
        except Exception as e:
            logger.warning(
                "tool interceptor wrap skipped for %s (%s); using unwrapped tool",
                name,
                e,
            )
        wrapped.append(tool)
    return wrapped


def _register_builtin_sanitizers() -> None:
    from tavily_tool_interceptor import sanitize_tavily_tool_args

    register_tool_arg_sanitizer(
        lambda name: name.startswith("tavily_"),
        sanitize_tavily_tool_args,
    )
    from identity_tool_interceptor import register_identity_sanitizers

    register_identity_sanitizers(register_tool_arg_sanitizer)


_register_builtin_sanitizers()
