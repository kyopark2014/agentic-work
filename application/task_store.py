"""Task/message/login store backed by DynamoDB.

Tables (names derive from the project name; override with env vars):

* ``{project}-tasks``                PK ``user_id``, SK ``task_id``
                                      Google-login allowlist lives here too:
                                      ``user_id=APP#allowlist``, ``task_id=META#ids``
* ``{project}-messages``             PK ``task_id``, SK ``message_id``,
                                      LSI ``task_id-created_at-index`` (chronological order)
* ``{project}-login-events``         PK ``user_id``, SK ``sk`` (``logged_at#id``)

Every write is a single-item, field-level operation, so concurrent ECS tasks (or the
same user on several machines) can no longer overwrite each other with a stale
whole-file copy the way the former per-user SQLite files could.

Local development: set ``DYNAMODB_ENDPOINT_URL`` (``run_local.sh`` starts DynamoDB
Local) and the tables are created automatically on startup.
"""

from __future__ import annotations

import unicodedata
import json
import logging
import os
import sqlite3
import threading
import uuid
from datetime import datetime, timedelta, timezone
from typing import Any, Iterable

import boto3
from boto3.dynamodb.conditions import Key
from botocore.exceptions import ClientError

logger = logging.getLogger(__name__)

DEFAULT_MODEL = "Claude 5.0 Sonnet"
MESSAGE_STATUS_STREAMING = "streaming"
MESSAGE_STATUS_COMPLETE = "complete"

_MESSAGES_BY_CREATED_INDEX = "task_id-created_at-index"

# DynamoDB items are capped at 400 KB, but the messages table has an LSI that projects
# ALL attributes and the limit applies to the item plus its index copy (~200 KB each).
# 190 KB leaves ~10 KB for the other attributes and DynamoDB item overhead.
_MAX_ITEM_PAYLOAD_BYTES = 380_000

_local = threading.local()
_tables_ready = False
_tables_lock = threading.Lock()


# ---------------------------------------------------------------------------
# Configuration / clients
# ---------------------------------------------------------------------------


def _now_iso() -> str:
    return datetime.now(timezone.utc).isoformat()


def _app_config() -> dict[str, Any]:
    try:
        from application import utils

        cfg = utils.load_config()
        return cfg if isinstance(cfg, dict) else {}
    except Exception:
        return {}


def _project_name() -> str:
    env_name = (os.environ.get("TASK_DB_PROJECT") or "").strip()
    if env_name:
        return env_name
    name = _app_config().get("projectName")
    if isinstance(name, str) and name.strip():
        return name.strip()
    return "agentic-work"


def _region() -> str:
    return (
        os.environ.get("AWS_REGION")
        or os.environ.get("AWS_DEFAULT_REGION")
        or str(_app_config().get("region") or "").strip()
        or "us-west-2"
    )


def _endpoint_url() -> str | None:
    return (os.environ.get("DYNAMODB_ENDPOINT_URL") or "").strip() or None


def tasks_table_name() -> str:
    return (os.environ.get("TASKS_TABLE") or "").strip() or f"{_project_name()}-tasks"


def messages_table_name() -> str:
    return (os.environ.get("MESSAGES_TABLE") or "").strip() or f"{_project_name()}-messages"


def login_events_table_name() -> str:
    return (
        (os.environ.get("LOGIN_EVENTS_TABLE") or "").strip()
        or f"{_project_name()}-login-events"
    )


def _resource():
    # boto3 resources are not thread-safe; keep one per thread.
    res = getattr(_local, "resource", None)
    if res is None:
        kwargs: dict[str, Any] = {"region_name": _region()}
        endpoint = _endpoint_url()
        if endpoint:
            kwargs["endpoint_url"] = endpoint
            # DynamoDB Local accepts any credentials; make sure some exist.
            if not os.environ.get("AWS_ACCESS_KEY_ID"):
                kwargs["aws_access_key_id"] = "local"
                kwargs["aws_secret_access_key"] = "local"
        res = boto3.resource("dynamodb", **kwargs)
        _local.resource = res
    return res


def _tasks():
    return _resource().Table(tasks_table_name())


def _messages():
    return _resource().Table(messages_table_name())


def _logins():
    return _resource().Table(login_events_table_name())


ALLOWLIST_USER_ID = "APP#allowlist"
ALLOWLIST_TASK_ID = "META#ids"


def get_allowlist_ids() -> list[str] | None:
    """Return stored allowlist ids, or None when the item has not been created."""
    item = _tasks().get_item(
        Key={"user_id": ALLOWLIST_USER_ID, "task_id": ALLOWLIST_TASK_ID},
        ConsistentRead=True,
    ).get("Item")
    if not item:
        return None
    raw = item.get("ids") or []
    if not isinstance(raw, list):
        return []
    return [str(x) for x in raw if str(x).strip()]


def put_allowlist_ids(ids: list[str], *, create_only: bool = False) -> list[str]:
    """Replace the allowlist. ``create_only`` seeds only when the item is absent."""
    ordered = sorted({str(x).strip().lower() for x in ids if str(x).strip()})
    kwargs: dict[str, Any] = {
        "Item": {
            "user_id": ALLOWLIST_USER_ID,
            "task_id": ALLOWLIST_TASK_ID,
            "kind": "allowlist",
            "ids": ordered,
            "updated_at": _now_iso(),
        }
    }
    if create_only:
        kwargs["ConditionExpression"] = "attribute_not_exists(user_id)"
    _tasks().put_item(**kwargs)
    return ordered


