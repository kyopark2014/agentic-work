"""In-process tools that call AWS Ops Agent over A2A 1.0 (HTTP+JSON, SigV4).

The tools are attached only when an Agent Space is configured, either with
``ops_agent_space_id`` in config.json or the ``OPS_AGENT_SPACE_ID`` env var.
The Space region comes from ``ops_agent_region`` / ``OPS_AGENT_REGION``
(default us-east-1). Ops Agent bills for the time it works on a request.
"""
from __future__ import annotations

import asyncio
import json
import logging
import os
import re
import uuid

import httpx2
from langchain_core.tools import tool

import utils
from agentcore_sigv4_auth import AgentCoreSigV4Auth

logger = logging.getLogger("ops_agent_tool")

# Deep lookups and investigation-like chats often exceed a few minutes, so wait
# up to the same 20-minute window used by the web SSE client. Chat uses
# message:stream because a blocking message:send was disconnected at about
# 5 minutes without a response.
_TIMEOUT = 1200
# Keep the app↔agent SSE / ALB idle timer alive while A2A is quiet.
_HEARTBEAT_SECONDS = 60
_TASK_ID = re.compile(r"[A-Za-z0-9_-]+")


def _settings() -> tuple[str, str]:
    """Return ``(agent_space_id, region)``; the space id is empty when unset."""
    config = utils.load_config()
    space_id = os.environ.get("OPS_AGENT_SPACE_ID") or config.get("ops_agent_space_id") or ""
    region = os.environ.get("OPS_AGENT_REGION") or config.get("ops_agent_region") or "us-east-1"
    return space_id, region


def _stream_writer():
    """LangGraph custom stream writer, or None outside a graph run."""
    try:
        from langgraph.config import get_stream_writer

        return get_stream_writer()
    except Exception:
        return None


async def _await_with_heartbeat(coro):
    """Await ``coro``, emitting SSE pings while the A2A call is quiet."""
    writer = _stream_writer()
    task = asyncio.ensure_future(coro)
    try:
        while True:
            done, _pending = await asyncio.wait({task}, timeout=_HEARTBEAT_SECONDS)
            if done:
                return task.result()
            if writer is not None:
                try:
                    writer({"ping": True})
                except Exception:
                    logger.debug("ops agent keepalive write failed", exc_info=True)
    except asyncio.CancelledError:
        task.cancel()
        try:
            await task
        except (asyncio.CancelledError, Exception):
            pass
        raise


def _client() -> httpx2.AsyncClient:
    space_id, region = _settings()
    return httpx2.AsyncClient(
        base_url=f"https://connect.aidevops.{region}.api.aws",
        auth=AgentCoreSigV4Auth(region, service="aidevops"),
        headers={"A2A-Version": "1.0", "X-Agent-Space-Id": space_id},
        timeout=_TIMEOUT,
    )


async def _request(method: str, path: str, **kwargs) -> dict:
    async def _do() -> dict:
        async with _client() as client:
            response = await client.request(method, path, **kwargs)
        if response.status_code >= 400:
            raise RuntimeError(f"HTTP {response.status_code}: {response.text[:500]}")
        return response.json()

    return await _await_with_heartbeat(_do())


def _message(text: str, task_id: str = "") -> dict:
    message = {
        "messageId": str(uuid.uuid4()),
        "role": "ROLE_USER",
        "parts": [{"text": text}],
    }
    if task_id:
        message["taskId"] = task_id
    return message


def _texts(container: dict) -> list[str]:
    return [part["text"] for part in container.get("parts", []) if part.get("text")]


