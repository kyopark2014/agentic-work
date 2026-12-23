# agentic-work — AWS Context

agentic-work에 **AWS Context**를 설치하는 방식, 가져오는 데이터, MCP 활용, 권한 제어, **출처(groundness)** 를 현재 구현 기준으로 정리합니다.  
형제 프로젝트 [`../aws-context`](../aws-context)의 Context 패턴을 이 앱에 맞게 이식했습니다(형제 쪽 KB는 `aws-context-managed-kb`).  
Documents multimodal OCR · `original_url` · Reference **원본 문서** 표시는 형제와 동일한 UX이며, 상세 OCR 운영은 [`document-ocr.md`](document-ocr.md)를 참고하세요.

---

## 한 줄 요약

설치 시 **Managed Knowledge Base(S3 ACL)** + **Glue `businfo`** 를 하나의 Agent Context에 묶고, Agent UI는 **agentic-work-context MCP**로 Search / Traverse / ExecuteSql / AgenticRetrieve / KB Retrieve를 호출합니다.  
문서 ACL은 **`kyopark2014@gmail.com`만 ALLOW** 합니다. Context API에는 TIP가 없어 이메일을 실어 보내지 못하므로, aws-context는 **Bedrock `Retrieve` + `userContext.userId`** 로 ACL 문서를 보강합니다.  
Documents는 업로드 시 **멀티모달 OCR → markdown**을 KB에 넣고, sidecar metadata의 **`original_url`**로 원본(`docs/`)을 연결합니다.  
문서 질의 응답의 **`sources[]`**에는 `url`(markdown)과 `original_url`(원본)이 함께 실리며, Agent UI는 `### Reference`에 markdown 링크 + **`[원본 문서]`** 를 붙입니다.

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
agentic-work-context MCP 설정은 `MCP/agentic-work-context/config.json`이며, parent에서 `sharing_url` 등도 동기화합니다.

---

## 구성 요소 (현재)

| 구성요소 | 이름 / 위치 | 역할 |
|----------|-------------|------|
| Managed KB | `agentic-work-managed-kb` | 서비스 관리형 임베딩 (**앱의 유일한 KB**). 문서 본문은 Documents가 **미리 markdown화** |
| S3 data source | `agentic-work-{user}-s3` | 사용자별 DS (예: `agentic-work-kyopark2014-s3`). **`aclEnabled`는 설치 플래그** (기본 OFF / 데모). prefix=`{user}/documents/markdown/` (+ legacy). Documents Sync 시 자동 생성 |
| Global ACL | `s3://{bucket}/acl/agentic-work-managed-kb-global-acl.json` | prefix별 ALLOW 이메일 (사용자 추가 시 merge) |
| Documents 원본 | `{user}/documents/docs/` | OCR 전 원본 PDF 등 (`original_url` 대상) |
| Documents markdown | `{user}/documents/markdown/` | KB 인제스트 대상 + `{stem}.md.metadata.json` |
| Glue connection | `agentic-work-glue-businfo` | `analytics-for-bus-schedule`의 `businfo` |
| Parquet 스냅샷 | Glue `businfo.businfo_parquet` | Context `ExecuteSql`용 |
| KB connection | `agentic-work-managed-kb` | Managed KB → Context |
| Agent Context | `agentic-work-context` | Glue + KB 매핑 + ontology |
| Context IAM | `role-context-*-for-agentic-work` | ingestion / data-access (`sts:SetContext` 포함) |
| agentic-work-context MCP | Runtime `aws_context` | AgentCore Streamable HTTP + SigV4 |
| 공유 URL | `application/config.json` → `sharing_url` | S3 문서·원본 → HTTPS Reference 링크 |

**uninstaller가 지우지 않는 것:** `analytics-for-bus-schedule` 라이브 `businfo` 파이프라인, Documents `docs/`·`markdown/` 원본.

---

## 아키텍처 (문서 + Context)

