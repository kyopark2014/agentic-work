# agentic-work — AWS Context

agentic-work에 **AWS Context**를 설치하는 방식, 가져오는 데이터, MCP 활용, 권한 제어, **출처(groundness)** 를 현재 구현 기준으로 정리합니다.  
형제 프로젝트 [`../aws-context`](../aws-context)의 Context 패턴을 이 앱에 맞게 이식했습니다(형제 쪽 KB는 `aws-context-managed-kb`).

---

## 한 줄 요약

설치 시 **Managed Knowledge Base(S3 ACL)** + **Glue `businfo`** 를 하나의 Agent Context에 묶고, Agent UI는 **use-context MCP**로 Search / Traverse / ExecuteSql / AgenticRetrieve / KB Retrieve를 호출합니다.  
문서 ACL은 **`kyopark2014@gmail.com`만 ALLOW** 합니다. Context API에는 TIP가 없어 이메일을 실어 보내지 못하므로, use-context는 **Bedrock `Retrieve` + `userContext.userId`** 로 ACL 문서를 보강합니다.  
문서 질의 응답에는 **`sources[]`(documentId / title / uri / url / content)** 가 포함되며, Agent UI는 이를 `### Reference`로 붙입니다.

---

## 설치

구현: [`aws_context_stack.py`](aws_context_stack.py) · 진입점: [`installer.py`](installer.py) / [`uninstaller.py`](uninstaller.py)

```bash
cd agentic-work

python3 installer.py                              # 전체 (Context 포함)
python3 installer.py --aws-context-only           # Context만 (스토리지 버킷 필요)
python3 installer.py --aws-context-only --skip-aws-context-mcp
python3 installer.py --skip-aws-context

python3 uninstaller.py --aws-context-only --yes
python3 uninstaller.py --skip-aws-context --yes
```

설정·ID는 `aws_context_config.json`에 저장되고, `application/config.json` · `runtime_agent/langgraph/config.json`에도 미러링됩니다.  
use-context MCP 설정은 `MCP/use-context/config.json`이며, parent에서 `sharing_url` 등도 동기화합니다.

---

## 구성 요소 (현재)

| 구성요소 | 이름 / 위치 | 역할 |
|----------|-------------|------|
| Managed KB | `agentic-work-managed-kb` | Smart Parsing + 서비스 관리형 임베딩 (**앱의 유일한 KB**) |
| S3 data source | `agentic-work-managed-kb-s3-acl` | **`aclEnabled=true`** (생성 후 변경 불가) |
| Global ACL | `s3://{bucket}/acl/agentic-work-managed-kb-global-acl.json` | prefix별 ALLOW 이메일 |
| Glue connection | `agentic-work-glue-businfo` | `analytics-for-bus-schedule`의 `businfo` |
| Parquet 스냅샷 | Glue `businfo.businfo_parquet` | Context `ExecuteSql`용 |
| KB connection | `agentic-work-managed-kb` | Managed KB → Context |
| Agent Context | `agentic-work-context` | Glue + KB 매핑 + ontology |
| Context IAM | `role-context-*-for-agentic-work` | ingestion / data-access (`sts:SetContext` 포함) |
| use-context MCP | Runtime `use_context` | AgentCore Streamable HTTP + SigV4 |
| 공유 URL | `application/config.json` → `sharing_url` | S3 문서 → HTTPS Reference 링크 |

**uninstaller가 지우지 않는 것:** `analytics-for-bus-schedule` 라이브 `businfo` 파이프라인, Documents markdown 원본.

---

## 어떤 정보를 가져오는가

### 1. 비정형 — Documents markdown (aws-context 스타일)

인덱싱 prefix (메인 사용자 local-part):

```text
{storage_user}/documents/markdown/
{storage_user}/documents/projects/markdown/                 # legacy
session-uploads/{storage_user}/documents/projects/markdown/ # legacy
```

