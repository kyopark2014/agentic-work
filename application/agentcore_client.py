"""AgentCore runtime client facade (LangGraph AgentCore invoke + SSE)."""

from __future__ import annotations

import json
import logging
import sys

import boto3
from botocore.config import Config

try:
    from application.agentcore_runtime import (
        bedrock_region,
        load_agentcore_config,
        projectName,
        runtime_session_id_for,
        workspace_session_id,
    )
    from application.agentcore_sse import (
        _finalize_agent_result,
        _process_sse_event,
        add_notification,
        normalize_bedrock_message_content,
        tool_info_list,
        tool_name_list,
        tool_result_list,
        tool_slot_update,
        update_streaming_result,
    )
    from application.tool_result_parsers import get_tool_info
except ImportError:
    from agentcore_runtime import (
        bedrock_region,
        load_agentcore_config,
        projectName,
        runtime_session_id_for,
        workspace_session_id,
    )
    from agentcore_sse import (
        _finalize_agent_result,
        _process_sse_event,
        add_notification,
        normalize_bedrock_message_content,
        tool_info_list,
        tool_name_list,
        tool_result_list,
        tool_slot_update,
        update_streaming_result,
    )
    from tool_result_parsers import get_tool_info

logging.basicConfig(
    level=logging.INFO,
    format="%(filename)s:%(lineno)d | %(message)s",
    handlers=[logging.StreamHandler(sys.stderr)],
)
logger = logging.getLogger("agentcore_client")

__all__ = [
    "AgentCoreService",
    "run_agent",
    "load_agentcore_config",
    "runtime_session_id_for",
    "get_tool_info",
    "add_notification",
    "update_streaming_result",
    "tool_slot_update",
    "normalize_bedrock_message_content",
]

AGENTCORE_READ_TIMEOUT_SECONDS = 1200  # SSE gaps while agent runs tools / long LLM turns
AGENTCORE_CONNECT_TIMEOUT_SECONDS = 60
AGENTCORE_MAX_ATTEMPTS = 3
DEFAULT_AGENT_TYPE = "langgraph"


