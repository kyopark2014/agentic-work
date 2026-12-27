import logging
import sys
import json
import traceback
import boto3
import os

logging.basicConfig(
    level=logging.INFO,  # Default to INFO level
    format='%(filename)s:%(lineno)d | %(message)s',
    handlers=[
        logging.StreamHandler(sys.stderr)
    ]
)
logger = logging.getLogger("utils")

workingDir = os.path.dirname(os.path.abspath(__file__))
config_path = os.path.join(workingDir, "config.json")
# Prefer AgentCore /mnt/workspace; local fallback is .session_storage.
SESSION_STORAGE_DIR = os.environ.get(
    "SESSION_STORAGE_DIR",
    "/mnt/workspace"
    if os.path.isdir("/mnt/workspace")
    else os.path.join(workingDir, ".session_storage"),
)
SKILLS_DIR = os.path.join(workingDir, "skills")


# Huge MCP/tool payloads (e.g. raw HTML) overwhelm non-blocking stdout and SSE.
LOG_TRUNCATE_CHARS = 2_000
STREAM_TRUNCATE_CHARS = 8_000
_TRUNCATE_SUFFIX = "\n...[truncated {omitted} chars]"


def truncate_text(text: object, max_chars: int, *, suffix_template: str = _TRUNCATE_SUFFIX) -> str:
    """Return a string capped at max_chars for safe logging / SSE display."""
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
    suffix = suffix_template.format(omitted=omitted)
    keep = max(0, max_chars - len(suffix))
    return text[:keep] + suffix


def truncate_for_log(text: object, max_chars: int = LOG_TRUNCATE_CHARS) -> str:
    return truncate_text(text, max_chars)


def truncate_for_stream(text: object, max_chars: int = STREAM_TRUNCATE_CHARS) -> str:
    return truncate_text(text, max_chars)



def sanitize_user_path_segment(user_id: str | None) -> str | None:
    """Return a safe single path segment for per-user workspace folders, or None.

    The full login id (email) is the segment, lowercased, so users on different
    domains never share storage.
    """
    if not user_id:
        return None
    segment = str(user_id).strip()
    # Collapse path separators so user_id cannot escape the intended prefix.
    segment = (
        segment.replace("/", "_").replace("\\", "_").replace("..", "_")
    ).lower()
    return segment or None


def get_user_artifacts_dir(user_id: str | None) -> str:
    """Absolute path to {SESSION_STORAGE_DIR}/{user_id}/artifacts (does not create)."""
    segment = sanitize_user_path_segment(user_id) or "default"
    return os.path.join(SESSION_STORAGE_DIR, segment, "artifacts")


# Directories already created in this process. The workspace is an S3 Files mount, so each
# makedirs costs ~0.2-0.5s even when the directory exists; langgraph_agent and skill both
# prepare the same paths per request, so only the first call touches the filesystem.
_ensured_dirs: set[str] = set()


def _ensure_dir_once(path: str) -> bool:
    """Create ``path`` unless it was already ensured. Returns True when it did the work."""
    if path in _ensured_dirs:
        return False  # no stat either: on the mount any filesystem call is a round trip
    os.makedirs(path, exist_ok=True)
    _ensured_dirs.add(path)
    return True


def ensure_user_artifacts_dir(user_id: str | None) -> str:
    """Create {SESSION_STORAGE_DIR}/{user_id}/artifacts if needed and return it."""
    artifacts_dir = get_user_artifacts_dir(user_id)
    if _ensure_dir_once(artifacts_dir):
        logger.info("user artifacts dir ready: %s", artifacts_dir)
    return artifacts_dir


def get_user_skills_dir(user_id: str | None) -> str:
    """Absolute path to {SESSION_STORAGE_DIR}/{user_id}/skills (does not create)."""
    segment = sanitize_user_path_segment(user_id) or "default"
    return os.path.join(SESSION_STORAGE_DIR, segment, "skills")


def ensure_user_skills_dir(user_id: str | None) -> str:
    """Create {SESSION_STORAGE_DIR}/{user_id}/skills if needed and return it."""
    skills_dir = get_user_skills_dir(user_id)
    if _ensure_dir_once(skills_dir):
        logger.info("user skills dir ready: %s", skills_dir)
    return skills_dir


def get_user_graph_dir(user_id: str | None) -> str:
    """Absolute path to {SESSION_STORAGE_DIR}/{user_id}/graph (does not create)."""
    segment = sanitize_user_path_segment(user_id)
    if not segment:
        segment = "default"
    return os.path.join(SESSION_STORAGE_DIR, segment, "graph")


def is_hybrid_graph_search_enabled() -> bool:
    """True when config.json hybrid_graph_search is enable (embedding vector search)."""
    cfg = load_config() or {}
    raw = str(cfg.get("hybrid_graph_search") or "").strip().lower()
    return raw in {"enable", "enabled", "on", "true", "1", "yes"}


