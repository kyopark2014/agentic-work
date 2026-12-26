import os
import logging
from typing import Any, Literal

from fastapi import APIRouter, HTTPException, Request
from fastapi.responses import StreamingResponse
from pydantic import BaseModel, Field, model_validator

from application.api.routes_auth import _kick_graph_job, require_user_id
from application import task_store
from application.file_ref_guard import assert_owned_file_refs
from application.services.chat_stream_service import ChatStreamService

logger = logging.getLogger("routes_chat")

router = APIRouter(prefix="/api/tasks", tags=["chat"])

DEFAULT_IMAGE_PROMPT = "첨부한 이미지를 분석해주세요."
_IMAGE_EXTENSIONS = {".png", ".jpg", ".jpeg", ".webp", ".gif"}
DEFAULT_FILE_PROMPT = "첨부한 파일을 분석해주세요."


class ElicitationResponse(BaseModel):
    """The user's answer to an approval the agent paused on."""

    action: Literal["accept", "decline", "cancel"]


class ChatRequest(BaseModel):
    prompt: str = ""
    files: list[str] = Field(default_factory=list)
    elicitation_response: ElicitationResponse | None = None

    @model_validator(mode="after")
    def require_prompt_or_files(self):
        if (
            not self.prompt.strip()
            and not self.files
            and self.elicitation_response is None
        ):
            raise ValueError("prompt or files is required")
        return self


@router.post("/{task_id}/compact")
def compact_task(task_id: str, request: Request):
    """Manual Compact: clear old tool results in the model view (no summary)."""
    from application import run_registry
    from application.agentcore_client import AgentCoreService
    from application.utils import _normalize_mcp_list

    user_id = require_user_id(request)
    task = task_store.get_task_refreshing(task_id, user_id)
    if not task:
        raise HTTPException(status_code=404, detail="Task not found")
    if run_registry.is_running(task_id):
        raise HTTPException(status_code=409, detail="Run in progress")
    try:
        info = AgentCoreService().compact(
            user_id,
            _normalize_mcp_list(task.get("mcp_servers") or []),
            task["model_name"],
            task.get("runtime_session_id") or task_id,
            task_id=task_id,
            skill_list=task.get("skills") or [],
        )
    except Exception:
        logger.exception("compact failed task=%s", task_id)
        raise HTTPException(status_code=502, detail="Compact failed")
    return info


@router.post("/{task_id}/chat")
def chat_stream(task_id: str, body: ChatRequest, request: Request):
    user_id = require_user_id(request)
    try:
        task = task_store.get_task_refreshing(task_id, user_id)
    except Exception:
        logger.exception("Failed to load task %s", task_id)
        raise HTTPException(
            status_code=500,
            detail="Unable to load task. Please try again later.",
        )
    if not task:
        raise HTTPException(status_code=404, detail="Task not found")

    files = [url.strip() for url in (body.files or []) if url and url.strip()]
    try:
        assert_owned_file_refs(files, user_id)
    except PermissionError:
        logger.warning("Rejected foreign files[] reference from user=%s", user_id)
        raise HTTPException(status_code=400, detail="Invalid file reference")
    prompt = body.prompt.strip()
    if not prompt and files:
        # Images are workspace paths too; judge by extension, not by prefix.
        only_images = all(
            os.path.splitext(f.split("?", 1)[0])[1].lower() in _IMAGE_EXTENSIONS
            for f in files
        )
        prompt = DEFAULT_IMAGE_PROMPT if only_images else DEFAULT_FILE_PROMPT

    service = ChatStreamService()
    message_queue, result_holder = service.start_chat_stream(
        task_id=task_id,
        task=task,
        user_id=user_id,
        prompt=prompt,
        files=files,
        elicitation_response=(
            body.elicitation_response.model_dump()
            if body.elicitation_response
            else None
        ),
    )

    pending_graph_kick = {"yes": False}

    def on_assistant_error(safe_error: str) -> None:
        task_store.add_message(
            task_id, "assistant", f"Error: {safe_error}", user_id=user_id
        )

    def on_assistant_done(
        final_content: str,
        images: list[str],
        tool_events: list[dict[str, Any]],
    ) -> None:
        task_store.add_message(
            task_id,
            "assistant",
            final_content,
            user_id=user_id,
            images=images,
            tool_events=tool_events,
        )
        pending_graph_kick["yes"] = True

    def on_flush() -> None:
        if pending_graph_kick["yes"]:
            pending_graph_kick["yes"] = False
            _kick_graph_job(user_id)

    return StreamingResponse(
        service.iter_sse_events(
            message_queue=message_queue,
            result_holder=result_holder,
            on_assistant_error=on_assistant_error,
            on_assistant_done=on_assistant_done,
            on_flush=on_flush,
            task_id=task_id,
            user_id=user_id,
        ),
        media_type="text/event-stream",
        headers={
            "Cache-Control": "no-cache",
            "Connection": "keep-alive",
            "X-Accel-Buffering": "no",
        },
    )
