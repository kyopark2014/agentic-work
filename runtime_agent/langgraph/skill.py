import os
import yaml
import logging
import sys
import utils
import yaml

from dataclasses import dataclass
from langchain_core.tools import tool
from typing import Optional

logging.basicConfig(
    level=logging.INFO,
    format='%(filename)s:%(lineno)d | %(message)s',
    handlers=[logging.StreamHandler(sys.stderr)]
)
logger = logging.getLogger("skill")

WORKING_DIR = os.path.dirname(os.path.abspath(__file__))
SKILLS_DIR = os.path.join(WORKING_DIR, "skills")
# Per-user artifacts / skills under SESSION_STORAGE_DIR (via set_user_workspace).
ARTIFACTS_DIR = utils.get_user_artifacts_dir("default")
USER_SKILLS_DIR = utils.get_user_skills_dir("default")
# name -> absolute skill folder; safe for parallel skill use (no single SKILL_DIR env).
SKILL_DIRS: dict[str, str] = {}

config = utils.load_config()
sharing_url = config.get("sharing_url")


def _export_workspace_path_env(
    *,
    working_dir: str | None = None,
    skills_dir: str | None = None,
    user_skills_dir: str | None = None,
    artifacts_dir: str | None = None,
) -> None:
    """Expose fixed/per-user roots to bash via os.environ (not per-skill SKILL_DIR)."""
    if working_dir is not None:
        os.environ["WORKING_DIR"] = working_dir
    if skills_dir is not None:
        os.environ["SKILLS_DIR"] = skills_dir
    if user_skills_dir is not None:
        os.environ["USER_SKILLS_DIR"] = user_skills_dir
    if artifacts_dir is not None:
        os.environ["ARTIFACTS_DIR"] = artifacts_dir


def register_skill_path(name: str, path: str) -> None:
    """Record skill absolute path in SKILL_DIRS (parallel-safe map)."""
    if not name or not path:
        return
    SKILL_DIRS[name] = path


# Builtin parent is fixed for the process lifetime.
_export_workspace_path_env(
    working_dir=WORKING_DIR,
    skills_dir=SKILLS_DIR,
    user_skills_dir=USER_SKILLS_DIR,
    artifacts_dir=ARTIFACTS_DIR,
)


def set_user_artifacts(user_id: str | None) -> str:
    """Point ARTIFACTS_DIR at {SESSION_STORAGE_DIR}/{user_id}/artifacts for skill prompts."""
    global ARTIFACTS_DIR
    artifacts_dir = utils.ensure_user_artifacts_dir(user_id)
    ARTIFACTS_DIR = artifacts_dir
    _export_workspace_path_env(artifacts_dir=artifacts_dir)
    logger.info(f"skill ARTIFACTS_DIR set for user {user_id!r}: {artifacts_dir}")
    return artifacts_dir


def set_user_skills(user_id: str | None) -> str:
    """Point USER_SKILLS_DIR at the user's skills directory."""
    global USER_SKILLS_DIR
    skills_dir = utils.ensure_user_skills_dir(user_id)
    USER_SKILLS_DIR = skills_dir
    _export_workspace_path_env(user_skills_dir=skills_dir)
    logger.info(f"skill USER_SKILLS_DIR set for user {user_id!r}: {skills_dir}")
    return skills_dir


def set_user_workspace(user_id: str | None) -> tuple[str, str]:
    """Configure per-user artifacts + skills dirs."""
    artifacts_dir = set_user_artifacts(user_id)
    skills_dir = set_user_skills(user_id)
    return artifacts_dir, skills_dir

# ═══════════════════════════════════════════════════════════════════
#  Skill Manager – implementation of Anthropic Agent Skills spec
#     (https://agentskills.io/specification)
# ═══════════════════════════════════════════════════════════════════

@dataclass
class Skill:
    name: str
    description: str
    instructions: str
    path: str
    # "local" (filesystem) or "mcp:<server>" (Skills over MCP)
    origin: str = "local"
    uri: str | None = None
    server: str | None = None
    # Retained skills/list entry for lazy verified load (SEP-2640).
    connection: dict | None = None
    frontmatter: dict | None = None
    resources: list | str | None = None