def list_skill_dir_names(skills_dir: str) -> list[str]:
    """Return subdirectory names that contain SKILL.md under skills_dir."""
    if not os.path.isdir(skills_dir):
        return []
    names: list[str] = []
    try:
        entries = sorted(os.listdir(skills_dir))
    except OSError as e:
        logger.warning("Failed to list skills directory %s: %s", skills_dir, e)
        return []
    for entry in entries:
        if os.path.isfile(os.path.join(skills_dir, entry, "SKILL.md")):
            names.append(entry)
    return names


def builtin_skill_names() -> list[str]:
    """Builtin skill names discovered by scanning SKILLS_DIR for SKILL.md."""
    return list_skill_dir_names(SKILLS_DIR)


def load_config():
    config = None

    try: 
        with open(config_path, "r", encoding="utf-8") as f:
            config = json.load(f)
    except Exception as e:
        logger.error(f"Error loading config: {e}")
        config = {}

        session = boto3.Session()
        region = session.region_name
        config['region'] = region
        config['projectName'] = "power-trade"
        
        sts = boto3.client("sts")
        response = sts.get_caller_identity()
        accountId = response["Account"]
        config['accountId'] = accountId
        
        with open(config_path, "w", encoding="utf-8") as f:
            json.dump(config, f, indent=2)    
    return config

config = load_config()

accountId = config.get('accountId')
if not accountId:
    sts = boto3.client("sts")
    response = sts.get_caller_identity()
    accountId = response["Account"]
    config['accountId'] = accountId
    with open(config_path, "w", encoding="utf-8") as f:
        json.dump(config, f, indent=2)

bedrock_region = config.get('region', 'us-west-2')
logger.info(f"bedrock_region: {bedrock_region}")
projectName = config.get('projectName', 'power-trade')
logger.info(f"projectName: {projectName}")

def get_contents_type(file_name):
    if file_name.lower().endswith((".jpg", ".jpeg")):
        content_type = "image/jpeg"
    elif file_name.lower().endswith((".pdf")):
        content_type = "application/pdf"
    elif file_name.lower().endswith((".txt")):
        content_type = "text/plain"
    elif file_name.lower().endswith((".csv")):
        content_type = "text/csv"
    elif file_name.lower().endswith((".ppt", ".pptx")):
        content_type = "application/vnd.ms-powerpoint"
    elif file_name.lower().endswith((".doc", ".docx")):
        content_type = "application/msword"
    elif file_name.lower().endswith((".xls")):
        content_type = "application/vnd.ms-excel"
    elif file_name.lower().endswith((".py")):
        content_type = "text/x-python"
    elif file_name.lower().endswith((".js")):
        content_type = "application/javascript"
    elif file_name.lower().endswith((".md")):
        content_type = "text/markdown"
    elif file_name.lower().endswith((".png")):
        content_type = "image/png"
    elif file_name.lower().endswith((".html", ".htm")):
        content_type = "text/html; charset=utf-8"
    else:
        content_type = "no info"    
    return content_type

# api key to use Tavily Search
def _load_tavily_api_key(app_config: dict) -> str:
    """Load Tavily API key from config.json or Secrets Manager."""
    key = app_config.get("tavily_api_key", "")
    if key:
        return key

    region = app_config.get("region", "us-west-2")
    # Shared secret name — matches installer.py / Runtime IAM (tavilyapikey*).
    secret_name = "tavilyapikey"
    secrets_client = boto3.client("secretsmanager", region_name=region)
    try:
        response = secrets_client.get_secret_value(SecretId=secret_name)
        secret_data = json.loads(response["SecretString"])
        key = secret_data.get("tavily_api_key", "")
        if key:
            logger.info(f"tavily_key loaded from Secrets Manager: {secret_name}")
            return key
    except Exception as e:
        logger.debug(f"Could not load Tavily secret {secret_name}: {e}")
    return ""


tavily_key = _load_tavily_api_key(config)
if tavily_key:
    os.environ["TAVILY_API_KEY"] = tavily_key
    logger.info("tavily_key is configured")
else:
    logger.info("tavily_key is not set.")


def _load_notion_api_key(app_config: dict) -> str:
    """Load Notion API key from Secrets Manager only.

    config.json is baked into the image and printed to the logs, so a key there
    is deliberately ignored.
    """
    region = app_config.get("region", "us-west-2")
    # Shared secret name — matches installer.py / Runtime IAM (notionapikey*).
    secret_name = "notionapikey"
    secrets_client = boto3.client("secretsmanager", region_name=region)
    try:
        response = secrets_client.get_secret_value(SecretId=secret_name)
        secret_data = json.loads(response["SecretString"])
        key = (secret_data.get("notion_api_key") or "").strip()
        if key:
            logger.info(f"notion_api_key loaded from Secrets Manager: {secret_name}")
            return key
    except Exception as e:
        logger.warning(f"Could not load Notion secret {secret_name}: {e}")
    return ""