```mermaid
flowchart TB
  subgraph UI["Agent UI"]
    DOC[Documents 업로드 / Sync]
    CHAT[LangGraph + aws-context]
    REF["Reference: markdown + 원본 문서"]
  end

  subgraph Prep["Documents 전처리"]
    OCR[pdf2text multimodal OCR]
    META[".md.metadata.json<br/>original_url + ACL"]
  end

  subgraph S3["S3 {user}/documents/"]
    DOCS[docs/ 원본]
    MD[markdown/]
  end

  subgraph KB["agentic-work-managed-kb"]
    DS["DS agentic-work-{user}-s3 · markdown/"]
  end

  subgraph Ctx["AWS Context"]
    AC[agentic-work-context]
    KC[KB Connection]
    GC[Glue businfo]
  end

  DOC --> OCR --> META
  OCR --> MD
  DOC --> DOCS
  META --> MD
  MD --> DS --> KC --> AC
  DOCS -.->|original_url만 연결| META
  CHAT -->|context_*| AC
  CHAT -->|Retrieve + userContext| DS
  AC --> GC
  CHAT --> REF
```

Managed KB **Smart Parsing에 스캔·한국어 PDF를 맡기지 않습니다.** Documents가 업로드 시점에 멀티모달 OCR로 markdown을 만들고, KB·Context는 그 텍스트를 인덱싱·조회합니다. 사용자는 Reference의 **[원본 문서]**로 PDF 등을 그대로 엽니다.

---

## 어떤 정보를 가져오는가

### 1. 비정형 — Documents multimodal → markdown (+ 원본)

인덱싱 prefix (메인 사용자 local-part):

```text
{storage_user}/documents/markdown/
{storage_user}/documents/projects/markdown/                 # legacy
session-uploads/{storage_user}/documents/projects/markdown/ # legacy
```

레이아웃 (로컬 + S3):

```text
{user}/documents/
  docs/                         # 원본 (PDF 등) — 열람용, KB 인제스트 대상 아님
  markdown/
    {stem}.md                   # OCR/추출 텍스트 — KB가 보는 본문
    {stem}.md.metadata.json     # original_url + accessControlList + owner 등
  json/                         # 추출 메타
  document_list.json
```

- 로그인 `user_id`는 전체 이메일, **S3/마운트 경로만 local-part** (`kyopark2014`).
- Settings → Documents 업로드·Sync가 원본을 `docs/`에 두고, Foundation Model Parser(멀티모달)로 OCR한 뒤 `markdown/`에 publish합니다 ([`document-ocr.md`](document-ocr.md)).
- `{stem}.md.metadata.json`의 `metadataAttributes.original_url` = `s3://…/{user}/documents/docs/{원본파일}` (`includeForEmbedding: false`).
- DS 필터는 **`inclusionPrefixes`만** 사용합니다. **`inclusionPatterns`는 사용하지 않습니다** (넣으면 scanned=0).
- ACL이 없는 문서는 인제스트되지 않습니다 (global ACL + per-doc `accessControlList`).

#### 업로드·동기화

```mermaid
sequenceDiagram
  actor User
  participant UI as Documents UI
  participant DS as documents_service
  participant OCR as pdf2text multimodal
  participant S3 as S3 documents/
  participant KB as Managed KB DS ACL

  User->>UI: 파일 업로드
  UI->>DS: sync / parse
  DS->>S3: docs/{원본}
  DS->>OCR: PDF → 페이지 이미지 → Bedrock multimodal
  OCR-->>DS: markdown
  DS->>S3: markdown/{stem}.md
  DS->>S3: markdown/{stem}.md.metadata.json (original_url + ACL)
  DS->>KB: StartIngestionJob (markdown/ prefix)
```

### 2. 정형 — 버스 도착 (`businfo`)

- 원본: Glue `businfo.businfo` (Firehose JSON)
- 질의: Athena CTAS `businfo_parquet` → `ExecuteSql`

### 3. agentic-work-context MCP 도구

| MCP 도구 | 백엔드 | 용도 |
|----------|--------|------|
| `context_status` | GetAgentContext / GetConnection | 상태·ARN·`context_acl_user` |
| `context_search` | `SearchAgentContext` (+ ACL KB 보강) | 엔티티·스키마. `user_id` 있으면 `kbItems` 포함 |
| `context_traverse` | `TraverseAgentContext` | 관계 hop |
| `context_execute_sql` | `ExecuteSql` | Glue SQL (`businfo_parquet` 권장) |
| `context_kb_retrieve` | Bedrock `Retrieve` + `userContext` | ACL 문서 전용. `user_id` 또는 config `context_acl_user` |
| `context_agentic_retrieve` | `AgenticRetrieve` (+ ACL KB 보강) | 자연어 + **sources / citations / original_url** |