class AgentCoreService:
    """Orchestrates AgentCore runtime resolution, invoke, and stream processing."""

    def __init__(self, region: str | None = None, agent_type: str = DEFAULT_AGENT_TYPE):
        self.region = region or bedrock_region
        self.agent_type = agent_type

    def create_runtime_client(self):
        boto_config = Config(
            read_timeout=AGENTCORE_READ_TIMEOUT_SECONDS,
            connect_timeout=AGENTCORE_CONNECT_TIMEOUT_SECONDS,
            retries={"mode": "standard", "max_attempts": AGENTCORE_MAX_ATTEMPTS},
        )
        return boto3.client(
            "bedrock-agentcore",
            region_name=self.region,
            config=boto_config,
        )

    def resolve_runtime_arn(self, agent_type: str | None = None) -> str | None:
        at = agent_type or self.agent_type
        runtime_name = projectName.replace("-", "_") + "_" + at
        return load_agentcore_config(runtime_name, agent_type=at)

    @staticmethod
    def _schedule_token(user_id, task_id) -> str:
        """Per-user token for the my-schedule skill (never the shared HMAC)."""
        try:
            from application import schedule_auth

            return schedule_auth.mint_user_token(user_id, task_id or "")
        except Exception as exc:
            logger.warning("schedule token not minted: %s", exc)
            return ""

    @staticmethod
    def _cognito_jwt(user_id) -> str:
        """Per-user Cognito ID token forwarded to the JWT-protected MCP runtimes (has email)."""
        try:
            from application import cognito_auth

            return cognito_auth.get_id_token(user_id)
        except Exception as exc:
            logger.warning("cognito jwt not obtained: %s", exc)
            return ""

    @staticmethod
    def _workspace_session_id(user_id) -> str:
        """Per-user AgentCore session; its id scopes the runtime's S3 mount."""
        return workspace_session_id(user_id)

    @staticmethod
    def _identity_token(user_id, runtime_session_id, task_id) -> str:
        """Signed uid/session binding the runtime verifies (it cannot mint one)."""
        try:
            from application import runtime_identity

            return runtime_identity.mint(
                user_id,
                runtime_session_id,
                task_id or "",
                workspace_session_id=workspace_session_id(user_id),
            )
        except Exception as exc:
            logger.warning("runtime identity token not minted: %s", exc)
            return ""

    def build_payload(
        self,
        *,
        prompt,
        user_id,
        mcp_servers,
        model_name,
        runtime_session_id,
        skill_list=None,
        guardrail_enabled=None,
        memory_enabled=None,
        llm_gateway_enabled=None,
        llm_gateway_url=None,
        llm_gateway_key=None,
        google_drive_access_token=None,
        google_gmail_access_token=None,
        google_calendar_access_token=None,
        notion_access_token=None,
        mcp_oauth_tokens=None,
        files=None,
        task_id=None,
        action=None,
        elicitation_response=None,
    ) -> str:
        # The runtime cannot read per-user settings (they live in DynamoDB and
        # only the ECS task role reaches them), so send the flag it needs.
        try:
            from application import utils as _utils

            knowledge_graph_enabled = _utils.is_knowledge_graph_enabled(user_id)
        except Exception:
            knowledge_graph_enabled = True
        return json.dumps(
            {
                "prompt": prompt,
                "knowledge_graph_enabled": bool(knowledge_graph_enabled),
                "mcp_servers": mcp_servers,
                "model_name": model_name,
                "user_id": user_id,
                "skill_list": skill_list or [],
                "guardrail_enabled": (
                    bool(guardrail_enabled) if guardrail_enabled is not None else True
                ),
                "memory_enabled": (
                    bool(memory_enabled) if memory_enabled is not None else True
                ),
                "llm_gateway_enabled": (
                    bool(llm_gateway_enabled) if llm_gateway_enabled is not None else False
                ),
                "llm_gateway_url": llm_gateway_url or "",
                "llm_gateway_key": llm_gateway_key or "",
                "google_drive_access_token": google_drive_access_token or "",
                "google_gmail_access_token": google_gmail_access_token or "",
                "google_calendar_access_token": google_calendar_access_token or "",
                "notion_access_token": notion_access_token or "",
                "mcp_oauth_tokens": mcp_oauth_tokens or {},
                "runtime_session_id": runtime_session_id,
                "task_id": task_id or "",
                "schedule_token": self._schedule_token(user_id, task_id),
                "cognito_jwt": self._cognito_jwt(user_id),
                "identity_token": self._identity_token(
                    user_id, runtime_session_id, task_id
                ),
                "files": files or [],
                **({"action": action} if action else {}),
                **(
                    {"elicitation_response": elicitation_response}
                    if elicitation_response
                    else {}
                ),
            }
        )

    def compact(self, user_id, mcp_servers, model_name, runtime_session_id, task_id=None,
                skill_list=None) -> dict:
        """Manual Compact: ask the runtime to clear old tool results (no LLM call)."""
        payload = self.build_payload(
            prompt="",
            user_id=user_id,
            mcp_servers=mcp_servers,
            model_name=model_name,
            runtime_session_id=runtime_session_id,
            skill_list=skill_list,
            task_id=task_id,
            action="compact",
        )
        arn = self.resolve_runtime_arn()
        if arn is None:
            raise RuntimeError("agent_runtime_arn is not found")
        response = self.create_runtime_client().invoke_agent_runtime(
            agentRuntimeArn=arn,
            runtimeSessionId=self._workspace_session_id(user_id),
            payload=payload,
            qualifier="DEFAULT",
        )
        result: dict = {}
        seen: list[str] = []
        ctype = response.get("contentType", "")
        if "text/event-stream" in ctype:
            for line in response["response"].iter_lines(chunk_size=10):
                line = line.decode("utf-8")
                if line.strip():
                    seen.append(line[:300])
                if not line.startswith("data: "):
                    continue
                try:
                    data = json.loads(line[6:].strip())
                except json.JSONDecodeError:
                    continue
                if isinstance(data.get("compact"), dict):
                    result = data["compact"]
        else:
            body = response["response"].read()
            seen.append(body[:300].decode("utf-8", "replace") if isinstance(body, bytes) else str(body)[:300])
            try:
                data = json.loads(body)
                result = data.get("compact") or {}
            except Exception:
                result = {}
        if not result:
            logger.error("compact: no result (contentType=%s) lines=%s", ctype, seen[:10])
            raise RuntimeError("compact returned no result")
        return result

    def process_event_stream(
        self,
        response,
        notification_queue,
        stream_state: dict,
        cancel_ids: list[str] | None = None,
    ) -> None:
        if "text/event-stream" not in response.get("contentType", ""):
            return

        cancel_ids = [cid for cid in (cancel_ids or []) if cid]
        for line in response["response"].iter_lines(chunk_size=10):
            if cancel_ids:
                from application import run_cancel
                if any(run_cancel.is_cancelled(cid) for cid in cancel_ids):
                    stream_state["cancelled"] = True
                    logger.info(
                        "Cancel detected; stopping AgentCore stream consume (%s)",
                        cancel_ids,
                    )
                    try:
                        response["response"].close()
                    except Exception:
                        pass
                    break
            line = line.decode("utf-8")
            if line:
                print(f"-> {line}")

            if not line.startswith("data: "):
                continue

            data = line[6:].strip()
            # Do not dedupe by payload string: stream text deltas like
            # {"data": " "} / {"data": "니다."} legitimately repeat in one turn.
            if not data:
                continue

            try:
                data_json = json.loads(data)
                _process_sse_event(
                    data_json,
                    notification_queue,
                    stream_state,
                    agent_type=self.agent_type,
                )
            except json.JSONDecodeError:
                logger.info("Not JSON: %s", data)
            except Exception as e:
                logger.error("Error processing data: %s", e, exc_info=True)
                continue

    def run(
        self,
        prompt,
        user_id,
        mcp_servers,
        model_name,
        runtime_session_id,
        notification_queue=None,
        skill_list=None,
        guardrail_enabled=None,
        memory_enabled=None,
        llm_gateway_enabled=None,
        llm_gateway_url=None,
        llm_gateway_key=None,
        google_drive_access_token=None,
        google_gmail_access_token=None,
        google_calendar_access_token=None,
        notion_access_token=None,
        mcp_oauth_tokens=None,
        files=None,
        task_id=None,
        elicitation_response=None,
    ):
        tool_info_list.clear()
        tool_result_list.clear()
        tool_name_list.clear()
        if notification_queue is not None:
            notification_queue.reset()

        references: list = []
        image_url: list = []

        logger.info("user_id: %s", user_id)

        payload = self.build_payload(
            prompt=prompt,
            user_id=user_id,
            mcp_servers=mcp_servers,
            model_name=model_name,
            runtime_session_id=runtime_session_id,
            skill_list=skill_list,
            guardrail_enabled=guardrail_enabled,
            memory_enabled=memory_enabled,
            llm_gateway_enabled=llm_gateway_enabled,
            llm_gateway_url=llm_gateway_url,
            llm_gateway_key=llm_gateway_key,
            google_drive_access_token=google_drive_access_token,
            google_gmail_access_token=google_gmail_access_token,
            google_calendar_access_token=google_calendar_access_token,
            notion_access_token=notion_access_token,
            mcp_oauth_tokens=mcp_oauth_tokens,
            files=files,
            task_id=task_id,
            elicitation_response=elicitation_response,
        )

        agent_runtime_arn = self.resolve_runtime_arn()
        print(f"agent_runtime_arn: {agent_runtime_arn}")
        logger.info("agent_runtime_arn: %s", agent_runtime_arn)
        try:
            payload_log = json.loads(payload)
            if payload_log.get("llm_gateway_key"):
                payload_log["llm_gateway_key"] = "***"
            if payload_log.get("google_drive_access_token"):
                payload_log["google_drive_access_token"] = "***"
            if payload_log.get("google_gmail_access_token"):
                payload_log["google_gmail_access_token"] = "***"
            if payload_log.get("google_calendar_access_token"):
                payload_log["google_calendar_access_token"] = "***"
            if payload_log.get("schedule_token"):
                payload_log["schedule_token"] = "***"
            if payload_log.get("identity_token"):
                payload_log["identity_token"] = "***"
            if payload_log.get("cognito_jwt"):
                payload_log["cognito_jwt"] = "***"
            if payload_log.get("notion_access_token"):
                payload_log["notion_access_token"] = "***"
            if payload_log.get("mcp_oauth_tokens"):
                payload_log["mcp_oauth_tokens"] = {
                    k: "***" for k in payload_log["mcp_oauth_tokens"]
                }
            logger.info("Payload: %s", json.dumps(payload_log, ensure_ascii=False))
        except Exception:
            logger.info("Payload: (omitted)")

        if agent_runtime_arn is None:
            logger.error("agent_runtime_arn is not found")
            return "Error: agent_runtime_arn is not found", []

        try:
            agent_core_client = self.create_runtime_client()
            logger.info("runtime_session_id: %s", runtime_session_id)
            response = agent_core_client.invoke_agent_runtime(
                agentRuntimeArn=agent_runtime_arn,
                runtimeSessionId=self._workspace_session_id(user_id),
                payload=payload,
                qualifier="DEFAULT",
            )

            stream_state = {
                "result": "",
                "current": "",
                "image_url": image_url,
                "references": references,
                "tool_input_cache": {},
            }
            self.process_event_stream(
                response,
                notification_queue,
                stream_state,
                cancel_ids=[runtime_session_id] if runtime_session_id else [],
            )

            result = _finalize_agent_result(
                stream_state["result"],
                stream_state["current"],
                stream_state["references"],
                notification_queue,
            )
            image_url = stream_state["image_url"]

            logger.info("result: %s", result)
            return result, image_url

        except Exception as exc:
            from botocore.exceptions import ReadTimeoutError

            if isinstance(exc, ReadTimeoutError):
                logger.exception(
                    "AgentCore SSE read timed out after %ss (idle gap between stream chunks)",
                    AGENTCORE_READ_TIMEOUT_SECONDS,
                )
                return (
                    "AgentCore 응답 스트림이 시간 초과되었습니다. "
                    "작업이 길면 잠시 후 다시 시도하거나, 질문을 나눠 보내 주세요.",
                    [],
                )
            logger.exception("Unexpected error while running agent")
            return "An error occurred processing your request", []