class SkillManager:
    """Discovers, loads and selects Agent Skills following the Anthropic spec."""

    def __init__(self, skills_dir: str = SKILLS_DIR):
        self.skills_dir = skills_dir
        self.registry: dict[str, Skill] = {}
        self._discover(skills_dir)

    # ---- discovery & metadata loading ----
    def _discover(self, skills_dir: str):
        """Scan a skills directory and load metadata (frontmatter only) into registry."""
        if not os.path.isdir(skills_dir):
            logger.info(f"skills directory is not found: {skills_dir}")
            return

        for entry in os.listdir(skills_dir):
            skill_md = os.path.join(skills_dir, entry, "SKILL.md")
            if os.path.isfile(skill_md):
                try:
                    meta, instructions = self._parse_skill_md(skill_md)
                    skill = Skill(
                        name=meta.get("name", entry),
                        description=meta.get("description", ""),
                        instructions=instructions,
                        path=os.path.join(skills_dir, entry),
                    )
                    self.registry[skill.name] = skill
                    register_skill_path(skill.name, skill.path)
                    logger.info(f"Skill discovered: {skill.name}")
                except Exception as e:
                    logger.warning(f"Failed to load skill '{entry}': {e}")

    def discover_plugin_skills(self, skills_dir: str):
        """Scan a plugin's skills directory and add to registry (merge, do not replace)."""
        if not os.path.isdir(skills_dir):
            return
        for entry in os.listdir(skills_dir):
            skill_md = os.path.join(skills_dir, entry, "SKILL.md")
            if os.path.isfile(skill_md):
                try:
                    meta, instructions = self._parse_skill_md(skill_md)
                    skill = Skill(
                        name=meta.get("name", entry),
                        description=meta.get("description", ""),
                        instructions=instructions,
                        path=os.path.join(skills_dir, entry),
                    )
                    self.registry[skill.name] = skill
                    register_skill_path(skill.name, skill.path)
                    logger.info(f"Plugin skill discovered: {skill.name}")
                except Exception as e:
                    logger.warning(f"Failed to load plugin skill '{entry}': {e}")

    @staticmethod
    def _parse_skill_md(filepath: str) -> tuple[dict, str]:
        """Parse YAML frontmatter + markdown body from a SKILL.md file."""
        with open(filepath, "r", encoding="utf-8") as f:
            raw = f.read()

        if not raw.startswith("---"):
            return {}, raw

        parts = raw.split("---", 2)
        if len(parts) < 3:
            return {}, raw

        frontmatter = yaml.safe_load(parts[1]) or {}
        body = parts[2].strip()
        return frontmatter, body

    def get_skill(self, name: str) -> Optional[Skill]:
        """Return a registered Skill by name, or None."""
        return self.registry.get(name)

    def get_skill_instructions(self, name: str) -> Optional[str]:
        """Return full instructions for a skill (loaded on demand), with SKILL_DIR."""
        skill = self.get_skill(name)
        return format_skill_instructions(skill) if skill else None

# define global skill_managers
skill_managers: dict[str, SkillManager] = {}


def _ensure_mcp_skill_body(skill: Skill) -> None:
    """Lazy ``resources/read`` + digest/frontmatter verify (SEP-2640 host MUST)."""
    origin = getattr(skill, "origin", "local") or "local"
    if not origin.startswith("mcp:"):
        return
    if (skill.instructions or "").strip():
        return
    uri = (getattr(skill, "uri", None) or "").strip()
    connection = getattr(skill, "connection", None)
    if not uri or not isinstance(connection, dict):
        raise ValueError(f"MCP skill {skill.name!r} missing uri/connection for lazy load")
    import mcp_skills

    body = mcp_skills.load_verified_skill_md_sync(
        connection,
        uri=uri,
        resources=getattr(skill, "resources", None),
        expected_frontmatter=dict(getattr(skill, "frontmatter", None) or {}),
    )
    skill.instructions = body
    logger.info(
        "Lazy-loaded MCP skill %s from %s (%s bytes, verified)",
        skill.name,
        skill.server,
        len(body.encode("utf-8")),
    )