Agent UI에서 MCP `aws-context`를 켠 뒤 채팅으로 호출합니다.  
ACL markdown은 **`context_kb_retrieve`** 또는 **`user_id`가 실린 search/agentic** 경로로 가져옵니다.

#### 조회·원본 표시

```mermaid
sequenceDiagram
  actor User
  participant Chat as Agent UI
  participant MCP as aws-context
  participant CC as context_client
  participant Ctx as Context / Bedrock Retrieve

  User->>Chat: 문서 질문
  Chat->>MCP: context_agentic_retrieve / context_kb_retrieve
  MCP->>Ctx: AgenticRetrieve + ACL Retrieve
  Ctx-->>CC: chunks + NODE attributes
  CC->>CC: attributes.original_url → sources[]
  CC-->>Chat: url=markdown, original_url=docs 원본
  Chat-->>User: ### Reference + [원본 문서]
```

---

## Groundness (출처)

문서 기반 답변의 근거는 MCP JSON의 **`sources`** 를 기준으로 합니다.  
주 링크는 **KB가 인덱싱한 markdown**, 부가 링크는 metadata의 **원본 파일**입니다.

### MCP 응답 필드

| 필드 | 설명 |
|------|------|
| `sources[]` | UI Reference용 요약. `documentId`, `title`, `uri`, `url`(markdown 공유 URL), **`original_url`**(원본 `s3://` 또는 HTTPS), `content` |
| `sourceCount` | `sources` 개수 |
| `citations[]` | AgenticRetrieve 답변 구간별 참조 (`documentId` / `nodeId`) |
| `retrievedContext[]` / `items[]` | 문서 스니펫 (본문) |

`context_agentic_retrieve` · `context_kb_retrieve` 모두 `sources`를 채웁니다.  
`sharing_url`(예: `https://cowork.my-agentic-ai.click`)이 config에 있으면 agentic-work `docs/`·artifacts의 `s3://bucket/key` → `https://…/key` 로 `url` / `original_url`을 만듭니다.  
**ob-note vault** markdown(`storage-for-ob-note-…/{user}/vault/*.md`)은 cowork SPA trap을 피하기 위해 `ob_docs_url`(기본 `https://vault.my-agentic-ai.click`)의 `/?note=<vault-relative-path>` viewer로 매핑합니다.  
**Documents** markdown/docs(`{user}/documents/.../markdown|docs/...`)도 CF S3 behavior가 없어 SPA로 떨어지므로 `/{sharing}/api/documents/{filename}/markdown|pdf` 뷰어로 매핑합니다 (`context_client`, `chat.py`, `MessageBubble`).

`context_client`는 Context 그래프 NODE의 `attributes.original_url`을 DOCUMENT 청크에 매핑하고, 없거나 깨진 경우 markdown frontmatter/`documents/docs/` 경로로 추론합니다.

### Agent UI

| 위치 | 동작 |
|------|------|
| `runtime_agent/langgraph/chat.py` / tool parsers | `context_*` 결과에서 `sources`·`citations`·`retrievedContext`/`items` 파싱 |
| `application/tool_result_parsers.py` | Reference 줄 말미에 `[원본 문서]({original_url})` 추가 |
| 최종 답변 | `### Reference` — `[title](markdown url)` + 스니펫 + **원본 링크** |

예:

```text
1. [policy.md](https://…/markdown/policy.md), …요약… [원본 문서](https://…/docs/policy.pdf)
```

스킬 지침(`MCP/agentic-work-context/skills/my-agentic-work-context/SKILL.md`)도 모델이 `sources`의 title/url만 인용하도록 강제합니다.

### 코드

| 경로 | 내용 |
|------|------|
| `application/services/documents_service.py` | OCR·`docs/`·`markdown/`·`original_url` metadata |
| `application/documents/pdf2text.py` | 멀티모달 OCR |
| `application/services/documents_kb.py` | ACL DS sync (`markdown/` prefix) |
| `MCP/agentic-work-context/context_client.py` | `_sources_for_groundness`, `original_url` 복원, `_s3_uri_to_http` |
| `MCP/agentic-work-context/mcp_server_agentic_work_context.py` | 도구 docstring (`sources` + `original_url`) |
| `MCP/agentic-work-context/skills/my-agentic-work-context/SKILL.md` | Groundness 규칙 |
| `application/tool_result_parsers.py` | `[원본 문서]` Reference 렌더 |
| `runtime_agent/langgraph/chat.py` | Reference 섹션 생성 |

