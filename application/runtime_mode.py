import logging
import os

logger = logging.getLogger("runtime_mode")

BACKEND_MODE = "agentcore"


def backend_mode_label() -> str:
    return BACKEND_MODE


def use_agentcore_runtime() -> bool:
    """Agent inference always goes through AgentCore invoke_agent_runtime."""
    return True


def ensure_agentcore_backend() -> None:
    """Reject docker/local agent backend overrides at startup."""
    forced = os.environ.get("AGENT_BACKEND", "").strip().lower()
    if forced in {"docker", "local", "run_agent_in_docker"}:
        logger.warning(
            "AGENT_BACKEND=%s is ignored; backend always uses AgentCore runtime",
            forced,
        )

    use_docker = os.environ.get("USE_DOCKER_AGENT", "").strip().lower()
    if use_docker in {"1", "true", "yes"}:
        logger.warning(
            "USE_DOCKER_AGENT is ignored; backend always uses AgentCore runtime",
        )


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
    files=None,
    task_id=None,
    elicitation_response=None,
):
    """Dispatch agent calls to AgentCore runtime only.

    LLM Gateway follows the caller toggle and the shared config URL/key.
    """
    from application import agentcore_client
    from application import utils as app_utils

    if not use_agentcore_runtime():
        raise RuntimeError("AgentCore runtime is required for agent execution")

    cfg = app_utils.load_config()
    gateway_url = (cfg.get("llm_gateway_url") or "").strip().rstrip("/")
    gateway_key = ""
    effective_enabled = bool(llm_gateway_enabled)

    if effective_enabled:
        gateway_key = app_utils.get_llm_gateway_key()

    if effective_enabled and not (gateway_url and gateway_key):
        logger.warning(
            "LLM Gateway requested but url/key missing; falling back to Bedrock"
        )
        effective_enabled = False
        gateway_url = ""
        gateway_key = ""

    drive_token = None
    try:
        try:
            from application import google_drive_auth
        except ImportError:
            import google_drive_auth

        if google_drive_auth.mcp_selected(mcp_servers):
            drive_token = google_drive_auth.get_access_token(user_id)
            if not drive_token:
                # Allow slightly stale token through; Google may still accept it briefly.
                drive_token = google_drive_auth.get_access_token(
                    user_id, allow_expired=True
                )
                if drive_token:
                    logger.warning(
                        "Google Drive token expired/near-expiry for %s; "
                        "passing stored token (reconnect recommended)",
                        user_id,
                    )
                else:
                    logger.warning(
                        "drive MCP selected but no Google Drive token for %s",
                        user_id,
                    )
    except Exception as e:
        logger.warning("Google Drive token lookup failed: %s", e)

    gmail_token = None
    try:
        try:
            from application import google_gmail_auth
        except ImportError:
            import google_gmail_auth

        if google_gmail_auth.mcp_selected(mcp_servers):
            gmail_token = google_gmail_auth.get_access_token(
                user_id
            ) or google_gmail_auth.get_access_token(user_id, allow_expired=True)
            if not gmail_token:
                logger.warning(
                    "gmail MCP selected but no Gmail token for %s", user_id
                )
    except Exception as e:
        logger.warning("Gmail token lookup failed: %s", e)

    calendar_token = None
    try:
        try:
            from application import google_calendar_auth
        except ImportError:
            import google_calendar_auth

        if google_calendar_auth.mcp_selected(mcp_servers):
            calendar_token = google_calendar_auth.get_access_token(
                user_id
            ) or google_calendar_auth.get_access_token(user_id, allow_expired=True)
            if not calendar_token:
                logger.warning(
                    "calendar MCP selected but no Calendar token for %s", user_id
                )
    except Exception as e:
        logger.warning("Calendar token lookup failed: %s", e)

    notion_token = None
    try:
        try:
            from application import notion_auth
        except ImportError:
            import notion_auth

        if notion_auth.mcp_selected(mcp_servers):
            # get_access_token refreshes with the refresh token when near expiry.
            notion_token = notion_auth.get_access_token(user_id) or notion_auth.get_access_token(
                user_id, allow_expired=True
            )
            if not notion_token:
                logger.warning(
                    "notion-remote MCP selected but no Notion token for %s", user_id
                )
    except Exception as e:
        logger.warning("Notion token lookup failed: %s", e)

    # Canva MCP is disabled (localhost OAuth paste-back UX). See canva_auth.DISABLED.
    mcp_oauth_tokens: dict[str, str] = {}

    return agentcore_client.run_agent(
        prompt,
        user_id,
        mcp_servers,
        model_name,
        runtime_session_id,
        notification_queue=notification_queue,
        skill_list=skill_list,
        guardrail_enabled=guardrail_enabled,
        memory_enabled=memory_enabled,
        llm_gateway_enabled=effective_enabled,
        llm_gateway_url=gateway_url or None,
        llm_gateway_key=gateway_key or None,
        google_drive_access_token=drive_token,
        google_gmail_access_token=gmail_token,
        google_calendar_access_token=calendar_token,
        notion_access_token=notion_token,
        mcp_oauth_tokens=mcp_oauth_tokens,
        files=files,
        task_id=task_id,
        elicitation_response=elicitation_response,
    )
