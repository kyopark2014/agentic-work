# agentic-work — AWS Context

agentic-work에 **AWS Context**를 설치하는 방식, 가져오는 데이터, 활용 경로, 그리고 **실제로 구현된 권한 제어**를 정리합니다. 형제 프로젝트 [`../aws-context`](../aws-context)의 Context 패턴을 이 앱에 맞게 이식했습니다.

---

## 한 줄 요약

설치 시 **Managed Knowledge Base(S3 ACL)** + **Glue `businfo`** 를 하나의 Agent Context에 묶고, Agent UI는 **use-context MCP**로 Search / Traverse / ExecuteSql / AgenticRetrieve / KB Retrieve를 호출합니다.  
문서 ACL은 **`kyopark2014@gmail.com`만 ALLOW** 하도록 데이터 소스에 심어 두었습니다. Context API(`AgenticRetrieve` 등)는 TIP 없이는 사용자 이메일을 실어 보내지 못하므로, use-context는 **Bedrock `Retrieve` + `userContext.userId`** 로 ACL 문서를 보강합니다 (`context_acl_user` / 도구 `user_id`).

---

## 설치 방법

구현 모듈: [`aws_context_stack.py`](aws_context_stack.py)  
진입점: 루트 [`installer.py`](installer.py) / [`uninstaller.py`](uninstaller.py)

```bash
cd agentic-work

# 전체 설치 중 Context 스택 포함 (기본)
python3 installer.py

# Context만 (스토리지 버킷이 이미 있어야 함)
python3 installer.py --aws-context-only

# Context 설치 시 MCP Runtime 생략
python3 installer.py --aws-context-only --skip-aws-context-mcp

# 전체 설치에서 Context 생략
python3 installer.py --skip-aws-context

# Context만 삭제
python3 uninstaller.py --aws-context-only --yes

# 전체 삭제 시 Context 생략
python3 uninstaller.py --skip-aws-context --yes
```

설정·ID는 `aws_context_config.json`에 저장되고, `application/config.json` · `runtime_agent/langgraph/config.json`에도 미러링됩니다.

---

## 설치가 만드는 것

| 구성요소 | 이름 / 위치 | 역할 |
|----------|-------------|------|
| Managed KB | `agentic-work-kb` | Smart Parsing + 서비스 관리형 임베딩 (**유일한** 앱 KB) |
| S3 data source | `agentic-work-kb-s3-acl` | **`aclEnabled=true`** (생성 후 변경 불가) |
| Global ACL | `s3://{bucket}/acl/agentic-work-kb-global-acl.json` | prefix별 ALLOW 이메일 |
| Glue connection | `agentic-work-glue-businfo` | `analytics-for-bus-schedule`의 `businfo` |
| Parquet 스냅샷 | Glue `businfo.businfo_parquet` | Context `ExecuteSql`용 (Hive 파티션 JSON 회피) |
| KB connection | `agentic-work-managed-kb` | Managed KB → Context |
| Agent Context | `agentic-work-context` | Glue + KB 매핑 + ontology |
| Context IAM | `role-context-*-for-agentic-work` | ingestion / data-access (`sts:SetContext` 포함) |
| use-context MCP | Runtime `use_context` | AgentCore Streamable HTTP + SigV4 |

**유지하는 것 (Context uninstaller가 지우지 않음)**

- `analytics-for-bus-schedule` 라이브 `businfo` 파이프라인/S3
- Documents markdown 원본 객체

레거시 Customer-managed KB `agentic-work`(OpenSearch Serverless)는 **사용하지 않으며** 풀 uninstaller / 운영 전환 시 삭제합니다. 앱·Agent Runtime의 `knowledge_base_id` / `data_source_id`는 Managed KB `agentic-work-kb`를 가리킵니다.

형제 [`../aws-context`](../aws-context)는 기존 `rag-managed-kb`를 **연결만** 합니다. agentic-work는 Managed KB를 **직접 생성**하고 ACL을 켭니다.

---

## 어떤 정보를 가져오는가

### 1. 비정형 — Documents project markdown

인덱싱 prefix (설치 시 메인 사용자 고정):

```text
{storage_user}/documents/projects/markdown/
session-uploads/{storage_user}/documents/projects/markdown/
```

로그인 `user_id`는 전체 이메일(`kyopark2014@gmail.com`)을 유지하고, **S3/마운트 경로만 이메일 local-part**(`kyopark2014`)를 씁니다.

예:

```text
s3://storage-for-agentic-work-262976740991-us-west-2/kyopark2014/documents/projects/markdown/
```