async def _stream_chat(text: str, task_id: str = "") -> dict:
    """Send a chat message over SSE and collect the answer into one result."""
    body = {"tenant": "chat", "message": _message(text, task_id)}
    result = {"task_id": "", "state": "", "text": ""}
    texts: list[str] = []

    async def _read() -> None:
        async with _client() as client:
            async with client.stream("POST", "/a2a/message:stream", json=body) as response:
                if response.status_code >= 400:
                    detail = (await response.aread()).decode(errors="replace")
                    raise RuntimeError(f"HTTP {response.status_code}: {detail[:500]}")
                async for line in response.aiter_lines():
                    if not line.startswith("data:"):
                        continue
                    event = json.loads(line[5:])
                    if "error" in event:
                        raise RuntimeError(str(event["error"])[:500])
                    task = event.get("task")
                    update = event.get("statusUpdate")
                    artifact = event.get("artifactUpdate")
                    if task:
                        result["task_id"] = task["id"]
                    for item in (task, update, artifact):
                        if item and item.get("taskId"):
                            result["task_id"] = item["taskId"]
                    status = (task or update or {}).get("status")
                    if status:
                        result["state"] = status["state"].removeprefix("TASK_STATE_")
                        texts.extend(_texts(status.get("message") or {}))
                    if artifact:
                        texts.extend(_texts(artifact.get("artifact") or {}))

    try:
        await _await_with_heartbeat(asyncio.wait_for(_read(), _TIMEOUT))
        if result["state"] in ("", "SUBMITTED", "WORKING"):
            raise RuntimeError("the stream ended before the answer was complete")
    except Exception as exc:
        # Keep what already arrived: asking again starts the work over and bills it again.
        failed = _error(exc)
        failed["task_id"] = result["task_id"]
        if texts:
            failed["partial_text"] = "\n".join(texts)
        return failed
    result["text"] = "\n".join(texts)
    return result


async def _send(tenant: str, text: str) -> dict:
    body = {"tenant": tenant, "message": _message(text)}
    return (await _request("POST", "/a2a/message:send", json=body))["task"]


def _result(task: dict) -> dict:
    """Reduce an A2A task to what the model needs."""
    result = {"task_id": task["id"], "state": task["status"]["state"].removeprefix("TASK_STATE_")}
    texts = []
    for artifact in task.get("artifacts", []):
        # A finished investigation can carry a placeholder instead of a result.
        if (artifact.get("metadata") or {}).get("artifactAvailability") == "UNAVAILABLE":
            result["result_available"] = False
        texts += [part["text"] for part in artifact.get("parts", []) if part.get("text")]
    result["text"] = "\n".join(texts)
    return result


def _error(exc: Exception) -> dict:
    detail = str(exc).strip() or type(exc).__name__
    logger.warning("Ops Agent request failed: %s", detail)
    return {"state": "ERROR", "text": f"Ops Agent request failed: {detail}"}


@tool
async def ask_ops_agent(question: str, task_id: str = "") -> dict:
    """Ask AWS Ops Agent about this AWS account: resource health, logs, cost, architecture, topology.

    Use for read-only operational questions. The answer can take several minutes, and this
    tool waits up to 20 minutes. For root cause analysis of an incident use
    start_ops_investigation instead. The returned text may include the agent's intermediate
    step notes before the answer.

    Args:
        question: A self-contained question naming the resource, region and time range.
        task_id: task_id from a previous answer, to continue that conversation.
    """
    try:
        return await _stream_chat(question, task_id)
    except Exception as exc:
        return _error(exc)


@tool
async def start_ops_investigation(description: str) -> dict:
    """Start an AWS Ops Agent root cause investigation of an incident.

    Use only when the user asks to investigate a failure. It costs more than a question and
    returns at once with a task_id; the analysis takes several minutes. Tell the user the
    task_id, then read the outcome with get_ops_investigation. Do not start it twice.

    Args:
        description: Symptom, affected resource, region and when it started.
    """
    try:
        return _result(await _send("investigation", description))
    except Exception as exc:
        return _error(exc)


@tool
async def get_ops_investigation(task_id: str) -> dict:
    """Get the state and result of an AWS Ops Agent investigation.

    While state is SUBMITTED or WORKING the analysis is still running; report that to the
    user instead of calling this repeatedly.

    Args:
        task_id: task_id returned by start_ops_investigation.
    """
    if not _TASK_ID.fullmatch(task_id):
        return {"state": "ERROR", "text": "Invalid task_id."}
    try:
        task = await _request("GET", f"/a2a/tasks/{task_id}", params={"tenant": "investigation"})
        return _result(task)
    except Exception as exc:
        return _error(exc)


def get_ops_agent_tools() -> list:
    """Return the Ops Agent tools, or an empty list when no Agent Space is configured."""
    if not _settings()[0]:
        return []
    return [ask_ops_agent, start_ops_investigation, get_ops_investigation]