def table_specs() -> list[dict[str, Any]]:
    """CreateTable arguments for all store tables (also used for local auto-create)."""
    return [
        {
            "TableName": tasks_table_name(),
            "AttributeDefinitions": [
                {"AttributeName": "user_id", "AttributeType": "S"},
                {"AttributeName": "task_id", "AttributeType": "S"},
            ],
            "KeySchema": [
                {"AttributeName": "user_id", "KeyType": "HASH"},
                {"AttributeName": "task_id", "KeyType": "RANGE"},
            ],
            "BillingMode": "PAY_PER_REQUEST",
        },
        {
            "TableName": messages_table_name(),
            "AttributeDefinitions": [
                {"AttributeName": "task_id", "AttributeType": "S"},
                {"AttributeName": "message_id", "AttributeType": "S"},
                {"AttributeName": "created_at", "AttributeType": "S"},
            ],
            "KeySchema": [
                {"AttributeName": "task_id", "KeyType": "HASH"},
                {"AttributeName": "message_id", "KeyType": "RANGE"},
            ],
            "LocalSecondaryIndexes": [
                {
                    "IndexName": _MESSAGES_BY_CREATED_INDEX,
                    "KeySchema": [
                        {"AttributeName": "task_id", "KeyType": "HASH"},
                        {"AttributeName": "created_at", "KeyType": "RANGE"},
                    ],
                    "Projection": {"ProjectionType": "ALL"},
                }
            ],
            "BillingMode": "PAY_PER_REQUEST",
        },
        {
            "TableName": login_events_table_name(),
            "AttributeDefinitions": [
                {"AttributeName": "user_id", "AttributeType": "S"},
                {"AttributeName": "sk", "AttributeType": "S"},
            ],
            "KeySchema": [
                {"AttributeName": "user_id", "KeyType": "HASH"},
                {"AttributeName": "sk", "KeyType": "RANGE"},
            ],
            "BillingMode": "PAY_PER_REQUEST",
        },
    ]


def ensure_tables() -> None:
    """Create any missing tables (DynamoDB Local / first run). No-op for existing tables."""
    client = _resource().meta.client
    for spec in table_specs():
        name = spec["TableName"]
        try:
            client.describe_table(TableName=name)
            continue
        except ClientError as exc:
            if exc.response["Error"]["Code"] != "ResourceNotFoundException":
                raise
        try:
            client.create_table(**spec)
            client.get_waiter("table_exists").wait(TableName=name)
            logger.info("Created DynamoDB table %s", name)
        except ClientError as exc:
            if exc.response["Error"]["Code"] != "ResourceInUseException":
                raise


def init_db() -> None:
    """Prepare the store. Auto-creates tables for DynamoDB Local or TASK_STORE_AUTO_CREATE=1."""
    global _tables_ready
    with _tables_lock:
        auto_create = bool(_endpoint_url()) or (
            os.environ.get("TASK_STORE_AUTO_CREATE", "").strip().lower() in {"1", "true", "yes", "on"}
        )
        if auto_create:
            ensure_tables()
        _tables_ready = True
    logger.info(
        "Task store using DynamoDB (tasks=%s, messages=%s, login_events=%s, endpoint=%s)",
        tasks_table_name(),
        messages_table_name(),
        login_events_table_name(),
        _endpoint_url() or "aws",
    )


# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------


def _query_all(table: Any, **kwargs: Any) -> list[dict[str, Any]]:
    items: list[dict[str, Any]] = []
    while True:
        resp = table.query(**kwargs)
        items.extend(resp.get("Items", []))
        last = resp.get("LastEvaluatedKey")
        if not last:
            return items
        kwargs["ExclusiveStartKey"] = last


def _scan_all(table: Any, **kwargs: Any) -> list[dict[str, Any]]:
    items: list[dict[str, Any]] = []
    while True:
        resp = table.scan(**kwargs)
        items.extend(resp.get("Items", []))
        last = resp.get("LastEvaluatedKey")
        if not last:
            return items
        kwargs["ExclusiveStartKey"] = last


def _normalize_task_mcp_servers(value: object) -> list[str]:
    try:
        from application import utils

        return utils._normalize_mcp_list(value)
    except Exception:
        return [str(item) for item in (value or []) if str(item).strip()]


def _is_conditional_failure(exc: ClientError) -> bool:
    return exc.response.get("Error", {}).get("Code") == "ConditionalCheckFailedException"


def _item_to_task(item: dict[str, Any]) -> dict[str, Any]:
    return {
        "id": item["task_id"],
        "user_id": item["user_id"],
        "title": item.get("title") or "New task",
        "runtime_session_id": item.get("runtime_session_id"),
        "model_name": item.get("model_name") or DEFAULT_MODEL,
        "skills": list(item.get("skills") or []),
        "mcp_servers": _normalize_task_mcp_servers(item.get("mcp_servers")),
        "guardrail_enabled": bool(item.get("guardrail_enabled", False)),
        "memory_enabled": bool(item.get("memory_enabled", True)),
        "llm_gateway_enabled": bool(item.get("llm_gateway_enabled", False)),
        "pinned": bool(item.get("pinned", False)),
        "created_at": item.get("created_at"),
        "updated_at": item.get("updated_at"),
    }


