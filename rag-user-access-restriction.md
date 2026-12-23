# Managed KB ACL — 사용자 접근 제어

agentic-work의 **Managed Knowledge Base**에서 S3 문서 ACL로 사용자별 RAG 조회를 제한하는 방식입니다.  
IAM은 “API를 호출할 수 있는가”만 제어하고, **어떤 문서를 볼 수 있는가**는 Bedrock이 `userContext.userId` ↔ ACL `Name`으로 필터링합니다.

관련 전체 Context 구성은 [`aws-context.md`](aws-context.md)를 참고하세요.

---

## ACL이란?

**ACL** = **Access Control List** (접근 제어 목록).

객체(파일·문서·리소스)마다 “누가 무엇을 할 수 있는지”를 **엔트리 목록**으로 적어 두는 권한 모델입니다. 각 항목은 보통 **주체(Name)** · **주체 유형(Type)** · **허용/거부(Access)** 로 구성됩니다.

| 구분 | 설명 |
|------|------|
| 일반 개념 | OS·파일 시스템·네트워크 장비에서 쓰는 고전적 권한 목록. [Wikipedia: Access-control list](https://en.wikipedia.org/wiki/Access-control_list) |
| 이 문서에서의 ACL | Amazon Bedrock **Managed Knowledge Base**의 **문서 단위** 접근 목록 (`accessControlList`). 조회 시 `userContext.userId`(이메일)와 매칭해 허용된 문서만 반환 |
| agentic-work 엔트리 | `Name` = 로그인 이메일, `Type` = `USER`, `Access` = `ALLOW` (또는 `DENY`; deny가 allow보다 우선) |

S3 버킷 정책의 “S3 ACL”(공개 읽기 등)과 이름이 비슷하지만, 여기서 말하는 것은 **KB 인제스트·Retrieve용 문서 ACL**입니다. 버킷 Object ACL과는 별개입니다.

### Bedrock에서의 동작 요지

1. Data source 생성 시 **`aclEnabled=true`** (이후 on/off 불가에 가깝게 취급).
2. 인제스트 시 문서(또는 prefix global ACL)에 `accessControlList`를 붙임.
3. Retrieve 시 **`userContext.userId`** 에 인증된 사용자 이메일을 전달.
4. KB는 해당 사용자가 ALLOW된 문서만 결과에 포함. `userContext`가 없으면 ACL DS는 **0건**.

중요: Bedrock ACL awareness는 **필터링**이지 단독 인가(authorization)가 아닙니다. 엔드유저 인증과 검증된 신원 전달은 **앱이 책임**집니다.

### 관련 링크

| 주제 | 링크 |
|------|------|
| ACL 일반 개념 | [Access-control list (Wikipedia)](https://en.wikipedia.org/wiki/Access-control_list) |
| ACL-aware retrieval (`userContext`) | [ACL-aware retrieval on managed knowledge bases](https://docs.aws.amazon.com/bedrock/latest/userguide/kb-test-retrieve-acl.html) |
| S3 커넥터 문서 ACL | [Using S3 ACLs with managed knowledge bases](https://docs.aws.amazon.com/bedrock/latest/userguide/kb-managed-ds-s3-acl.html) |
| Custom DS 문서 ACL | [Document-level access controls](https://docs.aws.amazon.com/bedrock/latest/userguide/kb-managed-ds-custom-acl.html) |
| 실무 블로그 (세분 권한) | [Fine-grained access control for Managed KB tools](https://aws.amazon.com/blogs/machine-learning/fine-grained-access-control-for-amazon-bedrock-managed-knowledge-base-tools/) |
| AWS Context Managed KB ACL | [Amazon Bedrock Managed Knowledge Bases ACLs](https://docs.aws.amazon.com/context/latest/userguide/mkb-acls.html) |
| Context 비정형 문서 ACL | [Document ACLs from your connectors](https://docs.aws.amazon.com/context/latest/userguide/unstructured-acls.html) |

---

## 한 줄 요약

- 사용자마다 DS(`agentic-work-{user}-s3`)를 추가합니다. **`aclEnabled`는 설치 설정**입니다.
- **기본값: ACL OFF** (AWS Context 데모). 켜려면 `python installer.py --aws-context-only --enable-kb-acl`.
- ACL ON일 때: 문서마다 **ALLOW 이메일**을 global ACL + per-doc `accessControlList`에 기록하고, 조회 시 `userContext.userId`로 필터합니다.
- ACL OFF일 때: DS는 `aclEnabled=false`, Retrieve에 `userContext`를 넣지 않으며 KB 문서를 이메일 없이 조회합니다.
- `aclEnabled`는 DS 생성 후 변경 불가 → 모드 전환 시 installer가 DS를 **재생성**합니다.

---

## ACL on/off 설정

| 방법 | 예 |
|------|----|
| installer (권장) | `python installer.py --aws-context-only --disable-kb-acl` (기본) / `--enable-kb-acl` |
| 환경변수 | `CONTEXT_ACL_ENABLED=true\|false` |
| config | `access_control.acl_enabled` / 최상위 `acl_enabled` in `aws_context_config.json` |

기본 상수: `aws_context_stack.CONTEXT_ACL_ENABLED_DEFAULT = False`.

모드를 바꾸면 **기존 DS를 삭제하고 새로 만듭니다** (`aclEnabled`는 update로 바꿀 수 없음).

---

## Per-user data source와 ACL — 어떻게 적용하나

사용자마다 data source를 추가해도, **권한 경계는 DS가 아니라 ACL**입니다 (ACL이 켜진 경우). 역할이 다릅니다.

| 레이어 | 무엇을 하는가 | 무엇을 하지 않는가 |
|--------|----------------|---------------------|
| **① Per-user DS** (`agentic-work-kyopark2014-s3`) | 인제스트 범위를 `{user}/documents/markdown/` (+ legacy)로 한정. `aclEnabled=true`로 생성 | 같은 Managed KB 아래 여러 DS를 Retrieve가 **한꺼번에** 검색하므로, prefix만으로 타 사용자 문서 차단 불가 |
| **② Global ACL JSON** | prefix별 ALLOW 이메일 merge (`ensure_global_acl_file`) | 문서 단위 세분 권한은 per-doc이 담당 |
| **③ Per-doc `accessControlList`** | `{stem}.md.metadata.json`에 업로더 이메일 ALLOW. global보다 **우선** | ACL이 없으면 해당 문서는 **인제스트되지 않음** |
| **④ 조회 `userContext.userId`** | Bedrock Retrieve가 ACL `Name`과 이메일 매칭 → 허용 문서만 반환 | Context Search/AgenticRetrieve(TIP 없음)만으로는 ACL 문서가 비거나 Glue 위주 |

```text
설치 / Documents Sync
  → DS agentic-work-{user}-s3  (aclEnabled, user prefix만 스캔)
  → global ACL에 해당 prefix + ALLOW 이메일 merge
  → markdown sidecar에 accessControlList 기록
  → StartIngestionJob

조회 (aws-context)
  → Retrieve(userContext.userId=로그인 이메일)
  → Bedrock이 ACL Name 매칭 필터
```

정리:

- **DS** = 사용자별 **인제스트 단위** (aws-context의 `{project}-{user}-s3`와 동일 네이밍).
- **ACL** = 실제 **조회 차단** (global + per-doc + `userContext`).
- 한 KB에 사용자 DS가 여러 개여도 Retrieve는 KB 전체를 보므로, **prefix 분리와 ACL을 함께** 둡니다.

---

## 왜 ACL인가

| 방식 | 한계 |
|------|------|
| 공유 KB + 앱 단 필터 | 임베딩/청크가 이미 섞여 있으면 누수 위험이 큼 |
| S3 prefix / per-user DS만 분리 | 같은 KB에서 교차 검색 시 권한 경계가 약함 |
| **Managed KB 문서 ACL** | 인제스트 시 권한을 붙이고, Retrieve 시 Bedrock이 강제 필터 |

ACL이 없는 문서는 **인제스트되지 않습니다** (global ACL + per-doc `accessControlList`).

---

## 구성 요소

| 구성요소 | 위치 / 이름 | 역할 |
|----------|-------------|------|
| Managed KB | `agentic-work-managed-kb` | 서비스 관리형 임베딩 (앱의 유일한 KB) |
| S3 data source | `agentic-work-{user}-s3` | 사용자별 DS. **`aclEnabled=true`**, prefix=`{user}/documents/markdown/` |
| Global ACL | `s3://{bucket}/acl/agentic-work-managed-kb-global-acl.json` | prefix별 ALLOW 이메일 (사용자 추가 시 merge) |
| Per-doc ACL | `{stem}.md.metadata.json` → `accessControlList` | 문서별 ALLOW (global보다 우선) |
| 조회 신원 | `userContext.userId` | 로그인 **전체 이메일** |

### 신원 매핑

| 용도 | 값 예 |
|------|--------|
| S3 / DS 경로 (local-part) | `kyopark2014/documents/markdown/` |
| ACL `Name` / Retrieve `userId` | `kyopark2014@gmail.com` |

경로와 ACL 이름은 다릅니다. ACL은 **이메일 문자열 일치**만 보며, 별칭 해석은 없습니다.

---

## 인제스트 흐름

```mermaid
sequenceDiagram
  actor User
  participant Docs as Documents Sync
  participant S3 as S3 documents/
  participant ACL as Global / per-doc ACL
  participant KB as Managed KB DS

  User->>Docs: 업로드 / Sync
  Docs->>S3: docs/{원본}, markdown/{stem}.md
  Docs->>ACL: ensure global ACL (prefix ALLOW)
  Docs->>S3: {stem}.md.metadata.json (accessControlList + original_url)
  Docs->>KB: StartIngestionJob (aclEnabled DS, markdown/ prefix)
  Note over KB: ACL 없는 문서는 스킵
```

### 1. Data source (`aclEnabled=true`)

설치·Documents Sync가 사용자별 DS를 만듭니다.

- 이름: `agentic-work-kyopark2014-s3` 형태 (`aws_context_stack.documents_data_source_name`)
- `inclusionPrefixes`만 사용 (`inclusionPatterns`는 scanned=0을 유발할 수 있음)
- 레거시 공유 DS `agentic-work-managed-kb-s3-acl`은 동일 prefix/ACL이면 per-user 이름으로 rename

구현: [`aws_context_stack.py`](aws_context_stack.py), [`application/services/documents_kb.py`](application/services/documents_kb.py)

### 2. Global ACL JSON

`ensure_global_acl_file`이 prefix마다 ALLOW 항목을 merge합니다.

```json
[
  {
    "keyPrefix": "s3://{bucket}/kyopark2014/documents/markdown/",
    "aclEntries": [
      {
        "Name": "kyopark2014@gmail.com",
        "Type": "USER",
        "Access": "ALLOW"
      }
    ]
  }
]
```

### 3. Per-document metadata

Documents가 OCR markdown 옆에 sidecar를 둡니다.

```text
{user}/documents/markdown/
  {stem}.md
  {stem}.md.metadata.json   # accessControlList + original_url + owner …
```

`accessControlList` 예 (`application/utils.py` → markdown metadata builder):

```json
{
  "accessControlList": [
    {
      "Name": "kyopark2014@gmail.com",
      "Type": "USER",
      "Access": "ALLOW"
    }
  ],
  "metadataAttributes": {
    "original_url": { "...": "s3://…/docs/{원본}" }
  }
}
```

- `acl_names` = 로그인 이메일 (TIP / `userContext`와 동일해야 함)
- `owners` = 보통 storage local-part (메타 속성)
- 문서 ACL이 있으면 global보다 **우선**

---

## 조회 흐름

```mermaid
flowchart LR
  UI["Agent UI<br/>Google 로그인 이메일"]
  MCP["agentic-work-context MCP"]
  A["Context API<br/>Search / AgenticRetrieve"]
  B["Bedrock Retrieve<br/>userContext.userId"]
  KB["Managed KB<br/>ACL 필터"]

  UI --> MCP
  MCP --> A
  MCP --> B
  A -.->|TIP 없음 → ACL 문서 비거나 Glue 위주| KB
  B -->|이메일 매칭| KB
```

### 호출 경로

```text
Agent UI (로그인 이메일)
  → LangGraph + agentic-work-context MCP (AgentCore, SigV4)
    → (A) Context API — Search / Traverse / ExecuteSql / AgenticRetrieve
    → (B) bedrock-agent-runtime Retrieve(userContext.userId=이메일)
```

| 경로 | ACL 문서 |
|------|----------|
| **(A) Context API** | TIP 미연동 → Managed KB ACL 문서는 비거나 Glue 위주 |
| **(B) Retrieve + `userContext`** | 이메일 매칭된 문서만 반환. ACL 보강의 실제 경로 |

MCP 도구:

| 도구 | ACL 관련 |
|------|----------|
| `context_kb_retrieve` | Bedrock `Retrieve` + `userContext` (ACL 문서 전용) |
| `context_search` / `context_agentic_retrieve` | Context API + `user_id` 있으면 ACL Retrieve 보강 |

구현: [`MCP/agentic-work-context/context_client.py`](MCP/agentic-work-context/context_client.py) (`resolve_acl_user`, `kb_retrieve`)

### 이메일 결정 순서

`resolve_acl_user`:

1. 인자 `user_id`
2. 환경변수 `CONTEXT_ACL_USER` / `AGENTCORE_USER_ID`
3. config `context_acl_user` / `access_control.acl_user`
4. 부모 `aws_context_config.json`의 동일 필드

`@`가 포함된 값만 사용합니다. 없으면 ACL retrieve는 실패하거나 **0건**입니다.

### Retrieve 호출 형태

```python
client.retrieve(
    knowledgeBaseId=kb_id,
    retrievalQuery={"text": query},
    retrievalConfiguration={
        "managedSearchConfiguration": {"numberOfResults": n},
    },
    userContext={"userId": acl_user},  # 로그인 이메일
)
```

Bedrock이 청크의 ACL `Name`과 `userId`를 비교해 허용분만 반환합니다.

---

## 권한 레이어 정리

| 레이어 | 제어 대상 | 비고 |
|--------|-----------|------|
| MCP / Runtime IAM (SigV4) | Context·Bedrock API 호출 가능 여부 | 문서 내용 필터 아님 |
| Context data-access role | Glue / KB access, `sts:SetContext` 준비 | TIP용 골격 |
| **Managed KB 문서 ACL** | 반환되는 문서·청크 | `userContext.userId` ↔ ACL `Name` |

### TIP 현황

사용자 신원을 Context 그래프 경로까지 완전히 전파하려면 **Trusted Identity Propagation**이 필요합니다.  
`sts:SetContext`는 역할에 준비되어 있으나 AgentCore/앱 TIP 연동은 **미구현**입니다.  
지금은 **Retrieve + `userContext`** 로 ACL 문서 본문을 확보합니다.

---

## 코드 위치

| 경로 | 내용 |
|------|------|
| [`aws_context_stack.py`](aws_context_stack.py) | Managed KB, `aclEnabled` DS, global ACL 업로드 |
| [`application/services/documents_kb.py`](application/services/documents_kb.py) | per-user DS ensure + ingestion |
| [`application/utils.py`](application/utils.py) | `.md.metadata.json` + `accessControlList` |
| [`MCP/agentic-work-context/context_client.py`](MCP/agentic-work-context/context_client.py) | `resolve_acl_user`, ACL Retrieve, sources |
| [`MCP/agentic-work-context/mcp_server_agentic_work_context.py`](MCP/agentic-work-context/mcp_server_agentic_work_context.py) | `context_kb_retrieve` 등 |
| [`test_agentic_work_context.py`](test_agentic_work_context.py) | ACL Retrieve 스모크 |

---

## 검증 체크리스트

1. Global ACL JSON에 대상 사용자 prefix + ALLOW 이메일이 있는지  
2. `markdown/*.md.metadata.json`에 `accessControlList`가 있는지 (없으면 인제스트 안 됨)  
3. DS가 `aclEnabled=true`이고 `markdown/` prefix만 보는지  
4. 조회 시 `user_id` / `context_acl_user`가 **ACL Name과 동일한 이메일**인지  
5. `python test_agentic_work_context.py` 또는  
   `cd MCP/agentic-work-context && python test_agentic_work_context.py --local --query "…" --message "…"`  
6. 다른 이메일로 Retrieve하면 해당 사용자 문서가 **0건**인지

---

## 참고

공식·개념 링크는 위 **[ACL이란?](#acl이란)** 표를 우선하세요.

- 형제 프로젝트 Context 권한 모델: [`../aws-context/README.md`](../aws-context/README.md) (Managed KB ACL · TIP)
- agentic-work Context 운영: [`aws-context.md`](aws-context.md)
