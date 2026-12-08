---
name: aws-context
description: AWS Context Agent Context를 조회합니다. Managed Knowledge Base 문서와 Glue businfo 버스 도착 데이터를 Search·Traverse·ExecuteSql·AgenticRetrieve로 검색할 때 사용합니다. "버스 데이터", "businfo", "지식그래프", "Agent Context", "문서에서 찾아줘", "SQL로 조회" 요청에 사용합니다.
---

# aws-context (use-context MCP skill)

AWS Context **Agent Context**에 연결된 두 소스를 조회합니다.

| 소스 | 내용 |
|------|------|
| Bedrock Managed KB (`agentic-work-kb`, S3 ACL) | Documents project markdown (비정형) |
| Glue `businfo` / `businfo_parquet` | 버스 도착 수집 데이터(정형) |

도구 JSON만 근거로 답하세요. 추측으로 행·인용을 만들지 마세요.

## When to Use

- Agent Context / 지식 그래프에서 테이블·컬럼·엔티티 찾기
- 버스 도착(`businfo`) 건수·노선·차량 번호 SQL 조회
- Managed KB 문서 내용에 대한 자연어 질의
- Search 후 관련 노드 탐색(Traverse)

## MCP Tools

| 도구 | 용도 |
|------|------|
| `context_status` | Agent Context / Connection / 테이블 ARN 확인 |
| `context_search` | 그래프 검색 (`SearchAgentContext`) + ACL KB 보강 |
| `context_kb_retrieve` | Managed KB `Retrieve` + **ACL `userContext.userId`** |
| `context_traverse` | 노드 이웃 탐색 (`TraverseAgentContext`) |
| `context_execute_sql` | Glue SQL (`ExecuteSql`) — **businfo_parquet 권장** |
| `context_agentic_retrieve` | 자연어 통합 질의 (`AgenticRetrieve`, ACL user로 KB 보강) |

## Workflow

1. **상태 확인** — 처음이거나 ARN이 불명확하면 `context_status`.
2. **스키마/엔티티** — `context_search`. 필요 시 `nodeId`로 `context_traverse`.
3. **숫자·집계** — `context_execute_sql` (아래 SQL 규칙).
4. **ACL 문서 검색** — `context_kb_retrieve`에 로그인 이메일(`user_id`) 전달.  
   Managed KB는 `aclEnabled`라서 이메일이 없으면 문서가 0건입니다.
5. **문서+데이터 혼합 질문** — `context_agentic_retrieve` (가능하면 `user_id` 함께).
6. 사용자에게는 한국어로 요약하고, 근거(테이블/문서)를 짧게 밝히세요.

## SQL 규칙 (ExecuteSql)

1. **쿼리 테이블은 `businfo_parquet`** 를 쓰세요.  
   원본 `businfo`(JSON + `YYYY/MM/DD/HH` 파티션)는 Context가 거절할 수 있습니다.
2. 식별자는 **큰따옴표**, 테이블은 **전체 Glue table ARN**.
3. `table_arn`을 생략하면 서버가 config의 `glue_query_table_arn`을 사용합니다.
4. `context_status`의 `glue_query_table_arn`을 확인한 뒤 SQL을 작성하세요.

예시:

```sql
SELECT COUNT(*) AS "cnt"
FROM "arn:aws:glue:us-west-2:ACCOUNT:table/businfo/businfo_parquet"
```

```sql
SELECT "routeid", "plateno", "predicttime"
FROM "arn:aws:glue:us-west-2:ACCOUNT:table/businfo/businfo_parquet"
LIMIT 10
```

## Critical Rules

1. ad-hoc `boto3`/`aws` CLI를 새로 짜지 마세요. 위 MCP 도구만 사용합니다.
2. `context_search` 결과의 `nodeId` 없이 Traverse 하지 마세요.
3. KB 문서 내용은 `context_kb_retrieve` / `context_agentic_retrieve` 결과만 인용하세요. ACL 문서면 `user_id` 이메일을 반드시 넣으세요.
4. SQL 실패 시 원본 `businfo`로 재시도하지 말고 `businfo_parquet` ARN을 확인하세요.
5. 도구 오류 JSON(`ok: false`)을 사용자에게 숨기지 말고 원인을 짧게 설명하세요.

## Response Style

- 한국어 **합니다체**
- 표·목록으로 결과를 정리
- 긴 retrievedContext는 핵심만 요약