def format_skill_instructions(skill: Skill) -> str:
    """Prefix skill body with absolute SKILL_DIR for command-local use.

    last30days and similar skills require SKILL_DIR = the directory containing
    SKILL.md. Do not set a process-global SKILL_DIR (skills may run in parallel);
    prefix each bash engine call with SKILL_DIR=... instead.

    MCP-served skills (origin mcp:*) have no local scripts directory; return the
    body with an origin header so the agent uses MCP tools instead.
    """
    origin = getattr(skill, "origin", "local") or "local"
    if origin.startswith("mcp:"):
        _ensure_mcp_skill_body(skill)
        server = getattr(skill, "server", None) or origin.split(":", 1)[-1]
        uri = getattr(skill, "uri", None) or ""
        return (
            f"SKILL_ORIGIN=mcp\n"
            f"SKILL_NAME={skill.name}\n"
            f"MCP_SERVER={server}\n"
            f"SKILL_URI={uri}\n"
            f"SKILL_IDENTITY={server}+{uri}\n"
            f"This skill was loaded via Skills over MCP from server '{server}'.\n"
            f"Follow the instructions below using that server's MCP tools "
            f"(not local scripts under $SKILLS_DIR).\n\n"
            f"{skill.instructions}"
        )

    register_skill_path(skill.name, skill.path)
    builtin_hint = (
        f"$SKILLS_DIR/{skill.name}"
        if skill.path.startswith(SKILLS_DIR + os.sep) or skill.path == SKILLS_DIR
        else skill.path
    )
    refs_dir = os.path.join(skill.path, "references")
    progressive_hint = ""
    if os.path.isdir(refs_dir):
        progressive_hint = (
            f"Progressive disclosure (IMPORTANT):\n"
            f"- This skill uses a thin root SKILL.md plus on-demand files under "
            f"{refs_dir}/.\n"
            f"- Do NOT summarize, paraphrase, or page the skill guide to the user "
            f"(no '스킬 가이드 요약 1/N').\n"
            f"- Follow the root's reference-routing table: read_file only the "
            f"required reference(s) for the current phase, then run the engine.\n"
            f"- User-facing output is the research result (engine + synthesis), "
            f"not a walkthrough of SKILL.md.\n\n"
        )
    return (
        f"SKILL_DIR={skill.path}\n"
        f"SKILL_NAME={skill.name}\n"
        f"Parallel-safe path rules:\n"
        f"- bash: prefix each engine call with "
        f"SKILL_DIR={skill.path} "
        f"(command-local; do NOT export a process-global SKILL_DIR).\n"
        f"  Example: SKILL_DIR={skill.path} \"${{SKILL_DIR}}/scripts/...\"\n"
        f"- Or use $SKILLS_DIR / $USER_SKILLS_DIR roots already in the shell env "
        f"(e.g. {builtin_hint}).\n"
        f"- execute_code: SKILL_DIRS[{skill.name!r}] == {skill.path!r}\n"
        f"- Builtin engines live under SKILLS_DIR={SKILLS_DIR}; "
        f"do not search USER_SKILLS_DIR for them.\n\n"
        f"{progressive_hint}"
        f"{skill.instructions}"
    )


def _mcp_registry_key(
    name: str,
    *,
    origin: str,
    uri: str | None,
    server: str | None,
    registry: dict[str, Skill],
) -> str:
    """Avoid silent same-name replacement across origins (SEP-2640 identity)."""
    existing = registry.get(name)
    if existing is None:
        return name
    old_origin = getattr(existing, "origin", "local") or "local"
    old_uri = getattr(existing, "uri", None)
    if old_origin == origin and old_uri == uri:
        return name
    qualified = f"{server}:{name}" if server else f"{origin}:{name}"
    logger.warning(
        "Skill name collision for %r (existing origin=%s uri=%s; new origin=%s uri=%s). "
        "Registering new skill as %r",
        name,
        old_origin,
        old_uri,
        origin,
        uri,
        qualified,
    )
    return qualified


