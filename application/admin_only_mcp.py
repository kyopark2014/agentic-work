"""MCP servers that only administrators may use.

``use-aws`` is a generic boto3 proxy that runs with the shared AgentCore
runtime role, so regular users must not be able to enable it (UI list, saved
task settings, or a crafted request).
"""

from __future__ import annotations

import logging

logger = logging.getLogger("admin_only_mcp")

ADMIN_ONLY_MCP = frozenset({"use-aws", "use_aws"})


def _is_admin(user_id: str | None) -> bool:
    if not user_id:
        return False
    try:
        from application.api.routes_admin import is_admin_user
        from application.api.routes_auth import _env_bypass_flag
    except ImportError:
        from routes_admin import is_admin_user  # type: ignore
        from routes_auth import _env_bypass_flag  # type: ignore
    # Local development (ALLOW_LOCAL_AUTH_BYPASS) behaves like an admin.
    return bool(is_admin_user(user_id) or _env_bypass_flag())


def restrict_admin_only_mcp(servers: list[str] | None, user_id: str | None) -> list[str]:
    """Drop admin-only MCP servers unless ``user_id`` is an administrator."""
    items = list(servers or [])
    if _is_admin(user_id):
        return items
    kept = [s for s in items if str(s).strip().lower() not in ADMIN_ONLY_MCP]
    if len(kept) != len(items):
        logger.warning("Removed admin-only MCP server(s) for non-admin user=%s", user_id)
    return kept
