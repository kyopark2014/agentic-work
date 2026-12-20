"""Per-user settings (the former ``{user}/settings.json``) in DynamoDB.

The file lived under the session-storage mount, which every user's
code-executing agent can read and write; a user could rewrite another user's
default ``mcp_servers`` / ``skills``. The record now lives in a table that only
the ECS task role can reach (the AgentCore runtime role has no access).

One item per user: ``{user_id, provider="settings", data=<json>}`` in the same
table as the OAuth tokens (``{project}-oauth-tokens``). A legacy
``settings.json`` is migrated lazily on first read: copied into the table, then
renamed to ``settings.json.migrated`` so a failed write never loses data.
"""

from __future__ import annotations

import json
import logging
import os
from typing import Any, Optional

try:
    from application import oauth_token_store
except ImportError:  # pragma: no cover
    import oauth_token_store  # type: ignore

logger = logging.getLogger("user_settings_store")

PROVIDER = "settings"


def get(user_id: str) -> Optional[dict[str, Any]]:
    """Return the stored settings dict, or None when the user has none yet."""
    return oauth_token_store.get(user_id, PROVIDER)


def put(user_id: str, data: dict[str, Any]) -> None:
    oauth_token_store.put(user_id, PROVIDER, data)


def delete(user_id: str) -> None:
    oauth_token_store.delete(user_id, PROVIDER)


def migrate_legacy_file(user_id: str, path: str) -> Optional[dict[str, Any]]:
    """Copy a legacy settings.json into the table and retire the file."""
    if not os.path.isfile(path):
        return None
    try:
        with open(path, "r", encoding="utf-8") as f:
            raw = json.load(f)
    except (OSError, json.JSONDecodeError) as exc:
        logger.warning("Failed to read legacy settings file %s: %s", path, exc)
        return None
    if not isinstance(raw, dict):
        return None
    put(user_id, raw)
    logger.info("Migrated settings for %s into DynamoDB", user_id)
    try:
        os.replace(path, path + ".migrated")
    except OSError as exc:
        logger.warning("Could not retire legacy settings file %s: %s", path, exc)
    return raw