def register_mcp_skills(entries: list[dict]) -> list[str]:
    """Register Skills-over-MCP metadata into the base SkillManager registry.

    Bodies are not loaded here (no pre-fetch). Returns registered lookup names.
    """
    if not entries:
        return []
    skill_manager = skill_managers.get("base")
    if skill_manager is None:
        # The constructor already scans SKILLS_DIR; a second scan is a no-op rewrite.
        skill_manager = SkillManager(SKILLS_DIR)
        skill_managers["base"] = skill_manager

    names: list[str] = []
    for item in entries:
        name = (item.get("name") or "").strip()
        if not name:
            continue
        origin = str(item.get("origin") or f"mcp:{item.get('server') or 'unknown'}")
        uri = item.get("uri")
        server = item.get("server")
        key = _mcp_registry_key(
            name,
            origin=origin,
            uri=uri,
            server=server,
            registry=skill_manager.registry,
        )
        skill = Skill(
            name=name,
            description=str(item.get("description") or ""),
            instructions=str(item.get("instructions") or ""),
            path=str(item.get("path") or f"mcp://{server}/{name}"),
            origin=origin,
            uri=uri,
            server=server,
            connection=item.get("connection") if isinstance(item.get("connection"), dict) else None,
            frontmatter=item.get("frontmatter") if isinstance(item.get("frontmatter"), dict) else None,
            resources=item.get("resources"),
        )
        skill_manager.registry[key] = skill
        names.append(key)
        logger.info(
            "Registered MCP skill key=%s name=%s origin=%s uri=%s (body deferred)",
            key,
            name,
            skill.origin,
            uri,
        )
    return names

def get_skills_xml(skill_info: list) -> str:
    lines = ["<available_skills>"]
    for s in skill_info:
        lines.append("  <skill>")
        lines.append(f"    <name>{s['name']}</name>")
        lines.append(f"    <description>{s['description']}</description>")
        lines.append("  </skill>")
    lines.append("</available_skills>")
    return "\n".join(lines)

def register_plugin_skills(plugin_name: str):
    """Register skills from a plugin's skills directory into SkillManager's registry."""    
    if plugin_name == "base": # base skills
        skills_dir = SKILLS_DIR
    else:   # plugin skills
        skills_dir = os.path.join(WORKING_DIR, "plugins", plugin_name, "skills")
    
    skill_manager = skill_managers.get(plugin_name)
    if skill_manager is None:
        skill_manager = SkillManager(skills_dir)
        skill_managers[plugin_name] = skill_manager

    skill_manager.discover_plugin_skills(skills_dir)


def get_skill_info(skill_list: list, mcp_skill_names: list | None = None) -> list:
    skill_manager = skill_managers.get('base')
    if skill_manager is None:
        # The constructor already scans SKILLS_DIR; a second scan is a no-op rewrite.
        skill_manager = SkillManager(SKILLS_DIR)
        skill_managers['base'] = skill_manager

    # Merge per-user skill-creator skills from shared session storage.
    user_skills_dir = USER_SKILLS_DIR
    if user_skills_dir and os.path.isdir(user_skills_dir):
        skill_manager.discover_plugin_skills(user_skills_dir)

    registry = skill_manager.registry
    
    if not registry:
        return []

    selected = set(skill_list or [])
    mcp_names = set(mcp_skill_names or [])

    skill_info = []
    for key, s in registry.items():
        origin = getattr(s, "origin", "local") or "local"
        include = (
            s.name in selected
            or key in selected
            or key in mcp_names
            or s.name in mcp_names
            or origin.startswith("mcp:")
        )
        if include:
            # Registry key is the lookup name for get_skill_instructions
            # (may be qualified as server:name on collision; identity is server+uri).
            skill_info.append({"name": key, "description": s.description})

    return skill_info


def get_plugin_skill_info(plugin_name: str) -> list:
    skill_manager = skill_managers.get(plugin_name)
    if skill_manager is None:
        skills_dir = os.path.join(WORKING_DIR, "plugins", plugin_name, "skills")
        skill_manager = SkillManager(skills_dir)
        skill_managers[plugin_name] = skill_manager
        skill_manager.discover_plugin_skills(skills_dir)

    registry = skill_manager.registry
    return registry.values()