def run_agent(
    prompt,
    user_id,
    mcp_servers,
    model_name,
    runtime_session_id,
    notification_queue=None,
    skill_list=None,
    guardrail_enabled=None,
    memory_enabled=None,
    llm_gateway_enabled=None,
    llm_gateway_url=None,
    llm_gateway_key=None,
    google_drive_access_token=None,
    google_gmail_access_token=None,
    google_calendar_access_token=None,
    notion_access_token=None,
    mcp_oauth_tokens=None,
    files=None,
    task_id=None,
    elicitation_response=None,
):
    return AgentCoreService().run(
        prompt,
        user_id,
        mcp_servers,
        model_name,
        runtime_session_id,
        notification_queue=notification_queue,
        skill_list=skill_list,
        guardrail_enabled=guardrail_enabled,
        memory_enabled=memory_enabled,
        llm_gateway_enabled=llm_gateway_enabled,
        llm_gateway_url=llm_gateway_url,
        llm_gateway_key=llm_gateway_key,
        google_drive_access_token=google_drive_access_token,
        google_gmail_access_token=google_gmail_access_token,
        google_calendar_access_token=google_calendar_access_token,
        notion_access_token=notion_access_token,
        mcp_oauth_tokens=mcp_oauth_tokens,
        files=files,
        task_id=task_id,
        elicitation_response=elicitation_response,
    )