def _loads_list(raw: Any) -> list[Any]:
    if not raw:
        return []
    try:
        value = json.loads(raw) if isinstance(raw, str) else raw
    except json.JSONDecodeError:
        return []
    return value if isinstance(value, list) else []


def _message_status(item: dict[str, Any]) -> str:
    return str(item.get("status") or MESSAGE_STATUS_COMPLETE)


def _item_to_message(item: dict[str, Any]) -> dict[str, Any]:
    return {
        "id": item["message_id"],
        "task_id": item["task_id"],
        "role": item["role"],
        "content": item.get("content") or "",
        "images": _loads_list(item.get("images_json")),
        "tool_events": _loads_list(item.get("tool_events_json")),
        "status": _message_status(item),
        "created_at": item.get("created_at"),
    }


def _fit_payload(
    content: str, images: list[str], tool_events: list[dict[str, Any]]
) -> tuple[str, str, str]:
    """Serialize message fields, shrinking them if the item would exceed 400 KB."""
    content = content or ""
    images_json = json.dumps(images, ensure_ascii=False)
    events_json = json.dumps(tool_events, ensure_ascii=False)

    def size() -> int:
        return len(content.encode("utf-8")) + len(images_json.encode("utf-8")) + len(
            events_json.encode("utf-8")
        )

    if size() <= _MAX_ITEM_PAYLOAD_BYTES:
        return content, images_json, events_json

    try:
        from application.tool_events_slim import (
            drop_mcp_apps_until_fit,
            slim_tool_events,
        )

        slim = slim_tool_events(tool_events)
        events_json = json.dumps(slim, ensure_ascii=False)
        if size() > _MAX_ITEM_PAYLOAD_BYTES:
            # Keep the timeline cards; drop the largest MCP App payloads first.
            def fits(candidate: list[dict[str, Any]]) -> bool:
                nonlocal events_json
                events_json = json.dumps(candidate, ensure_ascii=False)
                return size() <= _MAX_ITEM_PAYLOAD_BYTES

            drop_mcp_apps_until_fit(slim, fits)
    except Exception:
        events_json = "[]"
    if size() > _MAX_ITEM_PAYLOAD_BYTES:
        events_json = "[]"
    if size() > _MAX_ITEM_PAYLOAD_BYTES:
        budget = max(_MAX_ITEM_PAYLOAD_BYTES - len(images_json.encode("utf-8")) - 64, 1_000)
        content = content.encode("utf-8")[:budget].decode("utf-8", errors="ignore") + "…"
    logger.warning("Message payload exceeded DynamoDB item budget; truncated before write")
    return content, images_json, events_json


def _touch_task(
    user_id: str,
    task_id: str,
    *,
    updated_at: str,
    new_message: bool = False,
) -> bool:
    """Bump ``updated_at`` (and message_count). Returns False if the task does not exist."""
    expr = "SET updated_at = :u"
    if new_message:
        expr += " ADD message_count :one"
    values: dict[str, Any] = {":u": updated_at}
    if new_message:
        values[":one"] = 1
    try:
        _tasks().update_item(
            Key={"user_id": user_id, "task_id": task_id},
            UpdateExpression=expr,
            ExpressionAttributeValues=values,
            ConditionExpression="attribute_exists(task_id)",
        )
        return True
    except ClientError as exc:
        if _is_conditional_failure(exc):
            logger.warning("Task %s/%s not found while updating timestamp", user_id, task_id)
            return False
        raise


def _set_title_if_default(user_id: str, task_id: str, title: str) -> None:
    try:
        _tasks().update_item(
            Key={"user_id": user_id, "task_id": task_id},
            UpdateExpression="SET title = :t",
            ConditionExpression=(
                "attribute_exists(task_id) AND "
                "(attribute_not_exists(title) OR title = :empty OR title = :default)"
            ),
            ExpressionAttributeValues={":t": title, ":empty": "", ":default": "New task"},
        )
    except ClientError as exc:
        if not _is_conditional_failure(exc):
            raise


# ---------------------------------------------------------------------------
# Tasks
# ---------------------------------------------------------------------------


def list_tasks(user_id: str, limit: int = 100) -> list[dict[str, Any]]:
    items = _query_all(
        _tasks(),
        KeyConditionExpression=Key("user_id").eq(user_id),
        ConsistentRead=True,
    )
    tasks = [_item_to_task(i) for i in items]
    # created_at is a tie-breaker so a bulk settings sync (same updated_at) cannot
    # scramble the sidebar into UUID order.
    tasks.sort(
        key=lambda t: (t["pinned"], t["updated_at"] or "", t["created_at"] or ""),
        reverse=True,
    )
    return tasks[:limit]


_SEARCH_QUERY_MAX_LEN = 200
_SEARCH_SNIPPET_RADIUS = 42


def _escape_like(value: str) -> str:
    return value.replace("\\", "\\\\").replace("%", "\\%").replace("_", "\\_")


def _search_snippet(text: str, query: str, radius: int = _SEARCH_SNIPPET_RADIUS) -> str:
    raw = " ".join((text or "").split())
    if not raw:
        return ""
    idx = raw.casefold().find(query.casefold())
    if idx < 0:
        snippet = raw[: radius * 2]
        return snippet + ("…" if len(raw) > len(snippet) else "")
    start = max(0, idx - radius)
    end = min(len(raw), idx + len(query) + radius)
    snippet = raw[start:end]
    if start > 0:
        snippet = "…" + snippet
    if end < len(raw):
        snippet = snippet + "…"
    return snippet