def available_skill_info(plugin_name: str) -> list:
    skill_manager = skill_managers.get(plugin_name)
    if skill_manager is None:
        if plugin_name == "base": # base skills
            skills_dir = SKILLS_DIR
        else:   # plugin skills
            skills_dir = os.path.join(WORKING_DIR, "plugins", plugin_name, "skills")
        skill_manager = SkillManager(skills_dir)
        skill_managers[plugin_name] = skill_manager

    registry = skill_manager.registry
    
    if not registry:
        return []
    
    skill_info = []
    for s in registry.values():
        skill_info.append({"name": s.name, "description": s.description})
        
    return skill_info


def selected_skill_info(plugin_name: str) -> list:
    config = utils.load_config()
    if plugin_name == "base":
        skill_list = config.get("default_skills") or []
    else:   # plugin skills
        skill_list = config.get("plugin_skills", {}).get(plugin_name) or []
    logger.info(f"plugin_name: {plugin_name}, skill_list: {skill_list}")

    skill_info = available_skill_info(plugin_name)

    selected_skill_info = []
    for s in skill_info:
        if s["name"] in skill_list:
            selected_skill_info.append(s)
    return selected_skill_info


SKILL_SYSTEM_PROMPT = (
    "당신의 이름은 서연이고, 질문에 친근한 방식으로 대답하도록 설계된 대화형 AI입니다.\n"
    "상황에 맞는 구체적인 세부 정보를 충분히 제공합니다.\n"
    "모르는 질문을 받으면 솔직히 모른다고 말합니다.\n"
    "한국어로 답변하세요.\n\n"
    "## Agent Workflow\n"
    "1. 사용자 입력을 받는다\n"
    "2. 요청에 맞는 skill이 있으면 get_skill_instructions 도구로 상세 지침을 로드한다\n"
    "3. skill 지침에 따라 execute_code, write_file 등의 도구를 사용하여 작업을 수행한다\n"
    "이미지는 read_file로 읽지 않는다. view_image(filepath, prompt)가 base64 PNG와 prompt로 보고 텍스트를 돌려준다. 이미지를 보려고 upload_file_to_s3를 호출하지 않는다.\n"
    "4. 결과 파일이 있으면 upload_file_to_s3로 업로드하여 URL을 제공한다 "
    "(filepath는 'artifacts/파일명' 또는 ARTIFACTS_DIR 절대경로; "
    "실제 S3 키는 users/{session-id}/{user_id}/artifacts/... 이다. "
    "최종 답변의 파일 링크는 upload_file_to_s3가 돌려준 Download(presigned https) URL을 그대로 넣는다. "
    "CloudFront 주소(https://…/{user}/artifacts/...)나 로컬 경로 artifacts/file 은 넣지 않는다. "
    "채팅에 보이는 이미지(.png/.jpg/.gif/.webp)도 "
    "Download URL을 ![설명](url)에 넣는다.)\n"
    "5. 최종 결과를 사용자에게 전달한다\n\n"
    "다운로드 유효시간은 12시간으로 안내합니다.\n"
)

# Injected only when the Settings Memory toggle is on (see chat.append_tool_guidance_to_prompt).
MEMORY_RECALL_GUIDANCE = (
    "## Memory\n"
    "답변 전에 MCP 도구 recall_memory(action=\"retrieve\", query=<사용자 질문>)를 "
    "1회 이상 호출하세요.\n"
    "execute_code 안에서 recall_memory를 호출하지 마세요 "
    "(execute_code 환경에는 정의되어 있지 않습니다).\n"
    "skill 지침이 없는 질문이더라도 사용자 맥락이 필요하면 recall_memory로 "
    "먼저 조회한 뒤 답변하세요. 개인 정보·선호·위치는 추측하지 마세요.\n"
)