- Settings → Documents → Configure → Sync가 PDF 등을 Multimodal OCR로 markdown으로 만들고 위 경로에 publish합니다 (`document-ocr.md`).
- Managed KB 필터는 **`inclusionPrefixes`만** 사용합니다. **`inclusionPatterns`는 설정하지 않습니다** (아래 함정 참고).
- ACL이 없는 문서는 **인제스트되지 않음** (Managed KB S3 ACL 규칙)

#### Managed KB sync 함정: `inclusionPatterns` 금지

ingestion이 **COMPLETE인데 `numberOfDocumentsScanned=0`** 이면, 예전에 `@`가 든 S3 prefix 탓으로 오인하기 쉽습니다. A/B로 확인한 실제 원인은 다릅니다.

| 데이터소스 필터 | 결과 |
|-----------------|------|
| `inclusionPrefixes`만 (예: `docs/…`, `kyopark2014/…`) | scanned ≥ 1, 인덱싱됨 |
| 동일 prefix + `inclusionPatterns: [".*\\.md", ".*\\.MD"]` | COMPLETE + **scanned=0** |
| `inclusionPrefixes`에 `@` 포함 (예: `kyopark2014@gmail.com/…`), 패턴 없음 | scanned ≥ 1 (정상) |

정리:

- **`inclusionPatterns`를 넣지 말 것.** Managed KB S3 connector에서 `.*\.md` 형태 패턴이 객체를 전부 걸러 scanned=0을 만든다.
- 범위는 markdown이 쌓이는 **`inclusionPrefixes`만**으로 제한한다 (`aws_context_stack.py`의 `_managed_ds_config`).
- S3 경로를 email local-part로 쓰는 것은 URL/경로 편의 목적이다. **`@` 문자 자체가 sync 실패 원인은 아니다.**
- 기존 DS에 패턴이 남아 있으면 필터를 바꿀 수 없으므로 DS를 삭제·재생성한 뒤 다시 ingestion한다.

### 2. 정형 — 버스 도착 (`businfo`)

- 원본: Glue DB `businfo` / 테이블 `businfo` (Firehose JSON)
- Context 질의용: Athena CTAS로 만든 `businfo_parquet`
- Agent가 `ExecuteSql`로 COUNT·샘플 행 등을 조회

### 3. 그래프 / 검색 API (활용)

use-context MCP 도구:

| MCP 도구 | 백엔드 | 용도 |
|----------|--------|------|
| `context_search` | `SearchAgentContext` (+ ACL KB 보강) | 엔티티·스키마 검색. `user_id`가 있으면 `kbItems`에 Managed KB 히트 포함 |
| `context_traverse` | `TraverseAgentContext` | 관계 hop 탐색 |
| `context_execute_sql` | `ExecuteSql` | Glue 테이블 SQL |
| `context_agentic_retrieve` | `AgenticRetrieve` (+ ACL KB 보강) | 자연어 + citation. TIP 없으면 Context 쪽 KB는 비고, `user_id`로 Bedrock Retrieve 결과를 `retrievedContext`에 합침 |
| `context_kb_retrieve` | Bedrock `Retrieve` + `userContext` | **ACL 문서 전용**. `user_id`(이메일) 필수에 가깝고, 없으면 config `context_acl_user` 사용 |
| `context_status` | GetAgentContext / GetConnection | Agent Context·KB·`context_acl_user` 확인 |

Agent UI에서 MCP `use-context`를 켠 뒤 채팅으로 “버스 도착 건수”, “Entra ID 문서” 등을 요청하면 위 도구가 호출됩니다.  
ACL markdown(예: `Entra_ID_PDF.md`)은 **`context_kb_retrieve` 또는 `user_id`가 실린 search/agentic** 경로로 가져와야 합니다.

---

## 권한 제어 — 구현된 내용 (정확)

### A. Managed KB S3 ACL (설치됨)

데이터 소스 생성 시:

```text
aclEnabled: true
aclConfiguration.globalAccessControlListS3Uri → acl/agentic-work-kb-global-acl.json
```

Global ACL 요지:

```json
[
  {
    "keyPrefix": "s3://…/kyopark2014/documents/projects/markdown/",
    "aclEntries": [
      { "Name": "kyopark2014@gmail.com", "Type": "USER", "Access": "ALLOW" }
    ]
  },
  {
    "keyPrefix": "s3://…/session-uploads/kyopark2014/documents/projects/markdown/",
    "aclEntries": [
      { "Name": "kyopark2014@gmail.com", "Type": "USER", "Access": "ALLOW" }
    ]
  }
]
```

- **keyPrefix / 저장 경로**: local-part (`kyopark2014`)
- **ACL `Name` / TIP**: 로그인 이메일 (`kyopark2014@gmail.com`)

추가 보강: Documents Sync가 올리는 `{file}.md.metadata.json`에서 `metadataAttributes.owner`는 storage local-part, `accessControlList[].Name`은 이메일을 넣습니다. per-doc ACL이 global보다 우선합니다.

