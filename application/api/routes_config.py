import ipaddress
import logging
import os
import json
import socket
from urllib.parse import urlsplit

import httpx
from fastapi import APIRouter, Depends, HTTPException, Request
from pydantic import BaseModel

try:
    from application import cognito_auth, utils
    from application.api.routes_auth import (
        get_optional_user_id,
        local_auth_bypass_enabled,
        require_user_id,
    )
    from application.api.routes_admin import is_admin_user, require_admin
    from application.llm_gateway_models import ui_models_for_gateway_ids
except ImportError:
    import cognito_auth  # type: ignore
    import utils
    from routes_auth import (  # type: ignore
        get_optional_user_id,
        local_auth_bypass_enabled,
        require_user_id,
    )
    from routes_admin import is_admin_user, require_admin  # type: ignore
    from llm_gateway_models import ui_models_for_gateway_ids  # type: ignore


logger = logging.getLogger("routes_config")

router = APIRouter(prefix="/api/config", tags=["config"])

_APPLICATION_DIR = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
_RUNTIME_CONFIG_PATH = os.path.normpath(
    os.path.join(_APPLICATION_DIR, "..", "runtime_agent", "langgraph", "config.json")
)

MODELS = [
    "Claude 5.6 Opus",
    "Claude 5.6 Sonnet",
    "Claude 5.5 Opus",
    "Claude 5.5 Sonnet",
    "Claude 5.0 Sonnet",
    "Claude 5.0 Opus",
    "Claude 4.6 Sonnet",
    "Claude Fable 5",
    "Claude Fable 5.1",
    "Claude 4.8 Opus",
    "Claude 4.7 Opus",
    "Claude 4.6 Opus",
    "Claude 4.5 Opus",
    "Claude 4.5 Sonnet",
    "Claude 4.5 Haiku",
    "OpenAI GPT 5.4",
    "OpenAI GPT 5.5",
    "OpenAI GPT 6.3 Astra",
    "OpenAI GPT 6.2 Astra",
    "OpenAI GPT 6.2 Sol",
    "OpenAI GPT 6 Astra",
    "OpenAI GPT 6.1 Sol",
    "OpenAI GPT 6 Sol",
    "OpenAI GPT 6 Luna",
    "OpenAI GPT 5.6 Sol",
    "OpenAI GPT 5.6 Terra",
    "OpenAI GPT 5.6 Luna",
    "OpenAI OSS 120B",
    "OpenAI OSS 20B",
    "Kimi K3",
    "Amazon Ergo",
]

DEFAULT_MODEL = "Claude 5.0 Sonnet"
DEFAULT_GATEWAY_MODEL = "Claude 5.0 Sonnet"


def load_capability_list_from_path(path: str) -> list[str]:
    """Read a mcp.list / skills.list file, sorted alphabetically (case-insensitive).

    Sorted here, not in the file: per-user skills.list is append-only (new
    builtin / discovered skills are added at the end), so the file order drifts.
    """
    try:
        with open(path, "r", encoding="utf-8") as f:
            names = [
                line.strip()
                for line in f
                if line.strip() and not line.strip().startswith("#")
            ]
        return sorted(names, key=lambda n: (n.casefold(), n))
    except FileNotFoundError:
        logger.warning("Capability list not found: %s", path)
        return []


def load_capability_list(filename: str) -> list[str]:
    path = os.path.join(_APPLICATION_DIR, filename)
    return load_capability_list_from_path(path)


class LlmGatewaySettings(BaseModel):
    url: str = ""
    # Empty string means "keep existing stored key" (never echoed to clients).
    key: str = ""


def _llm_gateway_from_config() -> tuple[str, str]:
    cfg = utils.load_config()
    url = (cfg.get("llm_gateway_url") or "").strip().rstrip("/")
    key = utils.get_llm_gateway_key()
    return url, key