- 로그인 `user_id`는 전체 이메일, **S3/마운트 경로만 local-part** (`kyopark2014`).
- Settings → Documents 업로드·Sync가 `{user}/documents/markdown/`에 publish합니다.
- DS 필터는 **`inclusionPrefixes`만** 사용합니다. **`inclusionPatterns`는 사용하지 않습니다** (넣으면 scanned=0).
- ACL이 없는 문서는 인제스트되지 않습니다.

### 2. 정형 — 버스 도착 (`businfo`)

- 원본: Glue `businfo.businfo` (Firehose JSON)
- 질의: Athena CTAS `businfo_parquet` → `ExecuteSql`

### 3. use-context MCP 도구

| MCP 도구 | 백엔드 | 용도 |
|----------|--------|------|
| `context_status` | GetAgentContext / GetConnection | 상태·ARN·`context_acl_user` |
| `context_search` | `SearchAgentContext` (+ ACL KB 보강) | 엔티티·스키마. `user_id` 있으면 `kbItems` 포함 |
| `context_traverse` | `TraverseAgentContext` | 관계 hop |
| `context_execute_sql` | `ExecuteSql` | Glue SQL (`businfo_parquet` 권장) |
| `context_kb_retrieve` | Bedrock `Retrieve` + `userContext` | ACL 문서 전용. `user_id` 또는 config `context_acl_user` |
| `context_agentic_retrieve` | `AgenticRetrieve` (+ ACL KB 보강) | 자연어 + **sources / citations** |

Agent UI에서 MCP `use-context`를 켠 뒤 채팅으로 호출합니다.  
ACL markdown은 **`context_kb_retrieve`** 또는 **`user_id`가 실린 search/agentic** 경로로 가져옵니다.

---

## Groundness (출처)

문서 기반 답변의 근거는 MCP JSON의 **`sources`** 를 기준으로 합니다.

### MCP 응답 필드

| 필드 | 설명 |
|------|------|
| `sources[]` | UI Reference용 요약. `documentId`, `title`, `uri`(`s3://…` 또는 HTTPS), `url`(공유 URL), `content` |
| `sourceCount` | `sources` 개수 |
| `citations[]` | AgenticRetrieve 답변 구간별 참조 (`documentId` / `nodeId`) |
| `retrievedContext[]` / `items[]` | 문서 스니펫 (본문) |

`context_agentic_retrieve` · `context_kb_retrieve` 모두 `sources`를 채웁니다.  
`sharing_url`(예: `https://cowork.my-agentic-ai.click`)이 config에 있으면 `s3://bucket/key` → `https://…/key` 로 `url`을 만듭니다.

### Agent UI

| 위치 | 동작 |
|------|------|
| `runtime_agent/langgraph/chat.py` → `get_tool_info` | `context_agentic_retrieve` / `context_kb_retrieve` / `context_search` 결과에서 `sources`·`citations`·`retrievedContext`/`items`를 파싱 |
| 최종 답변 | `### Reference`에 title + url + 스니펫 추가 |

스킬 지침(`MCP/use-context/skills/aws-context/SKILL.md`)도 모델이 `sources`의 title/url만 인용하도록 강제합니다.

### 코드

| 경로 | 내용 |
|------|------|
| `MCP/use-context/context_client.py` | `_sources_for_groundness`, `_s3_uri_to_http`, agentic/kb retrieve 응답 |
| `MCP/use-context/mcp_server_use_context.py` | 도구 docstring (return `sources`) |
| `MCP/use-context/skills/aws-context/SKILL.md` | Groundness 규칙 |
| `runtime_agent/langgraph/chat.py` | Reference 섹션 생성 |

배포 후 Runtime 이미지에 반영하려면:

```bash
cd MCP/use-context && python3 installer.py
```

---

## 권한 제어 (현재)

### Managed KB S3 ACL