def search_tasks(
    user_id: str,
    query: str,
    limit: int = 50,
) -> list[dict[str, Any]]:
    """Find tasks whose title or message content contains ``query``."""
    normalized = unicodedata.normalize("NFC", (query or "").strip())
    if not normalized:
        return []
    if len(normalized) > _SEARCH_QUERY_MAX_LEN:
        normalized = normalized[:_SEARCH_QUERY_MAX_LEN]
    safe_limit = max(1, min(int(limit or 50), 100))
    items = _query_all(
        _tasks(),
        KeyConditionExpression=Key("user_id").eq(user_id),
        ConsistentRead=True,
    )
    tasks = [_item_to_task(i) for i in items]
    tasks.sort(
        key=lambda t: (t["pinned"], t["updated_at"] or "", t["created_at"] or ""),
        reverse=True,
    )
    needle = normalized.casefold()
    results: list[dict[str, Any]] = []
    for task in tasks:
        title_hit = needle in str(task.get("title") or "").casefold()
        snippet = ""
        try:
            messages = list_messages(task["id"], user_id)
        except Exception:
            messages = []
        for message in reversed(messages):
            content = str(message.get("content") or "")
            if needle in content.casefold():
                snippet = _search_snippet(content, normalized)
                break
        if not title_hit and not snippet:
            continue
        hit = dict(task)
        if snippet:
            hit["snippet"] = snippet
        results.append(hit)
        if len(results) >= safe_limit:
            break
    return results


def get_task(task_id: str, user_id: str | None = None) -> dict[str, Any] | None:
    if not user_id:
        raise ValueError("user_id is required to resolve the task")
    resp = _tasks().get_item(
        Key={"user_id": user_id, "task_id": task_id}, ConsistentRead=True
    )
    item = resp.get("Item")
    return _item_to_task(item) if item else None


def get_task_refreshing(task_id: str, user_id: str | None = None) -> dict[str, Any] | None:
    """Kept for call-site compatibility: reads are strongly consistent, no refresh needed."""
    if not user_id:
        return None
    return get_task(task_id, user_id)


def create_task(
    user_id: str,
    *,
    model_name: str | None = None,
    skills: list[str] | None = None,
    mcp_servers: list[str] | None = None,
    guardrail_enabled: bool = False,
    memory_enabled: bool = True,
    llm_gateway_enabled: bool = False,
    title: str = "New task",
) -> dict[str, Any]:
    task_id = str(uuid.uuid4())
    now = _now_iso()
    item = {
        "user_id": user_id,
        "task_id": task_id,
        "title": title,
        "runtime_session_id": str(uuid.uuid4()),
        "model_name": model_name or DEFAULT_MODEL,
        "skills": list(skills or []),
        "mcp_servers": list(mcp_servers or []),
        "guardrail_enabled": bool(guardrail_enabled),
        "memory_enabled": bool(memory_enabled),
        "llm_gateway_enabled": bool(llm_gateway_enabled),
        "pinned": False,
        "message_count": 0,
        "created_at": now,
        "updated_at": now,
    }
    _tasks().put_item(Item=item, ConditionExpression="attribute_not_exists(task_id)")
    return _item_to_task(item)


def _update_task_fields(
    user_id: str,
    task_id: str,
    fields: dict[str, Any],
    *,
    now: str | None = None,
    touch_updated_at: bool = True,
) -> bool:
    """Update task attributes. ``touch_updated_at=False`` keeps sidebar order stable
    when applying shared settings (model / flags) that are not user activity."""
    if not fields and not touch_updated_at:
        return False
    names: dict[str, str] = {}
    values: dict[str, Any] = {}
    sets: list[str] = []
    if touch_updated_at:
        values[":updated_at"] = now or _now_iso()
        sets.append("updated_at = :updated_at")
    for idx, (attr, value) in enumerate(fields.items()):
        names[f"#f{idx}"] = attr
        values[f":v{idx}"] = value
        sets.append(f"#f{idx} = :v{idx}")
    if not sets:
        return False
    kwargs: dict[str, Any] = {
        "Key": {"user_id": user_id, "task_id": task_id},
        "UpdateExpression": "SET " + ", ".join(sets),
        "ExpressionAttributeValues": values,
        "ConditionExpression": "attribute_exists(task_id)",
    }
    if names:
        kwargs["ExpressionAttributeNames"] = names
    try:
        _tasks().update_item(**kwargs)
        return True
    except ClientError as exc:
        if _is_conditional_failure(exc):
            return False
        raise


def update_all_tasks(
    user_id: str,
    *,
    model_name: str | None = None,
    guardrail_enabled: bool | None = None,
    memory_enabled: bool | None = None,
    llm_gateway_enabled: bool | None = None,
) -> int:
    """Apply shared settings to every task for ``user_id``. Returns rows updated.

    Does **not** bump ``updated_at`` — model/flag sync is not conversation activity,
    and stamping every row with the same timestamp collapses sidebar sort order.
    """
    fields: dict[str, Any] = {}
    if model_name is not None:
        fields["model_name"] = str(model_name).strip() or DEFAULT_MODEL
    if guardrail_enabled is not None:
        fields["guardrail_enabled"] = bool(guardrail_enabled)
    if memory_enabled is not None:
        fields["memory_enabled"] = bool(memory_enabled)
    if llm_gateway_enabled is not None:
        fields["llm_gateway_enabled"] = bool(llm_gateway_enabled)
    if not fields:
        return 0

    updated = 0
    items = _query_all(
        _tasks(),
        KeyConditionExpression=Key("user_id").eq(user_id),
        ProjectionExpression="task_id",
        ConsistentRead=True,
    )
    for item in items:
        if _update_task_fields(
            user_id, item["task_id"], fields, touch_updated_at=False
        ):
            updated += 1
    return updated


