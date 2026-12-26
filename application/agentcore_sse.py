"""AgentCore SSE helpers: notification sink updates and stream event processing."""

from __future__ import annotations

import json
import logging
from typing import Any

try:
    from application.tool_result_parsers import (
        _format_references_markdown,
        get_tool_info,
    )
except ImportError:
    from tool_result_parsers import (  # type: ignore
        _format_references_markdown,
        get_tool_info,
    )

logger = logging.getLogger("agentcore_sse")

# Cap tool payloads for logs / UI notifications (runtime already truncates
# stream payloads; this is a second guard for ECS-side flood).
_LOG_TRUNCATE_CHARS = 2_000
_NOTIFY_TRUNCATE_CHARS = 8_000


def _truncate_text(text: object, max_chars: int) -> str:
    if text is None:
        return ""
    if not isinstance(text, str):
        try:
            text = json.dumps(text, ensure_ascii=False, default=str)
        except TypeError:
            text = str(text)
    if max_chars <= 0 or len(text) <= max_chars:
        return text
    omitted = len(text) - max_chars
    suffix = f"\n...[truncated {omitted} chars]"
    keep = max(0, max_chars - len(suffix))
    return text[:keep] + suffix


tool_info_list: dict = {}
tool_result_list: list = []
tool_name_list: dict = {}


def add_notification(notification_queue, message):
    if notification_queue is not None:
        notification_queue.notify(message)


def update_streaming_result(notification_queue, message):
    if notification_queue is not None:
        notification_queue.stream(message)


def commit_streaming_segment(notification_queue, message: str):
    if notification_queue is not None:
        notification_queue.commit_text_segment(message)


def tool_slot_update(
    notification_queue,
    slot_key: str,
    message: str,
    *,
    mcp_server: str | None = None,
    skill_name: str | None = None,
    mcp_app: dict | None = None,
):
    if notification_queue is not None:
        notification_queue.tool_update(
            slot_key,
            message,
            mcp_server=mcp_server,
            skill_name=skill_name,
            mcp_app=mcp_app,
        )


def on_tool_use_started(
    notification_queue,
    current: str,
    tool_use_id: str,
    tool_info_list_local: dict,
) -> str:
    """Commit pre-tool assistant text when a new tool call starts."""
    if tool_use_id not in tool_info_list_local and current:
        commit_streaming_segment(notification_queue, current)
        return ""
    return current


def _format_tool_input(input_value) -> str:
    if isinstance(input_value, (dict, list)):
        try:
            return json.dumps(input_value, ensure_ascii=False)
        except (TypeError, ValueError):
            return str(input_value)
    return str(input_value) if input_value is not None else ""


def normalize_bedrock_message_content(content):
    if content is None:
        return ""
    if isinstance(content, str):
        return content
    if isinstance(content, list):
        parts = []
        for block in content:
            if isinstance(block, dict):
                if "text" in block:
                    parts.append(str(block.get("text") or ""))
                elif block.get("type") == "text":
                    parts.append(str(block.get("text") or ""))
                else:
                    parts.append(str(block))
            else:
                parts.append(str(block))
        return "".join(parts)
    if isinstance(content, dict):
        if "text" in content:
            return str(content.get("text") or "")
        return json.dumps(content, ensure_ascii=False)
    return str(content)


def _collect_tool_result_artifacts(tool_name, tool_result, references: list, image_url: list) -> None:
    content, urls, refs = get_tool_info(tool_name, tool_result)
    if refs:
        references.extend(refs)
        logger.info("refs: %s", refs)
    if urls:
        image_url.extend(urls)
        logger.info("urls: %s", urls)
    if content:
        logger.info("content: %s", content)