배포 후 Runtime 이미지에 반영하려면:

```bash
cd MCP/agentic-work-context && python3 installer.py
```

---

## 권한 제어 (현재)

### Managed KB S3 ACL (per-user data source, optional)

- DS 이름: `agentic-work-{user}-s3` (aws-context의 `{project}-{user}-s3`와 동일 패턴). 설치 시 메인 사용자 DS를 만들고, Documents Sync가 로그인 사용자 DS를 추가/동기화합니다.
- **기본: ACL OFF** (`--disable-kb-acl` / `access_control.acl_enabled=false`). AWS Context 데모용. ON은 `--enable-kb-acl`.
- ACL ON일 때만: `aclEnabled=true` + global ACL JSON merge + Retrieve `userContext.userId`.
- 레거시 공유 DS `agentic-work-managed-kb-s3-acl`은 같은 prefix면 `agentic-work-{user}-s3`로 rename(또는 모드 불일치 시 recreate).
- Documents Sync의 `{file}.md.metadata.json`에 **`original_url`**(원본 `docs/` S3 URI)을 넣습니다. ACL ON이면 per-doc `accessControlList`도 사용합니다.
- 자세한 권한 모델: [`rag-user-access-restriction.md`](rag-user-access-restriction.md)

### Context data-access role

Glue/KB access role trust에 `sts:AssumeRole` + **`sts:SetContext`** (TIP 준비).  
KB policy에 `bedrock:Retrieve` · `GetDocumentContent` · `GetKnowledgeBase` 포함.

### 호출 경로

```text
Agent UI (Google 로그인)
  → LangGraph + agentic-work-context MCP (AgentCore, SigV4)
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
| `MCP/agentic-work-context/` | Context MCP Runtime |
| `MCP/agentic-work-context/context_client.py` | Context API + ACL retrieve + **sources / original_url** |
| `MCP/agentic-work-context/mcp_server_agentic_work_context.py` | MCP 도구 |
| `test_agentic_work_context.py` | root ACL 스모크 |
| `MCP/agentic-work-context/test_agentic_work_context.py` | Runtime/local 도구 스모크 |
| `application/services/documents_service.py` | Documents 업로드·OCR·metadata |
| `application/services/documents_kb.py` | per-user DS (`agentic-work-{user}-s3`) ensure + ingestion |
| `application/utils.py` | markdown metadata + ACL |
| [`document-ocr.md`](document-ocr.md) | Documents OCR → markdown 운영 노트 |
| 형제 [`../aws-context/README.md`](../aws-context/README.md) | Documents OCR · 원본 Reference 아키텍처 |

---

## 운영 순서

1. `analytics-for-bus-schedule`로 Glue `businfo` 존재 확인  
2. `python3 installer.py --aws-context-only` (또는 풀 설치)  
3. Documents Configure → **Foundation Model Parser(ON)** → Sync → S3 `docs/` + `markdown/` + `.metadata.json`(`original_url`) 확인  
4. Managed KB ingestion (콘솔/API) — scanned가 `markdown/` 파일 수와 맞는지 확인  
5. `cd MCP/agentic-work-context && python3 installer.py`  
6. 검증: `python test_agentic_work_context.py` 또는  
   `cd MCP/agentic-work-context && python test_agentic_work_context.py --local --query "Entra ID" --message "Entra ID?"`  
7. Agent UI에서 aws-context로 SQL + 문서 질의 → 답변 아래 **Reference**(markdown + **[원본 문서]**) 확인  

---

## 참고

- [Governing access (AWS Context)](https://docs.aws.amazon.com/context/latest/userguide/governing-access.html)
- [User-level access with TIP](https://docs.aws.amazon.com/context/latest/userguide/identity-user-level-access.html)
- [ACL-aware retrieval (`userContext`)](https://docs.aws.amazon.com/bedrock/latest/userguide/kb-test-retrieve-acl.html)
- [S3 document-level ACLs](https://docs.aws.amazon.com/bedrock/latest/userguide/kb-managed-ds-s3-acl.html)
- aws-context: [`MCP/agentic-work-context/README.md`](MCP/agentic-work-context/README.md)
- Documents OCR: [`document-ocr.md`](document-ocr.md)
- 형제: [`../aws-context/README.md`](../aws-context/README.md) — [Documents multimodal OCR · 원본 문서](../aws-context/README.md#documents--multimodal-ocr--원본-문서-표시)