# Injected when skill "diagram-style" is selected (see chat.append_tool_guidance_to_prompt).
# Rules and examples live in skills/diagram-style/SKILL.md.
DIAGRAM_STYLE_GUIDANCE = (
    "## Diagram style\n"
    "구조·계층·흐름·파이프라인·시퀀스를 그릴 때는 diagram-style을 사용하세요. "
    'get_skill_instructions(plugin_name="base", skill_name="diagram-style")로 로드하세요. '
    "ASCII 박스 대신 ```mermaid 를 씁니다. "
    "AWS 아이콘 구성도는 architecture-drawer, 발표는 myslide.\n"
)

SKILL_USAGE_GUIDE = (
    "\n## Skill 사용 가이드\n"
    "위의 <available_skills>에 나열된 skill이 사용자의 요청과 관련될 때:\n"
    "1. 먼저 get_skill_instructions 도구로 해당 skill의 상세 지침을 로드하세요.\n"
    "2. 응답의 SKILL_DIR=... 절대경로를 쓰세요. bash에서는 호출마다 "
    "SKILL_DIR=<path> 를 커맨드 앞에 붙이세요(프로세스 전역 export 금지; "
    "skill은 병렬로 돌 수 있음). builtin은 $SKILLS_DIR/<name>, "
    "execute_code는 SKILL_DIRS['name']. USER_SKILLS_DIR만 검색하지 마세요.\n"
    "3. **중요: 지침을 읽기 전에 어떤 작업을 할지 단정짓지 마세요.** "
    "skill의 description에 서브커맨드(query, path, explain 등)가 있다면, "
    "사용자 명령의 서브커맨드를 정확히 파악한 후 그에 맞는 동작을 설명하세요.\n"
    "4. skill에 references/ 라우팅이 있으면 root 지침만 따른 뒤, 필요한 "
    "reference만 read_file로 읽고 엔진을 실행하세요. SKILL.md/가이드를 "
    "사용자에게 요약·분할 출력하지 마세요.\n"
    "5. 지침에 포함된 코드 패턴을 execute_code 또는 bash 도구로 실행하세요.\n"
)

def build_skill_prompt(skill_info: list) -> str:
    """Build skill-related prompt: path info, available skills XML, and usage guide."""
        
    path_info = (
        f"## Paths (use absolute paths for write_file, read_file)\n"
        f"- WORKING_DIR: {WORKING_DIR} (also exported as $WORKING_DIR)\n"
        f"- SKILLS_DIR: {SKILLS_DIR} "
        f"(builtin skills; also exported as $SKILLS_DIR; "
        f"e.g. last30days → {os.path.join(SKILLS_DIR, 'last30days')})\n"
        f"- ARTIFACTS_DIR: {ARTIFACTS_DIR} (also $ARTIFACTS_DIR)\n"
        f"- USER_SKILLS_DIR: {USER_SKILLS_DIR} "
        f"(user-created skills only; also $USER_SKILLS_DIR; "
        f"not where builtin engines live)\n"
        f"- SKILL_DIRS: name→path map in execute_code (parallel-safe; "
        f"no process-global $SKILL_DIR)\n"
        f"- bash skill engines: "
        f"SKILL_DIR=$SKILLS_DIR/<name> \"${{SKILL_DIR}}/scripts/...\" "
        f"per invocation\n"
        f"Example: write_file(filepath='{os.path.join(ARTIFACTS_DIR, 'report.drawio')}', content='...')\n"
        f"New skills: write under USER_SKILLS_DIR/<skill-name>/SKILL.md "
        f"(not under SKILLS_DIR).\n\n"
    )

    skills_xml = get_skills_xml(skill_info)
    if skills_xml:
        return f"{SKILL_SYSTEM_PROMPT}\n{path_info}\n{skills_xml}\n{SKILL_USAGE_GUIDE}"
    return f"{SKILL_SYSTEM_PROMPT}\n{path_info}"

