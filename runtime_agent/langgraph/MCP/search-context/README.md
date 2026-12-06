# search-context MCP (Skills over MCP)

agentic-work의 AWS Context Agent Context를 조회하는 MCP 서버입니다.  
Managed KB(`agentic-work-context`, S3 ACL) + Glue `businfo`/`businfo_parquet`를 도구로 노출합니다.

상세: [`../../../aws-context.md`](../../../aws-context.md)

배포·삭제는 AgentCore Runtime(IAM) installer/uninstaller를 사용합니다.  
Runtime/ECR 이름: **`search_context_aw`** (형제 `aws-context`의 `search_context`와 분리).

## Install / Uninstall (AgentCore Runtime)

사전 조건: agentic-work 루트에서 Context 스택이 이미 생성되어 있어야 합니다.

```bash
# 권장: 루트에서 Context + MCP 함께
cd ../../../../   # agentic-work root
python3 installer.py --aws-context-only

# MCP만 재배포
cd runtime_agent/langgraph/MCP/search-context
python3 installer.py
# python3 uninstaller.py --yes  # Runtime / ECR / IAM만 삭제
```

설치 후 `aws_context_config.json` · `application/config.json` · `langgraph/config.json`에 다음 키가 동기화됩니다.

- `search_context_mcp_url`
- `search_context_mcp_runtime_arn`
- `search_context_mcp_role`
- `search_context_mcp_ecr_repository`
- `search_context_mcp_image_tag`
- `search_context_mcp_region`

`application/mcp_config.py`는 Runtime URL이 있으면 streamable HTTP(SigV4)를 쓰고, 없으면 로컬 stdio로 폴백합니다.

## Skills over MCP

SEP-2640 `io.modelcontextprotocol/skills` 확장을 선언합니다.  
패턴은 [`ob-note/MCP/use-vault`](../../../ob-note/MCP/use-vault/README.md)와 동일합니다.

| 항목 | 값 |
|------|-----|
| Skill 본문 | [`skills/search-context/SKILL.md`](skills/search-context/SKILL.md) |
| Extension | [`context_skills.py`](context_skills.py) |
| 등록 | `MCPServer(..., extensions=[skills])` |
| `directoryRead` | `false` (정적 번들) |

```text
Host                          search-context MCP
  │  server/discover
  │◄──────────────────────────┤  extensions[skills]
  │  skills/list              │
  │──────────────────────────►│  메타만
  │  resources/read(skill://) │  (필요 시)
  │──────────────────────────►│  SKILL.md
  │  tools/call context_*     │
  │──────────────────────────►│  AWS Context API
```

## Tools

| Tool | AWS API | 설명 |
|------|---------|------|
| `context_status` | GetAgentContext / GetConnection | 상태·ARN |
| `context_search` | SearchAgentContext | 그래프 검색 |
| `context_traverse` | TraverseAgentContext | 이웃 탐색 |
| `context_execute_sql` | ExecuteSql | Glue SQL (`businfo_parquet`) |
| `context_agentic_retrieve` | AgenticRetrieve | 자연어 통합 질의 |

## Config

`AWS_CONTEXT_CONFIG`가 있으면 그 경로를 쓰고, 없으면 아래를 순서대로 찾습니다.

1. `MCP/search-context/config.json` (installer가 Agent Context 키를 복사)
2. 프로젝트 루트 `aws-context/config.json`

```bash
export AWS_CONTEXT_CONFIG=/path/to/aws-context/config.json  # optional override
```

## Local stdio (dev)

```bash
cd aws-context/MCP/search-context
pip install -r requirements.txt
MCP_TRANSPORT=stdio python mcp_server_search_context.py
```

기본 `__main__`은 AgentCore용 **streamable-http** (`0.0.0.0:8000`)입니다.