def repair_updated_at_from_messages(user_id: str) -> dict[str, int]:
    """Restore ``updated_at`` from each task's latest message (else ``created_at``).

    Recovers sidebar order after a bulk settings sync stamped every task with the
    same ``updated_at``. Returns ``{checked, updated, unchanged}``.
    """
    checked = updated = unchanged = 0
    items = _query_all(
        _tasks(),
        KeyConditionExpression=Key("user_id").eq(user_id),
        ProjectionExpression="task_id, created_at, updated_at",
        ConsistentRead=True,
    )
    for item in items:
        checked += 1
        task_id = item["task_id"]
        created_at = str(item.get("created_at") or "")
        current = str(item.get("updated_at") or "")
        latest = _latest_message_item(task_id, user_id)
        desired = str((latest or {}).get("created_at") or created_at or current)
        if not desired or desired == current:
            unchanged += 1
            continue
        try:
            _tasks().update_item(
                Key={"user_id": user_id, "task_id": task_id},
                UpdateExpression="SET updated_at = :u",
                ExpressionAttributeValues={":u": desired},
                ConditionExpression="attribute_exists(task_id)",
            )
            updated += 1
        except ClientError as exc:
            if _is_conditional_failure(exc):
                unchanged += 1
                continue
            raise
    logger.info(
        "repair_updated_at_from_messages user=%s checked=%s updated=%s unchanged=%s",
        user_id,
        checked,
        updated,
        unchanged,
    )
    return {"checked": checked, "updated": updated, "unchanged": unchanged}


def update_all_task_flags(
    user_id: str,
    *,
    guardrail_enabled: bool | None = None,
    memory_enabled: bool | None = None,
    llm_gateway_enabled: bool | None = None,
) -> int:
    """Backward-compatible alias for flag-only updates."""
    return update_all_tasks(
        user_id,
        guardrail_enabled=guardrail_enabled,
        memory_enabled=memory_enabled,
        llm_gateway_enabled=llm_gateway_enabled,
    )


def update_task(task_id: str, user_id: str, **fields: Any) -> dict[str, Any] | None:
    patch: dict[str, Any] = {}
    for key in ("title", "model_name"):
        if fields.get(key) is not None:
            patch[key] = fields[key]
    for key in ("guardrail_enabled", "memory_enabled", "llm_gateway_enabled", "pinned"):
        if fields.get(key) is not None:
            patch[key] = bool(fields[key])
    for key in ("skills", "mcp_servers"):
        if fields.get(key) is not None:
            patch[key] = list(fields[key])

    if patch:
        _update_task_fields(user_id, task_id, patch)
    return get_task(task_id, user_id)


def delete_task(task_id: str, user_id: str) -> bool:
    try:
        resp = _tasks().delete_item(
            Key={"user_id": user_id, "task_id": task_id},
            ConditionExpression="attribute_exists(task_id)",
            ReturnValues="ALL_OLD",
        )
    except ClientError as exc:
        if _is_conditional_failure(exc):
            return False
        raise
    if not resp.get("Attributes"):
        return False

    # Task row is gone first, so the task disappears from the UI immediately;
    # then remove its messages.
    keys = _query_all(
        _messages(),
        KeyConditionExpression=Key("task_id").eq(task_id),
        ProjectionExpression="task_id, message_id",
        ConsistentRead=True,
    )
    with _messages().batch_writer() as batch:
        for key in keys:
            batch.delete_item(Key={"task_id": key["task_id"], "message_id": key["message_id"]})
    return True


# ---------------------------------------------------------------------------
# Messages
# ---------------------------------------------------------------------------


def _owned(item: dict[str, Any] | None, user_id: str) -> dict[str, Any] | None:
    if item is None:
        return None
    owner = item.get("user_id")
    if owner is not None and owner != user_id:
        return None
    return item


def _message_items(task_id: str, user_id: str) -> list[dict[str, Any]]:
    items = _query_all(
        _messages(),
        IndexName=_MESSAGES_BY_CREATED_INDEX,
        KeyConditionExpression=Key("task_id").eq(task_id),
        ScanIndexForward=True,
        ConsistentRead=True,
    )
    return [i for i in items if _owned(i, user_id) is not None]


def _latest_message_item(task_id: str, user_id: str) -> dict[str, Any] | None:
    resp = _messages().query(
        IndexName=_MESSAGES_BY_CREATED_INDEX,
        KeyConditionExpression=Key("task_id").eq(task_id),
        ScanIndexForward=False,
        Limit=1,
        ConsistentRead=True,
    )
    items = resp.get("Items", [])
    return _owned(items[0], user_id) if items else None


def list_messages(task_id: str, user_id: str) -> list[dict[str, Any]]:
    return [_item_to_message(i) for i in _message_items(task_id, user_id)]