def get_command_instructions(plugin_name: str, command_name: str) -> str:
    """Load the full instructions for a specific command by name.

    Use this when you need detailed instructions for a command.
    """
    logger.info(f"###### get_command_instructions: {command_name} ######")

    commands_dir = os.path.join(WORKING_DIR, "plugins", plugin_name, "commands")
    if not os.path.isdir(commands_dir):
        return f"Plugin '{plugin_name}' has no commands directory."

    command_name_normalized = command_name.lower().strip()
    filepath = os.path.join(commands_dir, f"{command_name_normalized}.md")

    if not os.path.isfile(filepath):
        available = [
            p[:-3] for p in os.listdir(commands_dir)
            if p.endswith(".md")
        ]
        return f"Command '{command_name}' not found. Available commands: {', '.join(available)}"

    frontmatter, body = SkillManager._parse_skill_md(filepath)
    # Return body (instructions); optionally prefix with frontmatter summary
    if frontmatter:
        desc = frontmatter.get("description", "")
        hint = frontmatter.get("argument-hint", "")
        header = f"**{desc}**\n"
        if hint:
            header += f"Argument hint: {hint}\n\n"
        return header + body
    return body

COMMAND_USAGE_GUIDE = (
    "\n## Command 사용 가이드\n"
    "위의 <command_instructions>에 따라 사용자 요청을 처리하세요.\n"
    "필요한 경우 get_skill_instructions로 skill 지침을 추가 로드하거나, execute_code, write_file 등 도구를 사용하세요.\n"
)


def build_command_prompt(plugin_name: str, command: str) -> str:
    """Build prompt for command mode: path info, command instructions, and available skills."""
    skill_info = selected_skill_info(plugin_name)
    logger.info(f"plugin_name: {plugin_name}, command: {command}, skill_info: {skill_info}")

    if plugin_name != "base":
        default_skill_info = selected_skill_info("base")
        if default_skill_info:
            skill_info.extend(default_skill_info)
            logger.info(f"default_skill_info: {default_skill_info}")

    path_info = (
        f"## Paths (use absolute paths for write_file, read_file)\n"
        f"- WORKING_DIR: {WORKING_DIR} (also exported as $WORKING_DIR)\n"
        f"- SKILLS_DIR: {SKILLS_DIR} "
        f"(builtin skills; also exported as $SKILLS_DIR; "
        f"e.g. last30days → {os.path.join(SKILLS_DIR, 'last30days')})\n"
        f"- ARTIFACTS_DIR: {ARTIFACTS_DIR} (also $ARTIFACTS_DIR)\n"
        f"- USER_SKILLS_DIR: {USER_SKILLS_DIR} "
        f"(user-created skills only; also $USER_SKILLS_DIR; "
        f"not where builtin engines live)\n"
        f"- SKILL_DIRS: name→path map in execute_code (parallel-safe; "
        f"no process-global $SKILL_DIR)\n"
        f"- bash skill engines: "
        f"SKILL_DIR=$SKILLS_DIR/<name> \"${{SKILL_DIR}}/scripts/...\" "
        f"per invocation\n"
        f"Example: write_file(filepath='{os.path.join(ARTIFACTS_DIR, 'report.drawio')}', content='...')\n"
        f"New skills: write under USER_SKILLS_DIR/<skill-name>/SKILL.md "
        f"(not under SKILLS_DIR).\n\n"
    )

    command_instructions = get_command_instructions(plugin_name, command)
    command_section = f"## Command Instructions\n<command_instructions>\n{command_instructions}\n</command_instructions>\n\n"

    skills_xml = get_skills_xml(skill_info)
    skills_section = f"{skills_xml}\n" if skills_xml else ""

    return f"{SKILL_SYSTEM_PROMPT}\n{path_info}\n{command_section}\n{skills_section}\n{COMMAND_USAGE_GUIDE}"


# ═══════════════════════════════════════════════════════════════════
#  2. Skill Tools – get_skill_instructions
# ═══════════════════════════════════════════════════════════════════