notion_api_key = _load_notion_api_key(config)
if notion_api_key:
    os.environ["NOTION_API_KEY"] = notion_api_key
    os.environ["NOTION_TOKEN"] = notion_api_key
    logger.info("notion_api_key is configured")
else:
    logger.info("notion_api_key is not set.")


def _load_scrapecreators_api_key(app_config: dict) -> str:
    """Load ScrapeCreators API key from env, config.json, or Secrets Manager.

    Used by the last30days skill for TikTok / Instagram (and optional Reddit /
    YouTube backfill). Process env wins so local overrides work without SM.
    """
    key = (os.environ.get("SCRAPECREATORS_API_KEY") or "").strip()
    if key:
        return key

    key = (app_config.get("scrapecreators_api_key") or "").strip()
    if key:
        return key

    region = app_config.get("region", "us-west-2")
    secret_name = "scrapecreatorsapikey"
    secrets_client = boto3.client("secretsmanager", region_name=region)
    try:
        response = secrets_client.get_secret_value(SecretId=secret_name)
        secret_data = json.loads(response["SecretString"])
        key = (secret_data.get("scrapecreators_api_key") or "").strip()
        if key:
            logger.info(f"scrapecreators_api_key loaded from Secrets Manager: {secret_name}")
            return key
    except Exception as e:
        logger.debug(f"Could not load ScrapeCreators secret {secret_name}: {e}")
    return ""


scrapecreators_key = _load_scrapecreators_api_key(config)
if scrapecreators_key:
    os.environ["SCRAPECREATORS_API_KEY"] = scrapecreators_key
    # last30days: TikTok/Instagram activate on key alone; comments need INCLUDE_SOURCES.
    if not (os.environ.get("INCLUDE_SOURCES") or "").strip():
        os.environ["INCLUDE_SOURCES"] = (
            "tiktok,instagram,youtube_comments,tiktok_comments,instagram_comments"
        )
    logger.info("scrapecreators_api_key is configured")
else:
    logger.info("scrapecreators_api_key is not set.")


def _load_monid_api_key(app_config: dict) -> str:
    """Load Monid API key from env, config.json, or Secrets Manager.

    Used by the last30days skill for X/Twitter search. Process env wins so
    local overrides work without Secrets Manager.
    """
    key = (os.environ.get("MONID_API_KEY") or "").strip()
    if key:
        return key

    key = (app_config.get("monid_api_key") or "").strip()
    if key:
        return key

    region = app_config.get("region", "us-west-2")
    secret_name = "monidapikey"
    secrets_client = boto3.client("secretsmanager", region_name=region)
    try:
        response = secrets_client.get_secret_value(SecretId=secret_name)
        secret_data = json.loads(response["SecretString"])
        key = (
            secret_data.get("monid_api_key")
            or secret_data.get("MONID_API_KEY")
            or ""
        ).strip()
        if key:
            logger.info(f"monid_api_key loaded from Secrets Manager: {secret_name}")
            return key
    except Exception as e:
        logger.debug(f"Could not load Monid secret {secret_name}: {e}")
    return ""


monid_key = _load_monid_api_key(config)
if monid_key:
    os.environ["MONID_API_KEY"] = monid_key
    logger.info("monid_api_key is configured")
else:
    logger.info("monid_api_key is not set.")


def _load_supadata_api_key(app_config: dict) -> str:
    """Load Supadata API key from env, config.json, or Secrets Manager.

    Used by youtube-advisor when YouTube blocks the runtime IP. Process env
    wins so local overrides work without Secrets Manager.
    """
    key = (os.environ.get("SUPADATA_API_KEY") or "").strip()
    if key:
        return key

    key = (app_config.get("supadata_api_key") or "").strip()
    if key:
        return key

    region = app_config.get("region", "us-west-2")
    secret_name = "supadataapikey"
    secrets_client = boto3.client("secretsmanager", region_name=region)
    try:
        response = secrets_client.get_secret_value(SecretId=secret_name)
        secret_data = json.loads(response["SecretString"])
        key = (
            secret_data.get("supadata_api_key")
            or secret_data.get("SUPADATA_API_KEY")
            or ""
        ).strip()
        if key:
            logger.info(f"supadata_api_key loaded from Secrets Manager: {secret_name}")
            return key
    except Exception as e:
        logger.debug(f"Could not load Supadata secret {secret_name}: {e}")
    return ""


supadata_key = _load_supadata_api_key(config)
if supadata_key:
    os.environ["SUPADATA_API_KEY"] = supadata_key
    logger.info("supadata_api_key is configured")
else:
    logger.info("supadata_api_key is not set.")

