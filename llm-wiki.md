# agentic-work — LLM Wiki

사용자가 **Documents에 올린 문서**(OCR로 변환된 markdown)를 **LLM으로 읽어 지식 그래프**로 만들고, 그래프 화면과 검색, Agent 도구(`recall_wiki`)로 쓰는 기능입니다.
소스는 [`llm-wiki/`](llm-wiki/) 폴더에 있고, 독립 저장소 [`llm-wiki`](https://github.com/kyopark2014/llm-wiki)와 같은 Wiki 그래프 기능을 agentic-work에 맞게 옮긴 것입니다.

> **knowledge-wiki와 다른 기능입니다.** `knowledge_wiki/`(증류형 markdown wiki)와 `MCP/knowledge-wiki/`는 문서를 사람이 읽는 markdown 페이지로 정리하고, LLM Wiki는 문서를 노드·엣지 **그래프**로 만듭니다. 두 기능은 저장 위치도 코드도 따로입니다. 비교는 [knowledge-wiki와의 차이](#knowledge-wiki와의-차이)를 보세요.

## 목차

- [LLM Wiki란](#llm-wiki란)
- [전체 동작](#전체-동작)
- [Sync 파이프라인](#sync-파이프라인) · [Sync 동작](#sync-동작-settings--wiki--llm-wiki--sync)
- [저장 구조](#저장-구조)
- [화면과 검색](#화면과-검색)
- [Agent 연동 (MCP `llm-wiki`)](#agent-연동-mcp-llm-wiki)
- [API](#api)
- [현재 구현](#현재-구현)
- [Conversation Map · knowledge-wiki와의 차이](#conversation-map--knowledge-wiki와의-차이)
- [제약과 주의](#제약과-주의)

---

## LLM Wiki란

문서가 많아지면 키워드 검색만으로는 "이 문서와 저 문서가 어떻게 이어지는가"를 알기 어렵습니다. LLM Wiki는 이 문제를 이렇게 풉니다.

1. Settings → **Documents**에 문서를 올리면 OCR로 markdown(`documents/markdown/`)이 만들어집니다. **Note Sync**로 ob-note vault를 `documents/vault/`에 미러할 수도 있습니다. LLM Wiki는 이 markdown들을 입력으로 씁니다.
2. **Sync**를 누르면 LLM이 문서에서 개념(엔티티)과 관계를 뽑고, 코드는 AST로 구조를 뽑아 하나의 **그래프**로 합칩니다.
3. 그래프를 클러스터링해 **시각화 HTML**을 만들고, 질문하면 **그래프를 따라가며 관련 원문 발췌**를 돌려줍니다.
4. 채팅에서 MCP `llm-wiki`를 켜면 Agent가 같은 검색(`recall_wiki`)을 Runtime MCP 도구로 호출합니다.

핵심은 **문서 → 그래프 → 질문 시 순회**입니다. 답을 미리 써 두지 않고, 질문이 올 때마다 그래프로 시작 노드를 찾고 원문을 읽어 옵니다. 사용자마다 그래프를 따로 만들고, 채팅 기록으로 만드는 Conversation Map과도 분리됩니다.

---

## 전체 동작

```mermaid
flowchart TB
  subgraph IN["1. 문서 모으기 (Settings → Documents)"]
    UP["파일 업로드"]
    OCR["Documents Sync<br/>OCR → markdown"]
  end

  MD[("{user}/documents/markdown/*.md")]

  subgraph DISTILL["2. Sync (Settings → Wiki → LLM Wiki → Sync)"]
    JOB["wiki_jobs.py<br/>백그라운드 서브프로세스"]
    PIPE["sync_wiki.py<br/>detect → 시맨틱 → build"]
  end

  OUT[("{user}/documents/llm-wiki/graphify-out/<br/>graph.json · app-graph.html<br/>GRAPH_REPORT.md")]
  EMB["노드 임베딩<br/>(hybrid 검색 켠 경우)"]
  S3[("S3 미러<br/>{user}/documents/llm-wiki/")]

  subgraph USE["3. 쓰기"]
    VIEW["Wiki Graph 화면<br/>GET /api/wiki/graph"]
    QUERY["문서 검색<br/>POST /api/wiki/query"]
    MCP["Agent 도구<br/>recall_wiki (llm-wiki Runtime MCP)"]
  end

  UP --> OCR --> MD
  MD --> JOB --> PIPE --> OUT
  OUT --> EMB --> S3
  OUT --> VIEW
  OUT --> QUERY
  S3 --> MCP
  MD -.발췌 원문.-> MCP
  QUERY -.같은 로직.-> MCP
```

### 단계별 설명

| 단계 | 사용자가 하는 일 | 서버가 하는 일 |
|------|------------------|----------------|
| 1. 모으기 | Settings → Documents에 업로드하고 Documents **Sync**(OCR) 실행. vault 노트는 **Note Sync** | OCR → `documents/markdown/`. Note Sync → ob-note vault를 `documents/vault/`로 미러(삭제·이동은 prune). |
| 2. Sync | **Sync** 클릭 (**Rebuild**면 전체 재추출) | `ensure_wiki_sync`가 job을 만들고 `sync_wiki.py`를 **분리된 서브프로세스**로 실행합니다. 모달을 닫거나 탭을 닫아도 계속 돌고, 진행 상태는 디스크에 저장됩니다. |
| 3. 후처리 | 없음 | 임베딩 생성(켠 경우) → `{user}/documents/llm-wiki/` 전체를 S3로 미러. |
| 4. 보기·검색 | **Graph** 열기, 검색어 입력 | `app-graph.html`을 보여 주고, 검색은 `graph.json`을 순회해 발췌를 돌려줍니다. |
| 5. Agent | MCP에서 `llm-wiki` 켜기 | Agent가 `recall_wiki(question, actor_id)`를 호출하면 llm-wiki Runtime MCP가 S3 미러를 pull해 같은 검색을 실행합니다. |

---

## Sync 파이프라인

[`llm-wiki/sync_wiki.py`](llm-wiki/sync_wiki.py)의 `run_sync`가 순서대로 실행합니다. Cursor `/graphify` 스킬 없이 이 코드만으로 동작하며, 시맨틱 추출은 LiteLLM/Bedrock을 직접 호출합니다.

```text
입력 결정 (documents/markdown + documents/vault + llm-wiki/notes, 없으면 "문서 없음"으로 종료)
  → detect            파일을 코드/문서/PDF 등으로 분류. 증분이면 이전 manifest와 비교해 바뀐 파일만
  → 문서 준비          .md를 청크로 나눠 staging (graphify-out/converted/). PDF 변환은 이미 Documents가 끝냈으므로 하지 않습니다
  → 시맨틱 추출        markdown 청크마다 LLM이 엔티티·관계를 JSON으로 추출 (청크 병렬 가능)
  → merge             AST 결과 + 시맨틱 결과를 하나로 합침
  → build + cluster   그래프 생성, 커뮤니티로 클러스터링, god node·의외의 연결·추천 질문 분석
  → export            graph.json · GRAPH_REPORT.md · app-graph.html
  → 후처리            노드 임베딩, S3 미러 (wiki_jobs.py)
```

- **증분 Sync이 기본입니다.** 바뀐 파일이 없으면 `No files changed since last run`으로 끝나 상태가 `unchanged`가 됩니다. `full`을 주면 전체를 다시 추출합니다.
- **변경 판정은 내용 hash(sha256)입니다.** 같은 문서를 다시 올리거나 OCR을 다시 해도 내용이 같으면 `unchanged`입니다. 내용이 바뀐 파일은 이전 노드를 지우고 새로 추출한 결과로 교체합니다(`content_hashes.json`).
- **추출에 실패한 파일은 다음 Sync에서 다시 시도합니다.** 노드를 하나도 못 만든 파일은 manifest·hash에 기록하지 않습니다. 모든 파일이 실패하면 Sync가 `error`로 끝납니다. LLM이 빈 응답이나 끊긴 JSON을 돌려주면 자동으로 재시도합니다(`GRAPHIFY_LLM_JSON_RETRIES`, 기본 3회).
- **Documents에서 문서를 지워도** 증분 Sync로는 그래프에서 사라지지 않을 수 있습니다. 그때는 **Rebuild**를 쓰세요.
- **모델**은 UI에서 고른 이름이 vision(PDF→이미지→LLM)과 시맨틱 추출에 모두 쓰입니다.
- OCR·Foundation Model Parser 설정은 Documents 쪽 설정을 따릅니다. LLM Wiki에는 별도 설정이 없습니다.

### Sync 상태

`idle → queued → running → ready | unchanged | error` 순으로 바뀝니다. 상태는 메모리와 `.wiki_sync_status.json`에 같이 저장해서 서버가 재시작돼도 이어서 볼 수 있습니다. 진행률은 서브프로세스의 출력 줄(`[wiki sync] …`, 페이지·파일 진행)을 읽어 UI에 보여 줍니다. 서브프로세스가 죽었는데 상태가 `running`이면 pid를 확인해 정리합니다.

### Sync 동작 (Settings → Wiki → LLM Wiki → Sync)

Documents의 OCR markdown을 읽어 지식 그래프를 만들고 S3로 미러링하는 백그라운드 작업입니다.

1. **시작** — Sync를 누르면 `POST /api/wiki/sync`가 호출됩니다. 화면에서 고른 모델 이름도 함께 보냅니다. **Rebuild**는 같은 API를 `full=true`로 호출합니다.
2. **job 생성** — `wiki_jobs.py`가 job을 만들고 `sync_wiki.py`를 별도 서브프로세스로 실행합니다. 모달이나 탭을 닫아도 계속 돌고, 진행 상태는 `.wiki_sync_status.json`에 저장됩니다.
3. **입력 결정** — `{user}/documents/markdown/*.md`, Note Sync 미러 `{user}/documents/vault/**/*.md`, `llm-wiki/notes/*.md`를 읽습니다. 모두 없으면 "Sync할 문서가 없습니다…"로 `empty` 종료.
4. **변경 감지** — 기본은 증분입니다. 이전 `manifest.json`과 비교해 바뀐 파일만 다시 추출하고, 바뀐 게 없으면 `unchanged`로 끝납니다. Rebuild는 전부 다시 추출합니다.
5. **준비** — markdown을 청크로 나눠 `graphify-out/converted/`에 둡니다.
6. **시맨틱 추출** — 청크마다 LLM이 엔티티와 관계를 JSON으로 뽑습니다. 청크는 병렬로 처리하고, 모델은 화면에서 고른 것을 씁니다.
7. **그래프 생성** — 추출 결과를 합친 뒤 그래프를 만들고 커뮤니티로 클러스터링합니다.
8. **산출물 쓰기** — `{user}/documents/llm-wiki/graphify-out/`에 `graph.json`, `GRAPH_REPORT.md`, `app-graph.html`을 씁니다.
9. **후처리** — hybrid 검색이 켜져 있으면 노드 임베딩을 만들고, `{user}/documents/llm-wiki/` 전체를 S3로 미러링합니다. `recall_wiki` Runtime MCP는 이 사본을 읽습니다. 공유 S3 Files 마운트 위에서는 미러링을 건너뜁니다.

상태는 `queued → running → ready | unchanged | empty | error` 순으로 바뀝니다.

**하지 않는 일**

- OCR을 하지 않습니다. 먼저 Documents Sync로 `documents/markdown/`을 만들어 두어야 합니다.
- Documents에서 지운 문서는 증분 Sync로는 그래프에서 사라지지 않을 수 있어, 그때는 Rebuild가 필요합니다.

**실행해 본 결과** (격리한 테스트 서버, 사용자 `uitest`, markdown 1개)

| 경우 | 결과 |
|------|------|
| 첫 Sync | 청크 1개를 추출해 2노드·1엣지·커뮤니티 1개 그래프가 `documents/llm-wiki/graphify-out/`에 생성됨 (`ready`) |
| 같은 문서로 다시 Sync | `unchanged`로 종료 |
| markdown이 없는 사용자 | `empty`와 "Sync할 문서가 없습니다" 안내 |
| 생성된 그래프 검색 (`POST /api/wiki/query`) | 원문 발췌 반환 |

이 실행에서는 S3 미러링을 확인하지 못했습니다(로컬 테스트라 미러 대상 버킷을 쓰지 않음).

---

## 저장 구조

```text
.session_storage/{user}/documents/
├── docs/  markdown/  json/        # Documents (읽기만 함)
└── llm-wiki/                      # LLM Wiki가 만든 것만 여기에 둡니다
    └── graphify-out/
        ├── graph.json             # 그래프 본체 (검색의 기준)
        ├── app-graph.html         # 앱에서 여는 시각화 (패턴별로 재생성)
        ├── GRAPH_REPORT.md        # 분석 리포트
        ├── converted/             # 청크로 나눈 markdown staging
        ├── .wiki_graph_pattern    # 선택한 시각화 패턴
        └── .wiki_sync_status.json # Sync 상태
```

| 위치 | 용도 |
|------|------|
| `{user}/documents/markdown/*.md` (S3·로컬) | **입력**. Documents가 만든 OCR markdown입니다. `*.md.metadata.json` 사이드카는 graphify 입력 형식이 아니라서 무시됩니다. |
| `{user}/documents/llm-wiki/` (S3) | Sync 후 미러. AgentCore Runtime의 `recall_wiki`가 읽습니다. 공유 S3 Files 마운트 위에서는 중복이라 건너뜁니다. |

`documents/llm-wiki/`는 Bedrock KB 데이터 소스 prefix(`documents/markdown/`) 밖이라 KB 인덱싱에 섞이지 않습니다. 예전 위치 `{user}/wiki/`는 더 이상 쓰지 않고 자동 이전도 하지 않습니다. Sync을 다시 실행해 새 위치에 만드세요.

사용자 구분은 로그인 사용자 id(`sanitize_user_path_segment`)로 하므로 다른 사용자의 그래프는 열리지 않습니다.

---

## 화면과 검색

### Wiki Graph 화면

`GET /api/wiki/graph`가 `app-graph.html`을 인라인으로 돌려줍니다. 세 가지 패턴을 고를 수 있습니다.

| 패턴 | 성격 |
|------|------|
| Force Atlas | 힘 기반 배치 |
| Neo4j Explore | 탐색형 |
| Holistic View | 전체 조망 |

패턴을 바꾸면(`PATCH /api/wiki/pattern`) **재추출 없이 HTML만** 다시 만듭니다. `graph.json`이 HTML보다 새롭거나 검색 UI 마커가 없으면 열 때 자동으로 다시 렌더합니다. 그래프가 없으면 "Sync 먼저" 안내 페이지(404)가 나옵니다.

### 검색 (`POST /api/wiki/query`)

화면의 `Search entities…`와 Agent 도구가 같은 코드([`graph_query.py`](application/graph_query.py)의 `query_user_graph`)를 씁니다.

1. **시작 노드 찾기** — 질문과 노드 label·본문을 lexical로 매칭합니다. hybrid 검색을 켜면 Titan 임베딩 유사도를 합칩니다.
2. **순회** — BFS(깊이 3) 또는 DFS(깊이 6)로 이웃 노드를 따라가며, `budget`을 넘으면 자릅니다.
3. **발췌** — 방문한 노드의 원본 파일에서 관련 문단을 뽑습니다. 원본이 binary면 `graphify-out/converted/{stem}*.md`를 대신 읽습니다.
4. **허용 경로 제한** — 발췌는 사용자의 `documents/llm-wiki/`, `documents/markdown/`, `documents/vault/` 안의 파일만 읽습니다.

---

## Agent 연동 (MCP `llm-wiki`)

채팅에서 Wiki를 쓰려면 Settings → **MCP**에서 **`llm-wiki`** 를 켭니다. 선택하면 AgentCore Runtime에 배포된 **`llm-wiki` MCP**(`MCP/llm-wiki/`)가 연결됩니다. 예전처럼 Agent 컨테이너 안에서 stdio 프로세스로 띄우지 않고, [`knowledge-wiki`](knowledge-wiki.md)·`aws-context`와 같은 **정식 Runtime MCP**(Streamable HTTP + SigV4)입니다.

| 항목 | 내용 |
|------|------|
| 도구 | `recall_wiki(question, actor_id, mode="bfs", budget=2000)` |
| 대상 | `{user}/documents/llm-wiki/graphify-out/graph.json` (S3 미러) |
| 반환 | 성공 시 `{"text": [{type: "excerpt", source, text, related_topics}…]}`, 발췌는 최대 12개 |
| 사용자 식별 | `actor_id`(로그인 id)를 인자로 받습니다. `chat.py`가 시스템 프롬프트에 사용자 id를 넣어 Agent가 그대로 넘기게 합니다. 기본값은 없고, 비우면 오류입니다. |
| 구현 | [`MCP/llm-wiki/`](MCP/llm-wiki/) — `mcp_server_llm_wiki.py`(서버), `llm_wiki_client.py`(S3 pull + 검색), `graph_query.py`(순회), `graph_embeddings.py`(질문 임베딩) |
| 스킬 | `skill://my-llm-wiki/SKILL.md` (Skills over MCP) |
| 등록 | `application/mcp.list`, `runtime_agent/langgraph/mcp.list`, `mcp_config.py`(`wiki`/`llm-wiki` → `get_llm_wiki_mcp_url`) |

### Runtime에서의 동작

```text
recall_wiki(question, actor_id)
  → .wiki_sync_status.json 확인 (S3, 매 호출)      Sync 진행 중이면 "완료 후 다시" 안내
  → s3://{bucket}/{user}/documents/ 에서 pull         llm-wiki/graphify-out/(graph.json · node_embeddings.json · converted/) + markdown/*.md
  → query_user_graph (BFS/DFS + excerpt)            POST /api/wiki/query 와 같은 코드
  → {"text": [excerpt…]}
```

- **pull 범위**: `documents/llm-wiki/graphify-out/`(그래프, 임베딩, converted)와 `documents/markdown/`의 `.md`(5MB 이하, 발췌 원문)만 받습니다. `app-graph.html`, `cache/`, `docs/`의 PDF·이미지 원본, `json/`은 받지 않습니다.
- **캐시**: 같은 사용자는 30초 안에 다시 pull하지 않고, 바뀐 파일만 받습니다. 상태 파일은 캐시와 상관없이 매번 확인합니다.
- **hybrid 검색**: Sync 때 만든 `node_embeddings.json`을 읽고, **질문만** Bedrock Titan으로 임베딩합니다(Runtime 역할에 `bedrock:InvokeModel` 권한). 인덱스가 없거나 실패해도 lexical 검색은 그대로 동작합니다. `hybrid_graph_search`는 `MCP/llm-wiki/config.json`에 있습니다.
- Sync이 끝나기 전에는 검색되지 않으므로, Sync 직후 S3 미러가 끝나야 최신 그래프가 보입니다.

### 배포

```bash
cd MCP/llm-wiki && python3 installer.py        # IAM 역할 → ECR(Docker) → AgentCore Runtime
cd MCP/llm-wiki && python3 uninstaller.py --yes
```

설치하면 `llm_wiki_mcp_*` 키가 `application/config.json`에 동기화되고, Agent Runtime(`runtime_agent/langgraph/installer.py`)이 `llm_wiki` 런타임을 찾아 호출 권한과 URL을 연결합니다. 로컬 개발은 `PORT=8012 python mcp_server_llm_wiki.py` 후 `LLM_WIKI_LOCAL=1`입니다.

---

## API

[`llm-wiki/routes_wiki.py`](llm-wiki/routes_wiki.py) · prefix `/api/wiki`

| API | 역할 |
|-----|------|
| `GET /status` | Sync 상태, 입력·출력 폴더, 패턴 |
| `POST /sync?full=&model=` | 백그라운드 Sync enqueue (경로 이름은 호환을 위해 `sync` 유지, UI에서는 Sync/Rebuild) |
| `GET /graph` | Wiki Graph HTML |
| `POST /query` | 그래프 순회 문서검색 |
| `PATCH /pattern` | 시각화 패턴 변경 (HTML만 재생성) |

문서 업로드·URL·Sources 폴더 API(`/sources`, `/browse`, `/urls`, `/raw*`)는 Configure와 함께 제거했습니다. 문서는 Documents(`/api/documents`)로만 올립니다.

---

## 현재 구현

### 소스 위치

원래 `application/`과 `graph/`에 흩어져 있던 Wiki 소스를 `llm-wiki/`로 모아, 다른 wiki와 코드가 섞이지 않게 했습니다.

| 파일 | 역할 | 원래 위치 |
|------|------|-----------|
| [`llm-wiki/routes_wiki.py`](llm-wiki/routes_wiki.py) | `/api/wiki/*` FastAPI 라우터 | `application/api/` |
| [`llm-wiki/wiki_jobs.py`](llm-wiki/wiki_jobs.py) | Sync job 관리, 상태 저장, 후처리 | `application/` |
| [`llm-wiki/sync_wiki.py`](llm-wiki/sync_wiki.py) | detect → 시맨틱 → build 파이프라인 (Sync) | `graph/` |
| [`application/llm_wiki_loader.py`](application/llm_wiki_loader.py) | 하이픈 폴더를 `llm_wiki` 패키지로 로드 | (신규) |
| [`MCP/llm-wiki/`](MCP/llm-wiki/) | `recall_wiki` Runtime MCP (S3 pull + 그래프 검색) | `runtime_agent/langgraph/mcp_wiki.py` · `mcp_server_wiki.py` (stdio, 삭제) |

[`server.py`](application/server.py)는 로더로 `llm_wiki`를 불러온 뒤 `llm_wiki.routes_wiki`의 라우터를 등록합니다. 폴더명이 `llm-wiki`라서 일반 import가 안 되기 때문입니다. 이때 바꾼 내용은 import 경로, `_SYNC_SCRIPT`(`llm-wiki/sync_wiki.py`), 서브프로세스 `cwd`(저장소 루트), `_GRAPH_DIR`(`graph/`)입니다. 동작은 그대로입니다.

### 옮기지 않은 것

| 대상 | 이유 |
|------|------|
| `graph/lib/`, `graph/pdf2text.py` | Conversation Map(채팅 그래프)도 함께 쓰는 공용 라이브러리입니다. |
| `application/graph_query.py`, `graph_embeddings.py` | Conversation Map과 공유합니다. (MCP는 `MCP/llm-wiki/`에 자체 사본을 둡니다.) |
| `application/utils.py`의 `wiki_*` 함수 | 경로·S3 미러 헬퍼가 `utils`에 있습니다. (`get_user_wiki_dir`이 `documents/llm-wiki`를 가리킵니다.) |

### 바뀐 것 (Documents 연동)

| 항목 | 이전 | 현재 |
|------|------|------|
| 입력 | `{user}/wiki/raw/` + Sources 폴더(최대 3) + URL | `{user}/documents/markdown/*.md` (Documents OCR 결과) |
| 작업 폴더·출력 | `{user}/wiki/` | `{user}/documents/llm-wiki/` |
| S3 미러 | `{user}/wiki/` | `{user}/documents/llm-wiki/` (+ 발췌용으로 `documents/markdown/`을 읽음) |
| 메뉴 | Settings → Wiki → Sync · Rebuild · Graph · Configure | Settings → Wiki → **LLM Wiki** → **Sync** · Rebuild · Graph |
| 제거 | | Configure 모달, `/api/wiki/{sources,browse,urls,raw*}`, 채팅의 "Upload to Wiki", `wiki_sources.json` |

유지된 것: API 경로 `/api/wiki/{status,sync,graph,query,pattern}`, UI에서 고르는 MCP 이름 `llm-wiki`(구 alias `wiki`도 인식). 기존 `{user}/wiki/` 데이터는 이전하지 않으므로 Sync을 다시 실행해야 합니다.

### 검증한 것

- 서버가 정상 import되고 `/api/wiki/*` 라우트 11개가 등록되는 것을 확인했습니다.
- `llm-wiki/sync_wiki.py --help`가 새 위치에서 실행됩니다.
- 모든 `llm-wiki/*.py`가 컴파일됩니다.
- 격리한 테스트 서버에서 Sync를 실제로 실행해 그래프 생성, 재실행(`unchanged`), 문서 없음(`empty`), 그래프 화면, `/api/wiki/query` 발췌를 확인했습니다. 결과는 [Sync 동작](#sync-동작-settings--wiki--llm-wiki--sync)에 있습니다.
- MCP 클라이언트는 가짜 S3로 `documents/llm-wiki/`와 `documents/markdown/` pull 후 `recall`이 발췌를 돌려주는 것까지 확인했습니다.
- **실제 S3 미러링과 배포된 Runtime MCP 검색은 확인하지 않았습니다.** (`llm-wiki` MCP 미배포)

---

## Conversation Map · knowledge-wiki와의 차이

agentic-work에는 "그래프/위키" 계열 기능이 세 개 있습니다.

| | **LLM Wiki** (이 문서) | **Conversation Map** | **knowledge-wiki** |
|---|---|---|---|
| 입력 | Documents의 OCR markdown | 채팅 기록(`tasks.db`) | 업로드한 문서 |
| 결과물 | 노드·엣지 그래프 | 채팅 지식 그래프 | markdown 페이지 (entities/relations/sources…) |
| 만드는 방식 | graphify 추출 + 클러스터링 | graph 파이프라인 | extract → resolve → analyze → organize 증류 |
| 저장 위치 | `{user}/documents/llm-wiki/` | `{user}/graph/` | `{user}/documents/knowledge-wiki/{docs,wiki,json}/` |
| 갱신 | Settings → **Wiki → LLM Wiki** → Sync | Settings → **Conversation Map** → Sync | Settings → **Wiki → Knowledge Wiki** → Distill |
| API | `/api/wiki/*` | `/api/graph/*` | `/api/knowledge-wiki/*` |
| Agent MCP | `llm-wiki` Runtime MCP → `recall_wiki` | `conversation-map` → `recall_conversation_map` | `knowledge-wiki` → `wiki_read`/`wiki_search`/`wiki_grep`/`wiki_distill` |
| 소스 폴더 | `llm-wiki/`, `MCP/llm-wiki/` | `graph/` | `knowledge_wiki/`, `MCP/knowledge-wiki/` |

LLM Wiki와 Conversation Map은 시각화(패턴 3종)와 검색 코드(`query_user_graph`)를 공유하지만, 데이터와 저장 위치가 완전히 분리돼 있습니다.

---

## 제약과 주의

- **Sync 전에는 검색이 안 됩니다.** `graph.json`이 없으면 query는 404, Graph 화면은 안내 페이지를 돌려줍니다.
- **Documents OCR이 먼저 끝나 있어야 합니다.** `documents/markdown/`에 `.md`가 없으면 Sync은 "문서 없음"으로 끝납니다. OCR을 자동으로 이어서 돌리지는 않습니다.
- **코드 폴더·URL은 입력으로 쓸 수 없습니다.** 필요하면 문서로 변환해 Documents에 올려야 합니다.
- **그래프 품질은 LLM 추출에 달려 있습니다.** 모델 선택이 결과에 영향을 주고, 같은 문서도 모델에 따라 노드가 달라질 수 있습니다.
- **Runtime 검색은 미러 사본을 읽습니다.** (`llm-wiki` MCP는 배포돼 있어야 합니다. 미배포면 `llm-wiki`를 켜도 연결되지 않고 건너뜁니다.) Sync 직후 미러가 끝나기 전에는 Runtime이 이전 그래프를 볼 수 있습니다.
- **S3 Files 마운트 위에서는 미러를 건너뜁니다.** 같은 버킷을 이미 공유하고 있기 때문입니다.

## 질문 답변을 wiki에 저장 (`save_to_wiki`)

`llm-wiki` MCP에는 `recall_wiki` 외에 `save_to_wiki(question, answer, sources, actor_id)`가 있습니다. 에이전트가 `recall_wiki` 근거로 의미 있는 답을 만들었을 때 **사용자 확인 없이 자동으로** 저장합니다.

- 저장 위치: `{user}/documents/llm-wiki/notes/{질문 hash}.md` (같은 질문은 덮어씁니다).
- 저장 조건(자동 승인 기준): 답변 200자 이상, 근거 `sources`가 있고, "찾지 못했다"류의 답이 아닐 것. 맞지 않으면 `skipped`와 이유를 돌려줍니다.
- 반영: 다음 Sync(증분)가 `notes/`를 추가 입력으로 읽고, 해당 노드에 `origin: synthesized`를 붙입니다. 답을 합성한 내용이므로 인용은 원문 `source`로 해야 합니다.
- Runtime 역할에 `notes/*` 경로 `s3:PutObject` 권한이 필요해 `MCP/llm-wiki/installer.py`를 다시 실행(재배포)해야 합니다.

## Sync 추출 실패 원인과 보정

- **증상**: Sync가 `chunk 1 failed: Expecting value … Extracted: 0 nodes`로 끝났습니다.
- **원인**: gateway Anthropic 경로가 큰 `max_tokens`에서 `Streaming is required` 오류를 냈고, 폴백한 Bedrock에서 모델이 가끔 빈 응답이나 끊긴 JSON을 돌려줬습니다. 그 chunk가 통째로 버려졌습니다.
- **보정**: `graph/lib/llm.py`가 스트리밍으로 호출하고, 잘못된 JSON이면 자동 재시도합니다. `graph/lib/semantic.py`는 모델이 한글 파일명을 한자 비슷한 글자로 바꿔 쓴 `source_file`을 실제 파일로 되돌립니다(같은 문서의 노드가 여러 파일로 쪼개지던 문제).

## 알려진 한계

- 배포된 `llm_wiki` Runtime에는 `save_to_wiki`가 재배포 전까지 없습니다.
- `recall_wiki` 발췌에 `notes/`의 합성 노트가 원문처럼 섞일 수 있습니다. 인용은 원문 `source`로 하세요.