def _save_llm_gateway(url: str, key: str | None = None) -> None:
    """Persist gateway URL; update key only when a non-empty value is provided."""
    updates: dict[str, str] = {
        "llm_gateway_url": url.rstrip("/"),
    }
    if key:
        updates["llm_gateway_key"] = key
    utils.persist_config_updates(updates)
    if key:
        utils.sync_llm_gateway_key_secret(key)
    # Keep AgentCore runtime config in sync for image rebuilds / local runs.
    try:
        if os.path.isfile(_RUNTIME_CONFIG_PATH):
            with open(_RUNTIME_CONFIG_PATH, "r", encoding="utf-8") as f:
                runtime_cfg = json.load(f)
            if not isinstance(runtime_cfg, dict):
                runtime_cfg = {}
            runtime_cfg.update(updates)
            with open(_RUNTIME_CONFIG_PATH, "w", encoding="utf-8") as f:
                json.dump(runtime_cfg, f, indent=2, ensure_ascii=False)
                f.write("\n")
            logger.info("Synced llm gateway settings to runtime config.json")
    except Exception as exc:
        logger.warning("Failed to sync runtime config.json: %s", exc)


def _gateway_allowed_hosts() -> list[str]:
    """Optional host allowlist (LLM_GATEWAY_ALLOWED_HOSTS, comma separated).

    An entry starting with "." matches any subdomain (".example.com").
    """
    raw = os.environ.get("LLM_GATEWAY_ALLOWED_HOSTS", "")
    return [h.strip().lower() for h in raw.split(",") if h.strip()]


def _host_allowed(host: str, allowed: list[str]) -> bool:
    return any(
        host == a or (a.startswith(".") and host.endswith(a)) for a in allowed
    )


def _validate_gateway_url(url: str, *, allow_insecure_local: bool = False) -> str:
    """Return an error message when ``url`` is not an acceptable gateway URL."""
    try:
        parts = urlsplit(url)
        host = (parts.hostname or "").lower()
        port = parts.port
    except ValueError:
        return "올바르지 않은 URL입니다."
    if parts.username or parts.password:
        return "URL에 인증 정보를 포함할 수 없습니다."
    if not host:
        return "올바르지 않은 URL입니다."
    if parts.scheme != "https" and not (allow_insecure_local and parts.scheme == "http"):
        return "https URL만 사용할 수 있습니다."
    if allow_insecure_local:
        return ""  # local dev (ALLOW_LOCAL_AUTH_BYPASS): skip host/IP checks
    allowed = _gateway_allowed_hosts()
    if allowed and not _host_allowed(host, allowed):
        return "허용되지 않은 gateway 호스트입니다."
    try:
        infos = socket.getaddrinfo(host, port or 443, proto=socket.IPPROTO_TCP)
    except socket.gaierror:
        return "호스트를 확인할 수 없습니다."
    for info in infos:
        ip = ipaddress.ip_address(info[4][0].split("%")[0])
        if (
            ip.is_private
            or ip.is_loopback
            or ip.is_link_local
            or ip.is_reserved
            or ip.is_multicast
            or ip.is_unspecified
        ):
            return "사설/루프백/링크로컬 주소는 사용할 수 없습니다."
    return ""


def _probe_llm_gateway(url: str, key: str, *, timeout: float = 15.0) -> dict:
    models_url = f"{url.rstrip('/')}/v1/models"
    try:
        with httpx.Client(timeout=timeout, follow_redirects=False) as client:
            response = client.get(
                models_url,
                headers={"Authorization": f"Bearer {key}"},
            )
        if response.status_code >= 400:
            logger.warning(
                "LLM Gateway verify failed: status=%s body=%s",
                response.status_code,
                response.text[:300],
            )
            return {
                "ok": False,
                "message": f"모델 확인 실패 (HTTP {response.status_code})",
                "models": [],
                "ui_models": [],
            }
        payload = response.json()
        models = [
            item.get("id")
            for item in (payload.get("data") or [])
            if isinstance(item, dict) and item.get("id")
        ]
        ui_models = ui_models_for_gateway_ids(models, preferred_order=MODELS)
        return {
            "ok": True,
            "message": (
                f"모델 {len(ui_models)}개 확인됨"
                if ui_models
                else f"등록 모델 {len(models)}개 (UI 매핑 없음)"
            ),
            "models": models,
            "ui_models": ui_models,
        }
    except Exception as exc:
        logger.exception("LLM Gateway verify error")
        return {
            "ok": False,
            "message": f"모델 확인 요청 실패: {exc}",
            "models": [],
            "ui_models": [],
        }


