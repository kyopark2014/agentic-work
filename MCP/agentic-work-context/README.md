# agentic-work-context MCP (Skills over MCP)

agentic-work 전용 AWS Context MCP입니다.  
Managed KB(`agentic-work-managed-kb`, S3 ACL) + Glue `businfo`/`businfo_parquet`를 도구로 노출합니다.

형제 프로젝트 `aws-context/MCP/aws-context`와 **이름·Runtime·ECR을 분리**해 충돌을 피합니다.

| 항목 | 값 |
|------|-----|
| MCP name | `agentic-work-context` |
| Runtime / ECR | `agentic_work_context` |
| Config keys | `agentic_work_context_mcp_*` |
| Skill | `skills/my-agentic-work-context/SKILL.md` (`name: my-agentic-work-context`) |

상세: [`../../aws-context.md`](../../aws-context.md)

## Tools ↔ AWS Context / Bedrock API

`agentic-work-context`는 AWS가 호스팅하는 공식 Context MCP(`context___*`)를 그대로 프록시하지 않고,  
**agentic-work-context**에 고정된 조회용 래퍼를 제공합니다. ACL Managed KB는 Context API에 TIP가 없을 때 비므로, 필요 시 Bedrock `Retrieve` + `userContext`로 보강합니다.

| agentic-work-context tool | 호출 API | 의미 |
|------------------|----------|------|
| `context_status` | `GetAgentContext` (+ config ARN) | Agent Context·Connection 상태와 Glue/KB ARN을 한눈에 확인. 어떤 컨텍스트·테이블이 연결됐는지 모를 때 먼저 호출. |
| `context_search` | `SearchAgentContext` (+ 선택적 Bedrock `Retrieve`) | 지식 그래프에서 자연어/키워드로 엔티티를 검색해 관련도 순으로 반환. 테이블·컬럼·문서 엔티티의 **출발점(`nodeId`)** 을 찾을 때 사용. `user_id`(ACL 이메일)가 있으면 Managed KB 히트를 `kbItems`로 보강. |
| `context_traverse` | `TraverseAgentContext` | 알려진 `nodeId`에서 관계(엣지)를 따라 이웃 엔티티를 탐색. Search 이후 “이 테이블과 연결된 컬럼/엔티티”를 넓힐 때 사용. |
| `context_execute_sql` | `ExecuteSql` | Agent Context에 연결된 Glue Data Catalog 테이블에 **읽기 전용 SQL** 1건 실행. 숫자·집계·샘플 행 조회용. agentic-work에서는 `businfo_parquet` ARN 권장. |
| `context_kb_retrieve` | Bedrock `Retrieve` (`userContext.userId`) | Managed KB 구절을 ACL 사용자 권한으로 직접 검색. `aclEnabled` KB는 이메일 `user_id`(또는 `context_acl_user`) 없이 호출하면 0건. |
| `context_agentic_retrieve` | `AgenticRetrieve` (+ 선택적 Bedrock `Retrieve`) | 자연어 질문에 대해 Context가 Search/Traverse/소스 조회를 계획·실행한 뒤 **답변 + citation + retrievedContext** 를 한 번에 반환. TIP 없으면 Context 쪽 ACL 문서는 비고, `user_id`로 KB를 보강. |

### 검색 방식 (`context_search`의 `search_type`)

| 값 | 의미 |
|----|------|
| `KEYWORD` | 키워드(BM25) 매칭 |
| `SEMANTIC` | 임베딩 유사도 |
| `AUTO` (기본) | 키워드 우선 후 나머지를 시맨틱으로 채움 |

### 공식 AWS Context MCP와의 차이

공식 MCP(`https://context-mcp.<region>.api.aws/mcp`)는 `context___SearchAgentContext` 등 전체 API를 노출하며, 매 호출에 `agentContextId`가 필요합니다.  
`agentic-work-context`는 그 중 **조회에 쓰는 핵심만** 감싸고 Agent Context를 config에 고정합니다.

공식에만 있고 여기 없는 예: `AgenticRetrieveStream`, `PutTrace`, ChangeSet/Curation(`CreateChangeSet`, `AcceptCurationProposal` 등), `ListAgentContexts`.

## Install / Uninstall

사전 조건: Agent Context 스택이 이미 있어야 합니다.

```bash
# 권장: 루트에서 Context + MCP
cd ../..   # agentic-work root
python3 installer.py --aws-context-only

# MCP만
cd MCP/agentic-work-context
python3 installer.py
# python3 uninstaller.py --yes
```

설치 후 `aws_context_config.json` · `application/config.json` · `runtime_agent/langgraph/config.json`에 `agentic_work_context_mcp_*` 키가 동기화됩니다.

## Local stdio

```bash
cd MCP/agentic-work-context
pip install -r requirements.txt
MCP_TRANSPORT=stdio python mcp_server_agentic_work_context.py
```

## Test

`test_agentic_work_context.py`로 MCP 도구를 스모크 테스트합니다. AWS 자격증명(`us-west-2`)이 필요합니다.

```bash
cd MCP/agentic-work-context
pip install -r requirements.txt

# 기본: AgentCore Runtime (streamable-http + SigV4)
python test_agentic_work_context.py

# 로컬 in-process (MCP 없이 context_client / 도구 함수 직접 호출)
python test_agentic_work_context.py --local

# 로컬 HTTP MCP (별도 터미널에서 서버 기동 후)
#   python mcp_server_agentic_work_context.py
python test_agentic_work_context.py --http

# 검색어 / AgenticRetrieve / ACL user 지정
python test_agentic_work_context.py --query "Entra ID" --message "Entra ID?" \
  --user-id kyopark2014@gmail.com

# 로컬 ACL 문서 검증
python test_agentic_work_context.py --local --query "Entra ID" --message "Entra ID?"
```

Managed KB는 `aclEnabled`입니다. `user_id`(로그인 이메일) 또는 config `context_acl_user`가 없으면 KB 문서가 0건입니다.

검증 도구는 위 **Tools ↔ API** 표와 동일합니다 (+ skill 카탈로그 `my-agentic-work-context`).