- DS: `aclEnabled=true` + global ACL JSON
- **경로(keyPrefix)**: local-part (`kyopark2014/…`)
- **ACL Name / Retrieve userId**: 로그인 이메일 (`kyopark2014@gmail.com`)
- Documents Sync의 `{file}.md.metadata.json`에도 per-doc `accessControlList`를 넣습니다 (global보다 우선).

### Context data-access role

Glue/KB access role trust에 `sts:AssumeRole` + **`sts:SetContext`** (TIP 준비).  
KB policy에 `bedrock:Retrieve` · `GetDocumentContent` · `GetKnowledgeBase` 포함.

### 호출 경로

```text
Agent UI (Google 로그인)
  → LangGraph + use-context MCP (AgentCore, SigV4)
    → (A) context API — Search / Traverse / ExecuteSql / AgenticRetrieve
    → (B) bedrock-agent-runtime Retrieve(userContext.userId=이메일)
```

- **(A)** TIP 없음 → AgenticRetrieve/Search의 Managed KB ACL 문서는 비거나 Glue 위주.
- **(B)** ACL 보강 → `user_id` / `CONTEXT_ACL_USER` / config `context_acl_user` 순으로 이메일 결정. 없으면 ACL KB는 **0건**.

MCP IAM은 Runtime의 API 호출 권한만 제어합니다. 문서 필터는 Bedrock이 `userContext.userId` ↔ ACL `Name`으로 적용합니다.

### TIP

사용자 신원을 Context 그래프 경로까지 완전히 전파하려면 Trusted Identity Propagation이 필요합니다.  
`sts:SetContext`는 준비되어 있고, AgentCore/앱 TIP 연동은 **미구현**입니다.  
지금은 **Retrieve + `userContext`** 로 ACL 문서 본문을 확보합니다.

---

## 코드 위치

| 경로 | 내용 |
|------|------|
| `aws_context_stack.py` | Managed KB+ACL, Glue, Agent Context, IAM, MCP 호출 |
| `installer.py` / `uninstaller.py` | `--aws-context-only` / `--skip-aws-context` |
| `MCP/use-context/` | Context MCP Runtime |
| `MCP/use-context/context_client.py` | Context API + ACL retrieve + **sources** |
| `MCP/use-context/mcp_server_use_context.py` | MCP 도구 |
| `test_aws_context.py` | root ACL 스모크 |
| `MCP/use-context/test_aws_context.py` | Runtime/local 도구 스모크 |
| `application/utils.py` | markdown metadata + ACL |
| `document-ocr.md` | Documents OCR → markdown |

---

## 운영 순서

1. `analytics-for-bus-schedule`로 Glue `businfo` 존재 확인  
2. `python3 installer.py --aws-context-only` (또는 풀 설치)  
3. Documents Configure → Sync → S3 markdown prefix 확인  
4. Managed KB ingestion (콘솔/API)  
5. `cd MCP/use-context && python3 installer.py`  
6. 검증: `python test_aws_context.py` 또는  
   `cd MCP/use-context && python test_aws_context.py --local --query "Entra ID" --message "Entra ID?"`  
7. Agent UI에서 use-context로 SQL + 문서 질의 → 답변 아래 **Reference** 확인  

---

## 참고

- [Governing access (AWS Context)](https://docs.aws.amazon.com/context/latest/userguide/governing-access.html)
- [User-level access with TIP](https://docs.aws.amazon.com/context/latest/userguide/identity-user-level-access.html)
- [ACL-aware retrieval (`userContext`)](https://docs.aws.amazon.com/bedrock/latest/userguide/kb-test-retrieve-acl.html)
- [S3 document-level ACLs](https://docs.aws.amazon.com/bedrock/latest/userguide/kb-managed-ds-s3-acl.html)
- use-context: [`MCP/use-context/README.md`](MCP/use-context/README.md)
- 형제: [`../aws-context/README.md`](../aws-context/README.md)