def _write_message_payload(
    *,
    message_id: str,
    task_id: str,
    user_id: str,
    content: str,
    images: list[str],
    tool_events: list[dict[str, Any]],
    status: str,
    updated_at: str,
) -> None:
    content, images_json, events_json = _fit_payload(content, images, tool_events)
    _messages().update_item(
        Key={"task_id": task_id, "message_id": message_id},
        UpdateExpression=(
            "SET content = :c, images_json = :i, tool_events_json = :e, #s = :s"
        ),
        ExpressionAttributeNames={"#s": "status"},
        ExpressionAttributeValues={
            ":c": content,
            ":i": images_json,
            ":e": events_json,
            ":s": status,
        },
        ConditionExpression="attribute_exists(message_id)",
    )
    _touch_task(user_id, task_id, updated_at=updated_at)


def _insert_message(
    *,
    task_id: str,
    user_id: str,
    role: str,
    content: str,
    images: list[str],
    tool_events: list[dict[str, Any]],
    status: str,
    now: str,
) -> dict[str, Any]:
    content, images_json, events_json = _fit_payload(content, images, tool_events)
    item = {
        "task_id": task_id,
        "message_id": str(uuid.uuid4()),
        "user_id": user_id,
        "role": role,
        "content": content,
        "images_json": images_json,
        "tool_events_json": events_json,
        "status": status,
        "created_at": now,
    }
    _messages().put_item(Item=item, ConditionExpression="attribute_not_exists(message_id)")
    _touch_task(user_id, task_id, updated_at=now, new_message=True)
    return item


def add_message(
    task_id: str,
    role: str,
    content: str,
    *,
    user_id: str,
    images: list[str] | None = None,
    tool_events: list[dict[str, Any]] | None = None,
) -> dict[str, Any]:
    now = _now_iso()
    image_list = images or []
    tool_event_list = tool_events or []

    last = _latest_message_item(task_id, user_id) if role == "assistant" else None
    if (
        last is not None
        and last.get("role") == "assistant"
        and _message_status(last) == MESSAGE_STATUS_STREAMING
    ):
        _write_message_payload(
            message_id=last["message_id"],
            task_id=task_id,
            user_id=user_id,
            content=content,
            images=image_list,
            tool_events=tool_event_list,
            status=MESSAGE_STATUS_COMPLETE,
            updated_at=now,
        )
        done = dict(last)
        done["content"], done["images_json"], done["tool_events_json"] = _fit_payload(
            content, image_list, tool_event_list
        )
        done["status"] = MESSAGE_STATUS_COMPLETE
        return _item_to_message(done)

    item = _insert_message(
        task_id=task_id,
        user_id=user_id,
        role=role,
        content=content,
        images=image_list,
        tool_events=tool_event_list,
        status=MESSAGE_STATUS_COMPLETE,
        now=now,
    )
    if role == "user":
        title = content.strip()[:50]
        if title:
            _set_title_if_default(user_id, task_id, title)
    return _item_to_message(item)


def upsert_streaming_message(
    task_id: str,
    user_id: str,
    content: str,
    *,
    images: list[str] | None = None,
    tool_events: list[dict[str, Any]] | None = None,
) -> dict[str, Any] | None:
    """Insert or overwrite the open assistant draft for a task.

    The same row is updated until ``add_message`` marks it complete, so a
    refresh mid-stream can read the text that was already on screen.
    """
    image_list = images or []
    tool_event_list = tool_events or []
    if not (content or "").strip() and not tool_event_list and not image_list:
        return None

    now = _now_iso()
    last = _latest_message_item(task_id, user_id)
    if (
        last is not None
        and last.get("role") == "assistant"
        and _message_status(last) == MESSAGE_STATUS_COMPLETE
    ):
        return _item_to_message(last)

    if (
        last is not None
        and last.get("role") == "assistant"
        and _message_status(last) == MESSAGE_STATUS_STREAMING
    ):
        _write_message_payload(
            message_id=last["message_id"],
            task_id=task_id,
            user_id=user_id,
            content=content,
            images=image_list,
            tool_events=tool_event_list,
            status=MESSAGE_STATUS_STREAMING,
            updated_at=now,
        )
        draft = dict(last)
        draft["content"], draft["images_json"], draft["tool_events_json"] = _fit_payload(
            content, image_list, tool_event_list
        )
        draft["status"] = MESSAGE_STATUS_STREAMING
        return _item_to_message(draft)

    item = _insert_message(
        task_id=task_id,
        user_id=user_id,
        role="assistant",
        content=content,
        images=image_list,
        tool_events=tool_event_list,
        status=MESSAGE_STATUS_STREAMING,
        now=now,
    )
    return _item_to_message(item)


def update_message_tool_events(
    message_id: str,
    task_id: str,
    user_id: str,
    tool_events: list[dict[str, Any]],
) -> dict[str, Any] | None:
    """Backfill tool_events on an existing assistant message (refresh recovery)."""
    if not message_id or not tool_events:
        return None
    resp = _messages().get_item(
        Key={"task_id": task_id, "message_id": message_id}, ConsistentRead=True
    )
    item = _owned(resp.get("Item"), user_id)
    if not item:
        return None

    _, _, events_json = _fit_payload(
        item.get("content") or "", _loads_list(item.get("images_json")), tool_events
    )
    _messages().update_item(
        Key={"task_id": task_id, "message_id": message_id},
        UpdateExpression="SET tool_events_json = :e",
        ExpressionAttributeValues={":e": events_json},
        ConditionExpression="attribute_exists(message_id)",
    )
    _touch_task(user_id, task_id, updated_at=_now_iso())
    updated = dict(item)
    updated["tool_events_json"] = events_json
    return _item_to_message(updated)