공식 문서: [S3 document-level ACLs](https://docs.aws.amazon.com/bedrock/latest/userguide/kb-managed-ds-s3-acl.html)  
주의: ACL awareness는 **필터링**이지 단독 인가 경계가 아닙니다. 앱이 검증한 신원을 넘겨야 의미가 있습니다.

### B. Context data-access role (TIP 준비)

Glue/KB data access role trust에 `sts:AssumeRole` + **`sts:SetContext`** 를 넣었습니다.  
KB access policy에 `bedrock:Retrieve` · `bedrock:GetDocumentContent` · `bedrock:GetKnowledgeBase` 포함.

이는 AWS 문서의 “사용자 신원을 connection에 붙이기” 전제 조건입니다.  
[User-level access with TIP](https://docs.aws.amazon.com/context/latest/userguide/identity-user-level-access.html)

### C. 현재 호출 경로 (TIP 없음 + ACL Retrieve 보강)

```text
Agent UI (Google 로그인 쿠키)
  → LangGraph + use-context MCP (AgentCore Runtime, SigV4)
    → (A) boto3 context client — Search / Traverse / ExecuteSql / AgenticRetrieve
    → (B) boto3 bedrock-agent-runtime — Retrieve(userContext.userId=ACL 이메일)
```

- **(A) Context API**에는 도구 인자로 “다른 사용자”를 넣을 수 없습니다. 호출은 Runtime **서비스 IAM**으로 서명되며, TIP 세션이 없으면 Managed KB ACL 문서는 AgenticRetrieve/Search에서 **비거나 Glue 노드만** 돌아옵니다.  
  ([Pass user identity](https://docs.aws.amazon.com/context/latest/userguide/pass-user-identity-through-to-context.html) · [Auth for MCP](https://docs.aws.amazon.com/context/latest/userguide/authentication-and-identity-for-mcp.html))
- **(B) ACL 보강 (구현됨)** — use-context가 Managed KB에 대해 Bedrock `Retrieve`를 호출할 때 `userContext.userId`에 이메일을 넣습니다.

이메일 결정 순서 (`MCP/use-context/context_client.resolve_acl_user`):

1. 도구 인자 `user_id`  
2. 환경변수 `CONTEXT_ACL_USER` / `AGENTCORE_USER_ID`  
3. config `context_acl_user` (기본 `kyopark2014@gmail.com`)

`user_id` / `context_acl_user` **없이** ACL KB만 치면 결과는 **0건**(fail-closed)입니다.  
Glue `ExecuteSql`은 여전히 **공유 data access role** 범위입니다.

`aws_context_config.json`의 `access_control`에는 `tip_enabled: false`와 함께 이 상태가 기록됩니다.

### D. MCP로 “사용자만 허용”은 하지 않음

MCP IAM(`context:SearchAgentContext`, `bedrock:Retrieve` 등)은 **Runtime이 API를 호출할 수 있는지**만 제어합니다.  
문서 ACL 필터는 Bedrock이 `userContext.userId`와 ACL `Name`을 맞춰 적용합니다. `userId`는 앱이 신뢰하는 로그인 이메일이어야 하며, 인자만으로 임의 사용자를 사칭하지 않도록 호출 경로를 제한해야 합니다.

### E. use-context ACL 문서 검색 (구현 요약)

| 항목 | 내용 |
|------|------|
| 증상 | `AgenticRetrieve("Entra ID?")`만 호출하면 businfo만 나오고 markdown(`Entra_ID_PDF.md`)이 안 보임 |
| 원인 | Managed KB `aclEnabled=true` + Context 호출에 사용자 이메일(TIP) 없음 → KB fail-closed |
| 조치 | `context_kb_retrieve` 또는 search/agentic에 `user_id=kyopark2014@gmail.com` (또는 config 기본값) |
| 코드 | `MCP/use-context/context_client.py` (`kb_retrieve`, `agentic_retrieve` 보강) |
| 배포 | `cd MCP/use-context && python3 installer.py` (Runtime IAM에 `bedrock:Retrieve` 포함) |
| 검증 (MCP) | `cd MCP/use-context && python test_aws_context.py --local --query "Entra ID" --message "Entra ID?"` |
| 검증 (root) | `python test_aws_context.py` — use-context client + ACL assert |

`AgenticRetrieve`의 **answer 문장**은 여전히 Context(TIP 없음) 기준이라 “문서를 못 찾았다”고 말할 수 있습니다.  
이때도 응답 JSON의 `retrievedContext` / `kbRetrieveCount` · `kbItems`에 ACL Retrieve 본문이 붙습니다. 에이전트는 그 필드를 근거로 답해야 합니다.

---

## 사용자별 제한을 실제로 쓰려면 (가능한 방식)

| 방식 | 설명 | 상태 |
|------|------|------|
| **1. Trusted Identity Propagation** | IdC/federation 세션에 이메일을 실어 Context까지 전파. ACL `Name`과 일치해야 함 | **권장 정석.** data-access role의 `sts:SetContext`는 이미 준비됨. AgentCore/앱 TIP 연동은 **미구현** |
| **2. Bedrock Retrieve + `userContext`** | Managed KB `Retrieve`에 `userId=이메일` 전달. use-context의 `context_kb_retrieve` 및 search/agentic 보강 | **구현됨** (서비스 역할이 이메일을 넣음 — ACL 필터용, TIP 대체는 아님) |
| **3. prefix만 인덱싱** | 지금처럼 메인 유저 prefix만 inclusion | 구현됨. 신원 없이 Context만 치면 ACL KB는 비는 경우가 많음 |
| **4. Lake Formation (Glue)** | TIP 사용자/그룹에 테이블 권한 | Glue 사용자별 제한용. 문서 ACL과 별개 |

정리: **ACL 파일·aclEnabled·Retrieve `userContext` 보강은 동작**합니다. Context 그래프 경로에서 이메일 단위로 완전히 묶으려면 **TIP**가 추가로 필요합니다.

---

## 코드 위치

| 경로 | 내용 |
|------|------|
| `aws_context_stack.py` | Managed KB+ACL, Glue, Agent Context, IAM, MCP 호출 |
| `installer.py` | `--aws-context-only` / `--skip-aws-context` / 풀 설치 연동 |
| `uninstaller.py` | `--aws-context-only` / `--skip-aws-context` |
| `MCP/use-context/` | Context MCP Runtime (`use_context`) |
| `MCP/use-context/context_client.py` | Context API + ACL `kb_retrieve` / `resolve_acl_user` |
| `MCP/use-context/mcp_server_use_context.py` | MCP 도구 (`context_kb_retrieve`, `user_id` 인자) |
| `test_aws_context.py` (repo root) | use-context ACL 스모크 (`Entra ID?`) |
| `MCP/use-context/test_aws_context.py` | Runtime/local 도구 스모크 (`--user-id`) |
| `application/utils.py` | markdown `.metadata.json` + `accessControlList` |
| `document-ocr.md` | Documents Multimodal OCR → markdown 경로 |

---

## 운영 순서 권장

1. `analytics-for-bus-schedule`로 `businfo` Glue가 존재하는지 확인  
2. `python3 installer.py --aws-context-only` (또는 풀 설치)  
3. 메인 사용자로 Documents Configure → Sync → markdown이 S3 prefix에 쌓임  
4. Managed KB **Sync/Ingestion** (콘솔 또는 API)으로 ACL·문서를 인덱싱  
5. use-context MCP 배포: `cd MCP/use-context && python3 installer.py`  
6. ACL 문서 검증:
   - `python test_aws_context.py` (root)
   - 또는 `cd MCP/use-context && python test_aws_context.py --local --query "Entra ID" --message "Entra ID?"`
7. Agent UI에서 use-context로 Glue SQL + 문서 질의 (`user_id` / `context_acl_user` 전제)

TIP 없이도 ACL 문서 본문은 `context_kb_retrieve` / 보강된 search·agentic으로 검증할 수 있습니다.  
Context-native AgenticRetrieve **답변 문장**이 KB를 인용하게 하려면 TIP가 필요합니다. Glue `ExecuteSql`은 data access role 권한으로 검증하는 것이 안전합니다.

---

## 참고 문서

- [Governing access (AWS Context)](https://docs.aws.amazon.com/context/latest/userguide/governing-access.html)
- [User-level access with TIP](https://docs.aws.amazon.com/context/latest/userguide/identity-user-level-access.html)
- [Pass user identity through to Context](https://docs.aws.amazon.com/context/latest/userguide/pass-user-identity-through-to-context.html)
- [Authentication and identity for MCP](https://docs.aws.amazon.com/context/latest/userguide/authentication-and-identity-for-mcp.html)
- [Managed KB ACLs](https://docs.aws.amazon.com/context/latest/userguide/mkb-acls.html)
- [ACL-aware retrieval (`userContext`)](https://docs.aws.amazon.com/bedrock/latest/userguide/kb-test-retrieve-acl.html)
- [S3 document-level ACLs](https://docs.aws.amazon.com/bedrock/latest/userguide/kb-managed-ds-s3-acl.html)
- use-context MCP: [`MCP/use-context/README.md`](MCP/use-context/README.md)
- 형제 프로젝트: [`../aws-context/README.md`](../aws-context/README.md) — 권한 제어 절