def _gateway_ui_models() -> list[str]:
    """Resolve UI model list from live gateway, or mapped catalog fallback."""
    url, key = _llm_gateway_from_config()
    if not url or not key:
        return []

    result = _probe_llm_gateway(url, key, timeout=5.0)
    if result.get("ok") and result.get("ui_models"):
        return result["ui_models"]

    return ui_models_for_gateway_ids(None, preferred_order=MODELS)


@router.get("")
def get_config(request: Request):
    """Return public auth bootstrap fields; full capability lists only when logged in.

    Unauthenticated clients get only what the login screen needs
    (project name, Google OAuth client id, local-auth bypass flag).
    Model / MCP / skill catalogs and gateway details require a session.
    """
    config = utils.load_config()
    public = {
        "projectName": config.get("projectName", "agent"),
        "google_client_id": (config.get("google_client_id") or "").strip(),
        "local_auth_bypass": local_auth_bypass_enabled(request),
        "cognito_login": cognito_auth.is_configured(),
    }

    session_user = get_optional_user_id(request)
    if not session_user:
        return public

    # Builtins + the user's own skills (S3 {user}/skills/), computed per request.
    skill_options = [
        s
        for s in utils.list_user_skills(session_user)
        if not str(s).strip().lower().startswith("canva-")
    ]
    logger.info("Loaded skills (%d)", len(skill_options))
    # Canva MCP is disabled (see canva_auth.DISABLED / canva-mcp.md).
    mcp_options = [m for m in load_capability_list("mcp.list") if str(m).strip().lower() != "canva"]
    # Prefer per-user settings.json; fall back to favorite_tools.json.
    default_skills, default_mcp = utils.get_user_tool_defaults(session_user)
    default_skills = [s for s in default_skills if s in skill_options]
    default_mcp = [m for m in default_mcp if m in mcp_options]
    if not default_skills and "skill-creator" in skill_options:
        default_skills = ["skill-creator"]
    if not default_mcp:
        logger.info("No initial MCP defaults matched current capability list")
    gateway_url, gateway_key = _llm_gateway_from_config()
    gateway_configured = bool(gateway_url and gateway_key)
    gateway_models = _gateway_ui_models()
    default_gateway_model = (
        DEFAULT_GATEWAY_MODEL
        if DEFAULT_GATEWAY_MODEL in gateway_models
        else (gateway_models[0] if gateway_models else DEFAULT_MODEL)
    )
    # Per-user Settings (model / Guardrail / Memory / LLM Gateway) shared by all tasks.
    flags = utils.get_user_task_feature_flags(session_user)
    preferred_model = utils.get_user_preferred_model(session_user)
    default_model = preferred_model or DEFAULT_MODEL
    if default_model not in MODELS and default_model not in gateway_models:
        default_model = DEFAULT_MODEL
    oauth_status = {"notion": {"connected": False, "fresh": False, "write": False}}
    try:
        if session_user:
            try:
                from application import notion_auth
            except ImportError:
                import notion_auth
            oauth_status["notion"] = notion_auth.status_for_user(session_user)
    except Exception:
        logger.exception("Failed to load MCP OAuth status for config")
    notion_status = oauth_status["notion"]
    drive_status = {"connected": False, "fresh": False, "scopes": []}
    try:
        try:
            from application import google_drive_auth
        except ImportError:
            import google_drive_auth

        drive_status = google_drive_auth.status_for_user(session_user)
    except Exception:
        logger.exception("Failed to load Google Drive status for config")

    gmail_status = {"connected": False, "fresh": False, "scopes": []}
    try:
        try:
            from application import google_gmail_auth
        except ImportError:
            import google_gmail_auth

        gmail_status = google_gmail_auth.status_for_user(session_user)
    except Exception:
        logger.exception("Failed to load Gmail status for config")

    calendar_status = {"connected": False, "fresh": False, "scopes": []}
    try:
        try:
            from application import google_calendar_auth
        except ImportError:
            import google_calendar_auth

        calendar_status = google_calendar_auth.status_for_user(session_user)
    except Exception:
        logger.exception("Failed to load Calendar status for config")

    return {
        **public,
        "is_admin": is_admin_user(session_user)
        or local_auth_bypass_enabled(request),

        "skills": skill_options,
        "mcp_servers": mcp_options,
        "models": MODELS,
        "gateway_models": gateway_models,
        "default_model": default_model,
        "default_gateway_model": default_gateway_model,
        "default_skills": default_skills,
        "default_mcp_servers": default_mcp,
        "default_guardrail_enabled": flags["guardrail_enabled"],
        "default_memory_enabled": flags["memory_enabled"],
        "default_llm_gateway_enabled": (
            flags["llm_gateway_enabled"] and gateway_configured
        ),
        "llm_gateway_configured": gateway_configured,
        "notion_connected": bool(notion_status.get("connected")),
        "notion_fresh": bool(notion_status.get("fresh")),
        "google_drive_connected": bool(drive_status.get("connected")),
        "google_drive_fresh": bool(drive_status.get("fresh")),
        "google_drive_scopes": list(drive_status.get("scopes") or []),
        "google_drive_refreshable": bool(drive_status.get("refreshable")),
        "google_gmail_connected": bool(gmail_status.get("connected")),
        "google_gmail_fresh": bool(gmail_status.get("fresh")),
        "google_gmail_scopes": list(gmail_status.get("scopes") or []),
        "google_gmail_refreshable": bool(gmail_status.get("refreshable")),
        "google_calendar_connected": bool(calendar_status.get("connected")),
        "google_calendar_fresh": bool(calendar_status.get("fresh")),
        "google_calendar_scopes": list(calendar_status.get("scopes") or []),
        "google_calendar_refreshable": bool(calendar_status.get("refreshable")),
    }