# ---------------------------------------------------------------------------
# Login events / dashboard
# ---------------------------------------------------------------------------


def record_login(
    user_id: str,
    *,
    method: str = "google",
    name: str | None = None,
    picture: str | None = None,
) -> dict[str, Any]:
    """Record a login for dashboard access metrics."""
    event_id = str(uuid.uuid4())
    now = _now_iso()
    uid = user_id.strip()

    prior = _logins().query(
        KeyConditionExpression=Key("user_id").eq(uid), Limit=1, ConsistentRead=True
    )
    is_new_user = not prior.get("Items")

    item: dict[str, Any] = {
        "user_id": uid,
        "sk": f"{now}#{event_id}",
        "id": event_id,
        "method": method,
        "logged_at": now,
    }
    if name:
        item["name"] = name
    if picture:
        item["picture"] = picture
    _logins().put_item(Item=item)

    try:
        from application.cloudwatch_user_metrics import publish_login_metrics

        publish_login_metrics(method=method, is_new_user=is_new_user)
    except Exception:
        logger.exception("CloudWatch login metrics publish failed")
    return {
        "id": event_id,
        "user_id": uid,
        "method": method,
        "name": name,
        "picture": picture,
        "logged_at": now,
        "is_new_user": is_new_user,
    }


def get_dashboard_stats(*, recent_limit: int = 50, daily_days: int = 14) -> dict[str, Any]:
    """Aggregate registrant + access metrics for the admin dashboard.

    Uses table scans: acceptable for the low-traffic admin page. Message counts come
    from the per-task ``message_count`` counter so message bodies are never scanned.
    """
    task_rows = _scan_all(
        _tasks(),
        ProjectionExpression="user_id, created_at, updated_at, message_count",
    )
    login_rows = _scan_all(
        _logins(),
        ProjectionExpression="user_id, #m, #n, picture, logged_at, id",
        ExpressionAttributeNames={"#m": "method", "#n": "name"},
    )

    task_users: dict[str, dict[str, Any]] = {}
    for row in task_rows:
        uid = row["user_id"]
        if uid == ALLOWLIST_USER_ID:
            continue
        entry = task_users.setdefault(
            uid,
            {
                "user_id": uid,
                "task_count": 0,
                "message_count": 0,
                "first_task_at": None,
                "last_task_at": None,
            },
        )
        entry["task_count"] += 1
        entry["message_count"] += int(row.get("message_count") or 0)
        created = row.get("created_at")
        updated = row.get("updated_at")
        if created and (not entry["first_task_at"] or created < entry["first_task_at"]):
            entry["first_task_at"] = created
        if updated and (not entry["last_task_at"] or updated > entry["last_task_at"]):
            entry["last_task_at"] = updated

    login_users: dict[str, dict[str, Any]] = {}
    for row in login_rows:
        uid = row["user_id"]
        logged = row.get("logged_at") or ""
        entry = login_users.setdefault(
            uid,
            {
                "user_id": uid,
                "login_count": 0,
                "first_login_at": None,
                "last_login_at": None,
                "methods": set(),
            },
        )
        entry["login_count"] += 1
        if logged and (not entry["first_login_at"] or logged < entry["first_login_at"]):
            entry["first_login_at"] = logged
        if logged and (not entry["last_login_at"] or logged > entry["last_login_at"]):
            entry["last_login_at"] = logged
        if row.get("method"):
            entry["methods"].add(row["method"])

    total_logins = len(login_rows)
    recent_logins = [
        {
            "id": row.get("id"),
            "user_id": row["user_id"],
            "method": row.get("method"),
            "name": row.get("name"),
            "picture": row.get("picture"),
            "logged_at": row.get("logged_at"),
        }
        for row in sorted(login_rows, key=lambda r: r.get("logged_at") or "", reverse=True)[
            :recent_limit
        ]
    ]

    today = datetime.now(timezone.utc).date()
    daily_cutoff = (today - timedelta(days=max(daily_days, 1))).isoformat()
    week_cutoff = (today - timedelta(days=7)).isoformat()
    today_str = today.isoformat()

    daily: dict[str, dict[str, Any]] = {}
    logins_today = logins_7d = 0
    active_today: set[str] = set()
    active_7d: set[str] = set()
    for row in login_rows:
        day = (row.get("logged_at") or "")[:10]
        if not day:
            continue
        uid = row["user_id"]
        if day >= daily_cutoff:
            bucket = daily.setdefault(day, {"logins": 0, "users": set()})
            bucket["logins"] += 1
            bucket["users"].add(uid)
        if day == today_str:
            logins_today += 1
            active_today.add(uid)
        if day >= week_cutoff:
            logins_7d += 1
            active_7d.add(uid)

    total_tasks = 0
    total_messages = 0
    by_user: dict[str, dict[str, Any]] = {}
    for uid, row in task_users.items():
        total_tasks += row["task_count"]
        total_messages += row["message_count"]
        by_user[uid] = {
            "user_id": uid,
            "task_count": row["task_count"],
            "message_count": row["message_count"],
            "login_count": 0,
            "first_seen": row["first_task_at"],
            "last_active": row["last_task_at"],
            "last_login": None,
            "auth_methods": [],
            "is_google": "@" in uid,
        }
    for uid, row in login_users.items():
        methods = sorted(row["methods"])
        entry = by_user.get(uid)
        if not entry:
            entry = {
                "user_id": uid,
                "task_count": 0,
                "message_count": 0,
                "login_count": 0,
                "first_seen": row["first_login_at"],
                "last_active": row["last_login_at"],
                "last_login": row["last_login_at"],
                "auth_methods": methods,
                "is_google": "google" in methods or "@" in uid,
            }
            by_user[uid] = entry
        else:
            entry["last_login"] = row["last_login_at"]
            entry["auth_methods"] = methods
            entry["is_google"] = entry["is_google"] or ("google" in methods)
            if row["first_login_at"] and (
                not entry["first_seen"] or row["first_login_at"] < entry["first_seen"]
            ):
                entry["first_seen"] = row["first_login_at"]
            if row["last_login_at"] and (
                not entry["last_active"] or row["last_login_at"] > entry["last_active"]
            ):
                entry["last_active"] = row["last_login_at"]
        entry["login_count"] = int(row["login_count"])

    users = sorted(by_user.values(), key=lambda u: u.get("last_active") or "", reverse=True)
    google_users = sum(1 for u in users if u.get("is_google"))

    return {
        "summary": {
            "total_users": len(users),
            "google_users": google_users,
            "legacy_users": len(users) - google_users,
            "total_tasks": int(total_tasks),
            "total_messages": int(total_messages),
            "total_logins": int(total_logins),
            "logins_today": int(logins_today),
            "active_users_today": len(active_today),
            "logins_7d": int(logins_7d),
            "active_users_7d": len(active_7d),
        },
        "users": users,
        "recent_logins": recent_logins,
        "daily_logins": [
            {
                "date": day,
                "logins": int(bucket["logins"]),
                "unique_users": len(bucket["users"]),
            }
            for day, bucket in sorted(daily.items())
        ],
    }