@tool
def get_skill_instructions(plugin_name: str, skill_name: str) -> str:
    """Load the full instructions for a specific skill by name.

    Use this when you need detailed instructions for a task that matches
    one of the available skills listed in the system prompt.

    The response starts with SKILL_DIR=<absolute path>. For bash, prefix each
    engine call with that assignment (command-local). Do not rely on a
    process-global $SKILL_DIR — skills may run in parallel. Builtin skills
    live under $SKILLS_DIR; execute_code can use SKILL_DIRS[name].
    Skills-over-MCP skills (e.g. my-vaults from use-vault MCP) live under
    plugin_name='base'.

    Args:
        plugin_name: Skill bundle namespace. Use 'base' for builtin skills and
            for MCP-served skills listed in <available_skills>
            (e.g. plugin_name='base', skill_name='my-vaults').
        skill_name: The name of the skill to load (e.g. 'pdf', 'my-vaults').

    Returns:
        SKILL_DIR header plus full skill instructions, or an error message.
    """
    logger.info(
        "###### get_skill_instructions: plugin=%s skill=%s ######",
        plugin_name,
        skill_name,
    )

    # Builtin + Skills-over-MCP entries are registered on the "base" manager.
    # Models sometimes pass an MCP server/skill name as plugin_name; resolve
    # against base before creating an empty plugins/<name> manager.
    base_mgr = skill_managers.get("base")
    if plugin_name != "base" and base_mgr is not None:
        if base_mgr.get_skill(skill_name) is not None or base_mgr.get_skill(plugin_name) is not None:
            if base_mgr.get_skill(skill_name) is None and base_mgr.get_skill(plugin_name) is not None:
                skill_name = plugin_name
            plugin_name = "base"

    skill_manager = skill_managers.get(plugin_name)
    if skill_manager is None:
        if plugin_name == "base":  # base skills
            skills_dir = SKILLS_DIR
        else:  # plugin skills
            skills_dir = os.path.join(WORKING_DIR, "plugins", plugin_name, "skills")
        skill_manager = SkillManager(skills_dir)
        skill_managers[plugin_name] = skill_manager

    try:
        instructions = skill_manager.get_skill_instructions(skill_name)
        if instructions:
            return instructions

        # Also search per-user skills when base manager misses the name.
        if plugin_name == "base" and USER_SKILLS_DIR and os.path.isdir(USER_SKILLS_DIR):
            skill_manager.discover_plugin_skills(USER_SKILLS_DIR)
            instructions = skill_manager.get_skill_instructions(skill_name)
            if instructions:
                return instructions

        # fallback to base skills
        skill_manager = skill_managers.get("base")
        if skill_manager is None:
            skills_dir = SKILLS_DIR
            skill_manager = SkillManager(skills_dir)
            skill_managers["base"] = skill_manager
        if USER_SKILLS_DIR and os.path.isdir(USER_SKILLS_DIR):
            skill_manager.discover_plugin_skills(USER_SKILLS_DIR)
        instructions = skill_manager.get_skill_instructions(skill_name)
        if instructions:
            return instructions
    except ValueError as exc:
        logger.warning("Skill load/verify failed for %s: %s", skill_name, exc)
        return (
            f"Skill '{skill_name}' failed integrity verification or lazy load: {exc}. "
            "Refresh skills/list (reconnect MCP) and retry."
        )

    available = ", ".join(skill_manager.registry.keys())
    return f"Skill '{skill_name}' not found. Available skills: {available}"


def get_skill_tools():
    """Return the list of skill tools for the skill-aware agent."""
    return [get_skill_instructions]


def _seed_builtin_skill_dirs() -> None:
    """Preload SKILL_DIRS from builtin SKILLS_DIR so execute_code works before first load."""
    if not os.path.isdir(SKILLS_DIR):
        return
    try:
        entries = os.listdir(SKILLS_DIR)
    except OSError as e:
        logger.warning("Failed to seed SKILL_DIRS from %s: %s", SKILLS_DIR, e)
        return
    for entry in entries:
        skill_md = os.path.join(SKILLS_DIR, entry, "SKILL.md")
        if not os.path.isfile(skill_md):
            continue
        # Prefer frontmatter name when present; fall back to folder name.
        name = entry
        try:
            meta, _ = SkillManager._parse_skill_md(skill_md)
            name = meta.get("name", entry) or entry
        except Exception:
            pass
        register_skill_path(name, os.path.join(SKILLS_DIR, entry))


_seed_builtin_skill_dirs()