def _process_tool_events(data_json: dict, notification_queue, stream_state: dict) -> None:
    """Shared tool / toolResult handling for strands and langgraph SSE shapes."""
    tool_input_cache = stream_state.setdefault("tool_input_cache", {})
    references = stream_state["references"]
    image_url = stream_state["image_url"]

    # toolResult payloads also carry a "tool" label — check before "tool" input events
    if "toolResult" in data_json:
        tool_result = data_json["toolResult"]
        tool_use_id = data_json["toolUseId"]
        if data_json.get("tool"):
            tool_name_list[tool_use_id] = data_json["tool"]
        tool_name = tool_name_list.get(tool_use_id, data_json.get("tool", "unknown"))
        logger.info("[tool_result] %s", _truncate_text(tool_result, _LOG_TRUNCATE_CHARS))

        effective_input = tool_input_cache.get(tool_use_id, {})
        stream_state["current"] = on_tool_use_started(
            notification_queue, stream_state["current"], tool_use_id, tool_info_list
        )
        tool_slot_update(
            notification_queue,
            f"{tool_use_id}:input",
            f"Tool: {tool_name}, Input: {_truncate_text(_format_tool_input(effective_input), _NOTIFY_TRUNCATE_CHARS)}",
            mcp_server=data_json.get("mcpServer"),
            skill_name=data_json.get("skillName"),
        )
        result_for_ui = tool_result
        if tool_name == "get_skill_instructions":
            # Full SKILL.md stays in the runtime ToolMessage; UI only gets a stub.
            skill_label = data_json.get("skillName")
            if isinstance(skill_label, str) and skill_label.strip():
                result_for_ui = f"{skill_label.strip()} 지침을 로드했습니다."
            else:
                result_for_ui = "스킬 지침을 로드했습니다."
        tool_slot_update(
            notification_queue,
            f"{tool_use_id}:result",
            f"Tool Result: {_truncate_text(result_for_ui, _NOTIFY_TRUNCATE_CHARS)}",
            mcp_server=data_json.get("mcpServer"),
            skill_name=data_json.get("skillName"),
            mcp_app=data_json.get("mcpApp"),
        )
        _collect_tool_result_artifacts(tool_name, tool_result, references, image_url)
        return

    if "tool" in data_json:
        tool = data_json["tool"]
        input_val = data_json.get("input", {})
        tool_use_id = data_json["toolUseId"]
        tool_name_list[tool_use_id] = tool
        if isinstance(input_val, dict) and input_val:
            tool_input_cache[tool_use_id] = input_val
        effective_input = tool_input_cache.get(
            tool_use_id,
            input_val if isinstance(input_val, dict) else {},
        )
        stream_state["current"] = on_tool_use_started(
            notification_queue, stream_state["current"], tool_use_id, tool_info_list
        )
        if effective_input:
            tool_slot_update(
                notification_queue,
                f"{tool_use_id}:input",
                f"Tool: {tool}, Input: {_truncate_text(_format_tool_input(effective_input), _NOTIFY_TRUNCATE_CHARS)}",
                mcp_server=data_json.get("mcpServer"),
                skill_name=data_json.get("skillName"),
            )


def _handle_stream_ping(notification_queue) -> None:
    # Long bash with no stdout still needs queue activity for idle timers
    # and bytes on the wire for ALB idle timeout.
    if notification_queue is not None and hasattr(notification_queue, "ping"):
        notification_queue.ping()


def _process_strands_sse_event(data_json: dict, notification_queue, stream_state: dict) -> None:
    if data_json.get("ping"):
        _handle_stream_ping(notification_queue)
        return

    if "data" in data_json:
        text = normalize_bedrock_message_content(data_json["data"])
        logger.info("[data] %s", _truncate_text(text, _LOG_TRUNCATE_CHARS))
        stream_state["current"] += text
        update_streaming_result(notification_queue, stream_state["current"])
        return

    if "result" in data_json:
        final_output = data_json["result"]
        logger.info("[result] %s", _truncate_text(final_output, _LOG_TRUNCATE_CHARS))
        stream_state["result"] = final_output.get("messages", [])
        if "image_url" in final_output:
            stream_state["image_url"] = final_output.get("image_url", [])
        return

    _process_tool_events(data_json, notification_queue, stream_state)


def _process_langgraph_sse_event(data_json: dict, notification_queue, stream_state: dict) -> None:
    if data_json.get("ping"):
        _handle_stream_ping(notification_queue)
        return

    if isinstance(data_json.get("context"), dict):
        if notification_queue is not None and hasattr(notification_queue, "context"):
            notification_queue.context(data_json["context"])
        return

    if isinstance(data_json.get("elicitation"), dict):
        # The run stopped for a user approval (e.g. deleting a calendar event).
        if notification_queue is not None and hasattr(notification_queue, "elicitation"):
            notification_queue.elicitation(data_json["elicitation"])
        return

    if "data" in data_json:
        text = normalize_bedrock_message_content(data_json["data"])
        logger.info("[data] %s", _truncate_text(text, _LOG_TRUNCATE_CHARS))
        stream_state["current"] += text
        update_streaming_result(notification_queue, stream_state["current"])
        return

    if "result" in data_json:
        final_output = data_json["result"]
        logger.info("[result] %s", _truncate_text(final_output, _LOG_TRUNCATE_CHARS))
        messages = final_output.get("messages", [])
        raw_content = messages[-1].get("content") if messages else ""
        stream_state["result"] = normalize_bedrock_message_content(raw_content)
        if "image_url" in final_output:
            stream_state["image_url"] = final_output.get("image_url", [])
        return

    _process_tool_events(data_json, notification_queue, stream_state)


def _process_sse_event(
    data_json: dict,
    notification_queue,
    stream_state: dict,
    agent_type: str = "langgraph",
) -> None:
    if agent_type == "strands":
        _process_strands_sse_event(data_json, notification_queue, stream_state)
    else:
        _process_langgraph_sse_event(data_json, notification_queue, stream_state)


def _finalize_agent_result(result, current, references: list, notification_queue):
    if isinstance(result, list):
        # strands-style messages list
        text_parts = []
        for msg in result:
            if isinstance(msg, dict) and msg.get("role") == "assistant":
                text_parts.append(normalize_bedrock_message_content(msg.get("content")))
        result = "".join(text_parts) if text_parts else current
    elif not isinstance(result, str):
        result = normalize_bedrock_message_content(result)

    if not result and current:
        result = current

    if references:
        result += _format_references_markdown(references)

    if notification_queue is not None:
        notification_queue.result(result)
    return result
