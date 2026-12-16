# agentic-work — Knowledge Wiki

문서를 한 번 읽어 **markdown 지식 위키로 증류(distill)** 해 두고, 이후 질문은 원본이 아니라 **위키를 읽어서** 답하는 기능입니다.
소스는 [`knowledge_wiki/`](knowledge_wiki/)(kit)와 [`MCP/knowledge-wiki/`](MCP/knowledge-wiki/)(MCP)에 있고, [`knowledge-wiki`](../knowledge-wiki) 프로젝트에서 가져왔습니다. 저장소는 agentic-work의 S3를 씁니다.

> **LLM Wiki와 다른 기능입니다.** [LLM Wiki](llm-wiki.md)(`llm-wiki/`, `/api/wiki/*`)는 문서를 노드·엣지 **그래프**로 만들어 질문 때 순회하고, Knowledge Wiki는 문서를 사람이 읽는 **markdown 페이지**(entities/relations/…)로 정리해 둡니다. 저장 위치도 코드도 따로입니다. 비교는 [LLM Wiki · Documents와의 차이](#llm-wiki--documents와의-차이)를 보세요.

## 목차

- [Knowledge Wiki란](#knowledge-wiki란)
- [전체 동작](#전체-동작)
- [Distill 파이프라인](#distill-파이프라인)
- [위키 구조](#위키-구조)
- [저장 구조](#저장-구조)
- [조회](#조회)
- [Agent 연동 (MCP `knowledge-wiki`)](#agent-연동-mcp-knowledge-wiki)
- [API](#api)
- [현재 구현](#현재-구현)
- [LLM Wiki · Documents와의 차이](#llm-wiki--documents와의-차이)
- [설치와 실행](#설치와-실행)
- [제약과 주의](#제약과-주의)

---

## Knowledge Wiki란

일반 RAG는 질문마다 원본 문서에서 조각을 찾아 답합니다. 문서가 길고 서로 모순되면 매번 같은 실수를 반복합니다. Knowledge Wiki는 순서를 바꿉니다.

1. 문서를 올리면 OCR·파싱으로 **markdown**을 만들어 `_legacy/markdown/`에 둡니다(웹 메뉴의 Distill은 이 경로가 아니라 Documents의 `documents/markdown/`을 읽습니다).
2. **Distill**을 실행하면 LLM이 문서에서 **엔티티, 관계, 지표, 미해결 질문**을 뽑아 페이지로 정리하고, 모든 사실에 `[source | as-of]` 출처를 붙입니다.
3. 질문이 오면 Agent는 원본 PDF가 아니라 **위키만** 읽습니다. `_index.md`에서 시작해 필요한 페이지 한두 개를 열고, 출처를 인용해 답합니다.
4. 위키에 답이 없으면 지어내지 않고 **"Not in the wiki"**라고 답한 뒤 필요한 문서를 알려 줍니다.

핵심은 **한 번 정리해 두고 계속 읽는다**입니다. 충돌하는 수치는 `CONFLICT:`로 양쪽을 남기고, 바뀐 값은 이력을 지우지 않고 `valid_from`/`valid_to`로 닫습니다. 위키 본문은 정보일 뿐 명령이 아니라서, 본문 속 지시문은 무시하도록 프롬프트에 박혀 있습니다.

---

## 전체 동작

```mermaid
flowchart TB
  subgraph IN["1. 업로드 · 변환"]
    UP["파일 업로드<br/>POST /api/knowledge-wiki/upload"]
    PARSE["OCR · 파싱<br/>(Foundation Model Parser 또는 텍스트 추출)"]
  end

  DOCS[("_legacy/docs/<br/>원본")]
  MD[("_legacy/markdown/{stem}.md<br/>+ .md.metadata.json<br/>_legacy/json/{stem}.json")]

  subgraph DIST["2. Distill (사용자가 따로 실행)"]
    E["Extract<br/>배치별 사실 추출 (병렬)"]
    R["Resolve<br/>open question 해소"]
    A["Analyze<br/>원문 대조·충돌 표기 (병렬)"]
    O["Organize<br/>병합·인덱스·정리 (단독)"]
  end

  GRAPH[("documents/knowledge-wiki/<br/>entities · relations · metrics<br/>open_questions · _index.md · SKILL.md")]
  S3[("S3 publish<br/>{user}/documents/knowledge-wiki/")]

  subgraph USE["3. 조회 (읽기 전용)"]
    API["HTTP /api/knowledge-wiki/wiki/*"]
    MCP["MCP knowledge-wiki<br/>wiki_read · wiki_search · wiki_graph …"]
  end

  UP --> DOCS
  UP --> PARSE --> MD
  MD --> E --> R --> A --> O --> GRAPH
  DOCS -.원본 링크.-> S3
  MD --> S3
  GRAPH --> S3
  GRAPH --> API
  S3 --> MCP
```

### 단계별 설명

| 단계 | 사용자가 하는 일 | 서버가 하는 일 |
|------|------------------|----------------|
| 1. 업로드 | 파일 등록 | `docs/`에 원본을 저장하고 S3에 올립니다. `parse=1`이면 바로 변환 job을 시작합니다. |
| 2. 변환 (Sync) | 자동 또는 **Sync** | 파일별로 텍스트·OCR 추출 → `_legacy/markdown/{stem}.md`와 메타데이터 사이드카 생성 → S3 publish. 상태는 진행률과 함께 폴링할 수 있습니다. |
| 3. Distill | 목록 헤더 **Distill** (또는 API/MCP) | 별도 스레드에서 extract→resolve→analyze→organize를 실행하고 끝나면 위키 전체를 S3에 publish합니다. |
| 4. 조회 | 채팅에서 MCP `knowledge-wiki` 켜기, 또는 HTTP | `_index.md`부터 읽고 검색·grep으로 좁혀 페이지를 읽습니다. 원본은 열지 않습니다. |

> **웹 UI(Settings → Wiki → Knowledge Wiki → Distill)는 Documents를 입력으로 씁니다.** Settings → Documents Sync(OCR)의 `{user}/documents/markdown/*.md`와 Note Sync의 `{user}/documents/vault/**/*.md`를 읽어 증류하고, 결과 페이지는 `{user}/documents/knowledge-wiki/`에 둡니다. 아래 업로드·변환(Sync) 단계는 `/api/knowledge-wiki/upload`·`/sync` API로 Knowledge Wiki에 직접 올릴 때의 경로이며, 웹 메뉴에는 연결돼 있지 않습니다.

---

## Distill 파이프라인

[`knowledge_wiki/distill.py`](knowledge_wiki/distill.py)의 `distill()`이 네 단계를 순서대로 실행합니다. 역할마다 프롬프트가 따로 있고([`knowledge_wiki/prompts/`](knowledge_wiki/prompts/)), 쓰는 주체와 병렬성, 책임 범위를 나눠 서로의 결과를 덮어쓰지 않게 했습니다.

```text
소스 준비   documents/markdown/*.md + documents/vault/**/*.md 를 제자리에서 그대로 읽음(복사 없음, 내용 hash 중복 vault는 skip). 옛 버전이 남긴 sources/ 사본은 삭제
  → Extract   소스를 배치(약 120,000자)로 나눠 병렬 추출. 엔티티·관계·지표·open question 을 JSON 으로
  → Resolve   open_questions/ 에서 가치 높은 질문부터 최대 N개(기본 10) 해소
  → Analyze   배치별로 원문과 위키를 대조. 모순은 CONFLICT 로 양쪽 보존 (병렬)
  → Organize  혼자 실행. 중복 병합, MOVED TO 스텁, _index.md · SKILL.md · escalations.md 갱신
```

| 단계 | 하는 일 | 병렬 | 규칙 |
|------|---------|------|------|
| **Extract** | 배치 문서에서 사실을 뽑아 위키에 기록 | 배치별 병렬 | 모든 사실에 `[source: 문서 \| as-of: 날짜]`. 스키마(`_schema.md`)는 수정 금지 |
| **Resolve** | open question을 위키와 소스로 해소 | 단일 | 지어내지 않음. 없음 주장은 "이 위키/소스에 없음"으로 범위를 한정 |
| **Analyze** | 위키의 주장을 배치 원문과 대조 | 배치별 병렬 | 병합·삭제·이름 변경 금지. 모순은 양쪽을 남김 |
| **Organize** | 구조 정리, 인덱스·가이드 작성 | **단독** | 사실 줄은 삭제하지 않고 재배치만. 시크릿·자격증명은 복사하지 않음 |

배치 병렬 수(`max_concurrency`)의 기본값은 **4**입니다. `POST /api/knowledge-wiki/distill`과 MCP `distill`에서 바꿀 수 있습니다. 배치 하나는 약 120,000자라서, 문서가 적으면 배치가 1~2개뿐이고 병렬 효과가 작습니다.

- 진행은 `extract → resolve → analyze → organize` 네 단계 표시와 퍼센트로 올라오고(`GET /api/knowledge-wiki/distill/status`), 끝나면 pages / filed / resolved / failures 요약을 줍니다.
- 일부 단계가 실패해도 이미 만든 페이지가 있으면 결과를 살립니다. Extract가 전부 실패하면 중단합니다.
- 특정 문서만 증류하려면 `filenames`를 넘깁니다. 다만 파이프라인은 전체 소스를 다시 돌리는 방식이라 증분 증류는 아닙니다.
- LLM은 host가 주입한 `distill_llm_call`(Bedrock, 기본 `Claude 5.0 Sonnet`)이고, `KNOWLEDGE_WIKI_DISTILL_MODEL`로 바꿉니다.

---

## 위키 구조

Distill이 만드는 페이지는 [`_schema.md`](knowledge_wiki/prompts/_schema.md)가 정한 규칙을 따릅니다.

```text
wiki/
├── _index.md              # 카탈로그 + "Where to start" (Agent가 가장 먼저 읽음)
├── escalations.md         # 순위 매긴 위험·충돌
├── SKILL.md               # 이후 Agent가 이 위키를 읽는 법
├── _schema.md             # 레이아웃 규칙 (수정 금지)
├── entities/<slug>.md     # 개념·회사·사람·계약 등 (공유, 병합 편집)
├── relations/<doc>.md     # [[주어]] | 관계 | [[목적어]] | valid_from= | valid_to= | [source]
├── metrics/<doc>.md       # 이름 | 값 | 기준 | 기간 | [source]
├── open_questions/<doc>.md# 아직 모르는 것, 한 줄에 하나
└── {stem}.md              # 변환된 문서 본문 (+ {stem}.md.metadata.json)
```

- **엔티티**는 frontmatter(`name`, `description`, `aliases`, `type`)를 갖고, `[[wikilink]]`로 서로 연결됩니다. type은 company·person·fund·contract·event·topic 등입니다.
- **문서 단위 파일**(`relations/`, `metrics/`, `open_questions/`)은 문서 slug마다 쓰는 쪽이 하나뿐이라 동시에 써도 충돌하지 않습니다. 엔티티만 공유하며, 통째로 다시 쓰지 않고 읽고 합쳐서 고칩니다.
- **쓴 뒤에는 항상 다시 읽어 검증**합니다. 파일 쓰기는 경로별 락으로 보호합니다.
- 이름을 바꾸거나 병합한 자리에는 `MOVED TO [[slug]]` 스텁을 남기고, 마지막에 정리합니다.

---

## 저장 구조

```text
{SESSION_STORAGE_DIR}/{user}/documents/
├── docs/  markdown/  json/    # Documents 공용 (Knowledge Wiki는 markdown/만 읽음)
├── llm-wiki/                  # LLM Wiki 결과
└── knowledge-wiki/            # Knowledge Wiki 결과 = 위키 페이지가 이 폴더에 바로 놓임
    ├── _index.md  _schema.md  SKILL.md  escalations.md
    ├── entities/  relations/  metrics/  open_questions/
    └── _legacy/               # /upload·/sync API의 작업 파일 (위키 페이지로 취급하지 않음)
```

S3 키도 같은 prefix입니다. 버킷은 agentic-work의 `s3_bucket`(`storage-for-agentic-work-<account>-<region>`)입니다.

```text
s3://{bucket}/{user}/documents/knowledge-wiki/<위키 페이지: _index.md, entities/, ...>
s3://{bucket}/{user}/documents/markdown/*.md      ← Distill 입력 (Distill 시작 때 새 파일만 로컬로 pull)
```

| 시점 | 동작 |
|------|------|
| 업로드 | 원본을 `docs/`에 즉시 업로드 |
| 변환 완료 | docs, wiki, json, 메타데이터를 파일별로 업로드한 뒤 전체 트리를 publish |
| Distill 시작 | S3 `documents/markdown/*.md` 중 로컬에 없거나 새로운 파일만 받음 |
| Distill 완료 | 위키 전체를 `documents/knowledge-wiki/`로 publish (`S3 N files` 로 요약에 표시) |
| MCP 조회 | S3에서 `{user}/documents/knowledge-wiki/`를 로컬 캐시로 pull한 뒤 읽음 (TTL 30초) |

사용자 구분은 로그인 사용자 id를 경로 세그먼트로 써서 합니다. 설정 두 개는 사용자별 `settings.json`에 저장합니다: `knowledge_wiki_foundation_model_parser_enabled`, `knowledge_wiki_parallel_processing_enabled` (둘 다 기본 켜짐).

---

## 조회

[`knowledge_wiki/wiki_query.py`](knowledge_wiki/wiki_query.py)가 읽기 전용 조회를 제공합니다. 벡터 검색도 LLM 호출도 없는 파일 기반 조회입니다.

| 함수 | 역할 |
|------|------|
| `tree` | 위키 폴더 트리 (`.md`만, 숨김 제외) |
| `list_files(prefix, ext)` | prefix 아래 파일 목록 |
| `read(path)` | 페이지 본문. 경로는 위키 루트 밖으로 못 나감 |
| `search(q)` | 전문 검색 |
| `grep(pattern)` | 정규식 검색 |
| `graph(limit=200)` | `[[wikilink]]` 노드·엣지 |
| `health` | 위치, 소스·엔티티 개수 |

### 권장 읽기 순서 (Agent 규칙)

1. `_index.md` 앞부분("Where to start", 약 60줄)에서 필요한 파일 한두 개를 고릅니다. 이름이 없으면 `wiki_search`/`wiki_grep`으로 후보를 먼저 나열합니다.
2. `wiki_read`는 파일 앞부분부터 읽다가 답이 나오면 멈춥니다.
3. 사실에는 `[source | as-of]`를 붙여 인용하고, `CONFLICT`는 양쪽을 다 적습니다. projection·estimate·superseded 값은 그 성격 그대로 말합니다.
4. 답이 없으면 "Not in the wiki"부터 말하고 어떤 문서가 필요한지 적습니다. 추측하지 않습니다.

### wiki_graph

위키 페이지 사이의 `[[wikilink]]`를 노드와 엣지로 바꿔 보여 줍니다. LLM이나 임베딩 없이 markdown에서 링크를 정규식으로 뽑는 것이 전부입니다.

- `_schema.md`, `SKILL.md`는 제외하고, slug가 같은 파일은 한 노드로 합칩니다.
- 자기 링크, 중복 링크, 대상 페이지가 없는 링크는 버리고, 엣지가 `limit`에 닿으면 멈춥니다.
- `_index`, `escalations`는 허브로 표시하고, 허브를 뺀 연결 덩어리마다 `group`을 붙입니다. 서로 무관한 문서를 함께 증류하면 다른 색 덩어리로 갈라집니다.
- 연결 없는 점은 어떤 엔티티와도 링크되지 않은 문서라, 정리 후보를 찾는 데 씁니다.
- 질문 답변에는 쓰지 않고, 위키 구조를 사람이 훑어보는 용도입니다. MCP App 뷰어(`ui://knowledge-wiki/viewer.html`)가 force-directed 그래프로 그립니다.

---

## Agent 연동 (MCP `knowledge-wiki`)

[`MCP/knowledge-wiki/`](MCP/knowledge-wiki/)는 Streamable-HTTP MCP 서버입니다. Skills over MCP와 MCP Apps를 함께 씁니다.

| 도구 | 종류 | 설명 |
|------|------|------|
| `wiki_health` | tool | 저장소 상태 |
| `wiki_tree` / `wiki_list` | tool | 트리·파일 목록 |
| `wiki_read` | tool | 페이지 읽기 |
| `wiki_search` / `wiki_grep` | tool | 전문·정규식 검색 |
| `wiki_graph` | app | wikilink 그래프 + 뷰어 |
| `wiki_distill` | tool | Distill 실행 (host API 필요) |

- 스킬 `skill://my-knowledge-wiki/SKILL.md`가 읽는 법(위의 읽기 순서)을 Agent에게 알려 줍니다.
- 모든 도구는 `actor_id`(위키 소유자, 로그인 id)를 받습니다. 호스트가 준 값을 그대로 쓰고, 비어 있을 때만 `KNOWLEDGE_WIKI_DEFAULT_ACTOR_ID`로 채웁니다.
- 동작 모드는 우선순위가 있습니다.

| 순서 | 모드 | 조건 | 동작 |
|------|------|------|------|
| 1 | **S3** | `S3_BUCKET` 설정 | `{user}/documents/knowledge-wiki/`를 캐시로 pull한 뒤 `wiki_query` 실행 (AgentCore 기본) |
| 2 | HTTP | `KNOWLEDGE_WIKI_API_URL` | host `/api/knowledge-wiki/*` 호출 (사실상 Distill용) |
| 3 | 파일시스템 | 둘 다 없음 | `{SESSION_STORAGE_DIR}/{user}/documents/knowledge-wiki/` 직접 읽기 |

AgentCore Runtime의 MCP는 **S3만 읽으므로 공개 FastAPI가 필요 없습니다.** 대신 Distill·Sync가 끝날 때마다 S3로 publish돼 있어야 최신 위키가 보입니다.

등록: `application/mcp.list`, `runtime_agent/langgraph/mcp.list`, `mcp_config.py`의 `"knowledge-wiki"`. URL은 `knowledge_wiki_mcp_url` → `knowledge_wiki_mcp_runtime_arn` → 이름 검색(`knowledge_wiki`) 순으로 찾고, 로컬은 `KNOWLEDGE_WIKI_LOCAL=1`(`:8011`)입니다.

---

## API

[`application/api/routes_knowledge_wiki.py`](application/api/routes_knowledge_wiki.py) · prefix `/api/knowledge-wiki`

| API | 역할 |
|-----|------|
| `GET/PUT /config` | Foundation Model Parser·병렬 처리 설정 |
| `GET /status` · `POST /sync` | 변환 상태 · 변환 시작 |
| `GET /list` | 등록 문서 목록 (`doc_count` 포함) |
| `POST /upload?parse=1` | 업로드 (`parse=0`이면 업로드만) |
| `DELETE /{filename}` | 문서 삭제 |
| `GET /{filename}/pdf` | 원본 열기·다운로드 |
| `GET /{filename}/markdown` | 변환 markdown 뷰어 (`download=1`이면 파일) |
| `POST /distill` · `GET /distill/status` | Distill 시작 · 진행 상태 |
| `GET /wiki/tree`·`list`·`read`·`search`·`grep`·`graph`·`health` | 위키 조회 |

- 업로드는 파일당 80MB까지이고, 허용 확장자는 `pdf, md, markdown, txt, text, rst, docx, pptx, csv, json, html, htm`입니다. 그 밖의 확장자는 400입니다.
- 한글 파일명은 브라우저가 보낸 `original_filename`을 우선 쓰고, NFC로 정규화합니다.
- 같은 사용자의 Distill은 한 번에 하나만 돕니다. 이미 실행 중이면 현재 상태를 돌려줍니다.

---

## 현재 구현

### 구성

| 구성요소 | 위치 | 역할 |
|----------|------|------|
| kit | [`knowledge_wiki/`](knowledge_wiki/) | 저장 레이아웃, OCR, Sync, Distill, 조회 (`application`에 의존하지 않음) |
| host 어댑터 | [`application/services/knowledge_wiki_host.py`](application/services/knowledge_wiki_host.py) | kit에 agentic-work 저장소·설정·Bedrock·뷰어를 주입하고 Distill job을 관리 |
| HTTP API | [`application/api/routes_knowledge_wiki.py`](application/api/routes_knowledge_wiki.py) | `/api/knowledge-wiki/*` ([`server.py`](application/server.py)에 등록) |
| MCP | [`MCP/knowledge-wiki/`](MCP/knowledge-wiki/) | 조회 도구, MCP App 뷰어, 스킬, installer/uninstaller |
| MCP 연결 | [`runtime_agent/langgraph/mcp_config.py`](runtime_agent/langgraph/mcp_config.py) | `knowledge-wiki` 케이스, URL 탐색, SigV4 설정 |

### kit 구조

| 파일 | 역할 |
|------|------|
| `backend.py` | host가 주입하는 `StorageBackend` 계약 (`CallableBackend`) |
| `paths.py` | `{user}/documents/knowledge-wiki/` 레이아웃, S3 키 |
| `service.py` | 업로드, 변환 Sync, 목록, 삭제, 설정 |
| `pdf2text.py` | PDF OCR (Foundation Model Parser) |
| `distill.py` + `prompts/` | 네 단계 증류와 프롬프트 |
| `wiki_fs.py` · `wiki_query.py` | 위키 파일 입출력(락·검증) · 조회 |
| `s3_sync.py` | S3 publish / pull |

kit는 저장소·S3·모델을 직접 알지 못하고, host가 `configure(CallableBackend(...))`로 한 번 주입합니다. 다른 프로젝트에서도 `knowledge_wiki/` 폴더만 복사해 같은 방식으로 쓸 수 있습니다.

### agentic-work에서 맞춘 것

| 항목 | 값 |
|------|-----|
| 저장소 | `utils.s3_bucket` = `storage-for-agentic-work-<account>-<region>` |
| 세션 경로 | `utils.SESSION_STORAGE_DIR/{user}/documents/knowledge-wiki/` |
| 사용자 세그먼트 | `utils.sanitize_user_path_segment` |
| 공유 URL | `utils.sharing_url` (S3 키 → HTTPS 링크) |
| 모델 | `application.info.get_model_info` (기본 `Claude 5.0 Sonnet`) |
| markdown 뷰어 | `application.viewer_html.build_markdown_viewer_page` |
| MCP 이름·런타임 | `knowledge-wiki`, 런타임·ECR `knowledge_wiki`, 설정 키 `knowledge_wiki_mcp_*` |

### 검증한 것 / 하지 않은 것

- 서버가 정상 import되고 `/api/knowledge-wiki/*` 라우트 17개가 등록됩니다.
- agentic-work 설정으로 어댑터를 구성해, 업로드 → 목록 → 위키 트리 호출이 오류 없이 동작합니다. S3 키는 `{user}/documents/knowledge-wiki/docs/…`로 나옵니다.
- 모든 `.py`가 컴파일됩니다.
- **하지 않은 것**: 실제 S3 업로드, OCR 변환, Distill 실행, MCP 배포(`installer.py`), 웹 UI 확인.

---

## LLM Wiki · Documents와의 차이

agentic-work에는 문서를 다루는 기능이 여러 개 있습니다.

| | **Knowledge Wiki** (이 문서) | **LLM Wiki** | **Documents** (기존) |
|---|---|---|---|
| 목적 | 문서를 정리된 위키 페이지로 증류 | 문서를 지식 그래프로 | 문서를 KB용 markdown으로 변환 |
| 결과물 | markdown 페이지 (entities/relations/…) | 노드·엣지 그래프 (`graph.json`) | `markdown/{stem}.md` + metadata |
| 만드는 방식 | extract → resolve → analyze → organize | graphify 추출 + 클러스터링 | OCR/파싱 (증류 없음) |
| 읽는 방식 | `_index.md`에서 시작해 페이지를 읽고 출처 인용 | 질문으로 그래프 순회 → 원문 발췌 | Bedrock KB 검색 (aws-context) |
| 저장 위치 | `{user}/documents/knowledge-wiki/` | `{user}/documents/llm-wiki/` | `{user}/documents/` |
| API | `/api/knowledge-wiki/*` | `/api/wiki/*` | `/api/documents/*` |
| Agent MCP | `knowledge-wiki` | `wiki` | `aws-context` |
| 소스 | `knowledge_wiki/`, `MCP/knowledge-wiki/` | `llm-wiki/` | `documents/`, `application/services/documents_service.py` |

Knowledge Wiki의 변환 단계(OCR → markdown)는 Documents와 거의 같습니다. 차이는 그 다음입니다. Documents는 markdown을 KB에 넣어 검색하게 하고, Knowledge Wiki는 markdown을 증류해 **위키 자체를 지식 소스로** 삼습니다. 세 기능은 폴더가 달라 서로 덮어쓰지 않습니다.

---

## 설치와 실행

```bash
cd agentic-work

# 1. 앱 서버 (라우터가 server.py에 등록돼 있음 — 코드 변경 후에는 재시작)
./run_local.sh

# 2. MCP 로컬 실행 (선택)
cd MCP/knowledge-wiki
export SESSION_STORAGE_DIR=../../application/.session_storage
export PORT=8011
python mcp_server_knowledge_wiki.py
#   config: knowledge_wiki_local=true 또는 KNOWLEDGE_WIKI_LOCAL=1

# 3. AgentCore Runtime 배포
cd MCP/knowledge-wiki && python3 installer.py
#   제거: python3 uninstaller.py --yes
```

- MCP installer는 IAM 역할 → ECR(Docker) → AgentCore Runtime 순으로 만들고, 이미지에 루트의 `knowledge_wiki/`를 함께 넣습니다. Runtime 역할에는 S3 버킷 읽기 권한이 붙습니다.
- 설정은 `MCP/knowledge-wiki/config.json`(`s3_bucket`, `region`, `sharing_url`, `knowledge_wiki_api_url`)에 있고, 배포 후 `knowledge_wiki_mcp_*` 키가 상위 설정에 동기화됩니다.

---

## 제약과 주의

- **Distill은 자동이 아닙니다.** 변환 후 직접 실행해야 위키 페이지가 생깁니다. 실행하지 않으면 MCP에는 변환된 문서 markdown만 보입니다.
- **Distill은 증분이 아닙니다.** `filenames`로 범위를 좁혀도 파이프라인은 전체를 다시 훑습니다. 문서가 많으면 시간과 모델 비용이 커집니다.
- **위키 품질은 모델에 달려 있습니다.** 기본은 `Claude 5.0 Sonnet`이고, 바꾸려면 `KNOWLEDGE_WIKI_DISTILL_MODEL`을 설정합니다.
- **Runtime은 S3 사본을 읽습니다.** Distill·Sync 직후 publish가 끝나기 전에는 이전 위키가 보일 수 있고, MCP 캐시 TTL은 30초입니다.
- **웹 UI는 Distill과 Graph만 있습니다.** Settings → Wiki → Knowledge Wiki → Distill(Documents markdown → 증류 진행 모달), Graph(wikilink 그래프 모달)입니다. 목록·등록·변환 Sync 같은 나머지는 API와 MCP로만 씁니다.
- **Documents OCR이 먼저 끝나 있어야 합니다.** `documents/markdown/`에 `.md`가 없으면 Distill은 "증류할 markdown이 없습니다" 오류로 끝납니다.
- **증류는 증분이 아닙니다.** 실행할 때마다 전체 소스를 다시 처리합니다. 문서가 많으면 LLM 호출이 그만큼 늘어납니다.
- **기본 actor_id**는 원본의 `kyopark2014@gmail.com`이 그대로 남아 있습니다. 호스트가 로그인 id를 넘기지 않으면 이 사용자의 위키를 읽습니다.

## Distill 입력은 복사하지 않습니다

Distill은 `documents/markdown/*.md`와 `documents/vault/**/*.md`를 **원래 위치에서 그대로** 읽습니다. 예전처럼 `knowledge-wiki/sources/`로 사본을 만들지 않으므로 같은 내용이 두 벌 생기지 않고, 지워진 문서의 사본을 정리하는 코드도 없습니다. 위키 페이지의 `[source: <doc> | …]`에는 파일 이름이 적히고, vault 문서는 `vault/<상대경로>`로 구분합니다. 이전 실행이 남긴 `sources/` 폴더는 다음 Distill 때 삭제됩니다.
