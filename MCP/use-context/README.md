# use-context MCP (Skills over MCP)

agentic-work 전용 AWS Context MCP입니다.  
Managed KB(`agentic-work-context`, S3 ACL) + Glue `businfo`/`businfo_parquet`를 도구로 노출합니다.

형제 프로젝트 `aws-context/MCP/search-context`와 **이름·Runtime·ECR을 분리**해 충돌을 피합니다.

| 항목 | 값 |
|------|-----|
| MCP name | `use-context` |
| Runtime / ECR | `use_context` |
| Config keys | `use_context_mcp_*` |
| Skill | `skills/aws-context/SKILL.md` (`name: aws-context`) |

상세: [`../../aws-context.md`](../../aws-context.md)

## Install / Uninstall

사전 조건: Agent Context 스택이 이미 있어야 합니다.

```bash
# 권장: 루트에서 Context + MCP
cd ../..   # agentic-work root
python3 installer.py --aws-context-only

# MCP만
cd MCP/use-context
python3 installer.py
# python3 uninstaller.py --yes
```

설치 후 `aws_context_config.json` · `application/config.json` · `runtime_agent/langgraph/config.json`에 `use_context_mcp_*` 키가 동기화됩니다.

## Local stdio

```bash
cd MCP/use-context
pip install -r requirements.txt
MCP_TRANSPORT=stdio python mcp_server_use_context.py
```

## Test

`test_aws_context.py`로 MCP 도구를 스모크 테스트합니다. AWS 자격증명(`us-west-2`)이 필요합니다.

```bash
cd MCP/use-context
pip install -r requirements.txt

# 기본: AgentCore Runtime (streamable-http + SigV4)
python test_aws_context.py

# 로컬 in-process (MCP 없이 context_client / 도구 함수 직접 호출)
python test_aws_context.py --local

# 로컬 HTTP MCP (별도 터미널에서 서버 기동 후)
#   python mcp_server_use_context.py
python test_aws_context.py --http

# 검색어 / AgenticRetrieve 메시지 지정
python test_aws_context.py --query businfo --message "버스 도착 건수는?"
```

검증 도구: `context_status` · `context_search` · `context_traverse` · `context_execute_sql` · `context_agentic_retrieve` (+ skill 카탈로그).