# ---------------------------------------------------------------------------
# Graph pipeline support
# ---------------------------------------------------------------------------


def get_message_fingerprint(user_id: str) -> dict[str, Any]:
    """Return ``{message_count, max_created_at}`` across the user's messages."""
    tasks = _query_all(
        _tasks(),
        KeyConditionExpression=Key("user_id").eq(user_id),
        ProjectionExpression="task_id, message_count",
        ConsistentRead=True,
    )
    message_count = 0
    max_created_at: str | None = None
    for task in tasks:
        message_count += int(task.get("message_count") or 0)
        resp = _messages().query(
            IndexName=_MESSAGES_BY_CREATED_INDEX,
            KeyConditionExpression=Key("task_id").eq(task["task_id"]),
            ScanIndexForward=False,
            Limit=1,
            ProjectionExpression="created_at",
            ConsistentRead=True,
        )
        for item in resp.get("Items", []):
            created = item.get("created_at")
            if created and (max_created_at is None or created > max_created_at):
                max_created_at = created
    return {"message_count": message_count, "max_created_at": max_created_at}


def export_user_sqlite(user_id: str, path: str) -> str:
    """Write the user's tasks/messages to a scratch SQLite file for ``graph/`` to read.

    The graph pipeline is a separate process that reads SQLite; this file is a
    throw-away export, never a source of truth.
    """
    os.makedirs(os.path.dirname(os.path.abspath(path)), exist_ok=True)
    if os.path.exists(path):
        os.remove(path)
    conn = sqlite3.connect(path)
    try:
        conn.executescript(
            """
            CREATE TABLE tasks (
              id TEXT PRIMARY KEY, user_id TEXT NOT NULL, title TEXT,
              runtime_session_id TEXT, model_name TEXT, skills_json TEXT,
              mcp_servers_json TEXT, guardrail_enabled INTEGER, memory_enabled INTEGER,
              llm_gateway_enabled INTEGER, pinned INTEGER, created_at TEXT, updated_at TEXT
            );
            CREATE TABLE messages (
              id TEXT PRIMARY KEY, task_id TEXT NOT NULL, role TEXT NOT NULL,
              content TEXT, images_json TEXT, tool_events_json TEXT,
              status TEXT, created_at TEXT
            );
            """
        )
        for task in list_tasks(user_id, limit=10_000):
            conn.execute(
                "INSERT INTO tasks VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?)",
                (
                    task["id"],
                    user_id,
                    task["title"],
                    task["runtime_session_id"],
                    task["model_name"],
                    json.dumps(task["skills"], ensure_ascii=False),
                    json.dumps(task["mcp_servers"], ensure_ascii=False),
                    int(task["guardrail_enabled"]),
                    int(task["memory_enabled"]),
                    int(task["llm_gateway_enabled"]),
                    int(task["pinned"]),
                    task["created_at"],
                    task["updated_at"],
                ),
            )
            for item in _message_items(task["id"], user_id):
                conn.execute(
                    "INSERT INTO messages VALUES (?,?,?,?,?,?,?,?)",
                    (
                        item["message_id"],
                        item["task_id"],
                        item["role"],
                        item.get("content") or "",
                        item.get("images_json") or "[]",
                        item.get("tool_events_json") or "[]",
                        _message_status(item),
                        item.get("created_at"),
                    ),
                )
        conn.commit()
    finally:
        conn.close()
    return path


def batch_iter(items: Iterable[Any], size: int) -> Iterable[list[Any]]:
    batch: list[Any] = []
    for item in items:
        batch.append(item)
        if len(batch) >= size:
            yield batch
            batch = []
    if batch:
        yield batch