@router.get("/llm-gateway")
def get_llm_gateway(_user_id: str = Depends(require_user_id)):
    """Any logged-in user. Never returns the secret key to the browser."""
    url, key = _llm_gateway_from_config()
    return {
        "url": url,
        "configured": bool(url and key),
        "key_configured": bool(key),
    }


@router.post("/llm-gateway/verify")
def verify_llm_gateway(
    request: Request,
    body: LlmGatewaySettings | None = None,
    admin_id: str = Depends(require_admin),
):
    """Admin only. Probe gateway /v1/models; save on success.

    Empty ``key`` keeps the stored key, but only when the URL is unchanged:
    the stored key is never sent to a different URL. The key is never
    included in the response.
    """

    stored_url, stored_key = _llm_gateway_from_config()
    if body is not None:
        url = (body.url or "").strip().rstrip("/") or stored_url
        submitted_key = (body.key or "").strip()
        key = submitted_key or stored_key
        key_provided = bool(submitted_key)
    else:
        url, key = stored_url, stored_key
        key_provided = False

    if not url or not key:
        return {
            "ok": False,
            "message": "url과 key가 모두 필요합니다. (Key는 비워두면 기존 값을 사용합니다)",
            "models": [],
            "ui_models": [],
        }

    url_changed = url != stored_url
    if url_changed:
        if not key_provided:
            return {
                "ok": False,
                "message": "URL을 변경하려면 Key도 함께 입력해야 합니다.",
                "models": [],
                "ui_models": [],
            }
        error = _validate_gateway_url(
            url, allow_insecure_local=local_auth_bypass_enabled(request)
        )
        if error:
            logger.warning("LLM gateway URL rejected (admin=%s): %s", admin_id, error)
            return {"ok": False, "message": error, "models": [], "ui_models": []}

    result = _probe_llm_gateway(url, key)
    if result.get("ok"):
        _save_llm_gateway(url, key if key_provided else None)
        logger.info(
            "LLM gateway config saved by admin=%s url_changed=%s key_updated=%s",
            admin_id,
            url_changed,
            key_provided,
        )
    return result
