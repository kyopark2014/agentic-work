"""Sidecar ``.md.metadata.json`` helpers for Knowledge Wiki pages."""

from __future__ import annotations

from datetime import datetime, timezone
from typing import Any, Sequence


def _metadata_attr(
    type_name: str,
    *,
    string_value: str | None = None,
    string_list_value: list[str] | None = None,
    number_value: int | float | None = None,
    include_for_embedding: bool = False,
) -> dict[str, Any]:
    value: dict[str, Any] = {"type": type_name}
    if string_value is not None:
        value["stringValue"] = string_value
    if string_list_value is not None:
        value["stringListValue"] = string_list_value
    if number_value is not None:
        value["numberValue"] = number_value
    return {
        "value": value,
        "includeForEmbedding": include_for_embedding,
    }


def build_metadata_document(
    *,
    owners: Sequence[str],
    original_url: str,
    team: str = "default",
    is_confidential: bool = False,
    created_time: int | float | None = None,
) -> dict[str, Any]:
    """Return filter-friendly metadata sidecar (KB-compatible shape)."""
    owner_list = [o.strip() for o in owners if o and str(o).strip()]
    if not owner_list:
        raise ValueError("At least one owner is required")
    if created_time is None:
        created_time = int(datetime.now(timezone.utc).timestamp())
    else:
        created_time = int(created_time)

    return {
        "metadataAttributes": {
            "owner": _metadata_attr(
                "STRING_LIST",
                string_list_value=owner_list,
                include_for_embedding=False,
            ),
            "team": _metadata_attr(
                "STRING",
                string_value=team,
                include_for_embedding=False,
            ),
            "created_time": _metadata_attr(
                "NUMBER",
                number_value=created_time,
                include_for_embedding=False,
            ),
            "is_confidential": _metadata_attr(
                "STRING",
                string_value="true" if is_confidential else "false",
                include_for_embedding=False,
            ),
            "original_url": _metadata_attr(
                "STRING",
                string_value=original_url,
                include_for_embedding=False,
            ),
        }
    }
