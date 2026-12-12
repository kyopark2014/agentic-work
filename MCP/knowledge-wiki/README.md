# knowledge-wiki MCP

Knowledge Wiki용 Streamable-HTTP MCP (Skills over MCP + MCP Apps).

## Tools

| Tool | Kind | Description |
|------|------|-------------|
| `wiki_health` | tool | storage health |
| `wiki_distill` | tool | extract→resolve→analyze→organize (needs host API) |
| `wiki_tree` / `wiki_list` / `wiki_read` / `wiki_search` / `wiki_grep` | tool | read-only (JSON text, no UI) |
| `wiki_graph` | app | wikilink graph + interactive viewer `ui://knowledge-wiki/viewer.html` |

Skill: `skill://my-knowledge-wiki/SKILL.md`

## Local run

```bash
cd MCP/knowledge-wiki
# optional: talk to FastAPI for distill
export KNOWLEDGE_WIKI_API_URL=http://127.0.0.1:8501
export SESSION_STORAGE_DIR=../../application/.session_storage
export PORT=8011
python mcp_server_knowledge_wiki.py
```

Host `application/config.json`:

```json
"knowledge_wiki_local": true,
"knowledge_wiki_mcp_url": "http://127.0.0.1:8011/mcp"
```

Then enable **knowledge-wiki** in the MCP settings panel.

## AgentCore Runtime deploy

```bash
# from knowledge-wiki root
python installer.py --knowledge-wiki-only

# or
cd MCP/knowledge-wiki && python installer.py
```

Uninstall:

```bash
python uninstaller.py --knowledge-wiki-only
# or
cd MCP/knowledge-wiki && python uninstaller.py --yes
```

Runtime env uses `KNOWLEDGE_WIKI_API_URL` from `application/config.json` key
`knowledge_wiki_api_url` (fallback: `sharing_url`). Set a **publicly reachable**
FastAPI base URL before deploy so distill/HTTP reads work from AgentCore.
Installer mirrors `knowledge_wiki_mcp_*` into `application/config.json`
and sets `knowledge_wiki_local: false`.

## Modes

1. **S3** (AgentCore): set `S3_BUCKET` → pull `{user}/documents/knowledge-wiki/` into a local cache, then `wiki_query`
2. **HTTP** (optional): `KNOWLEDGE_WIKI_API_URL` → host `/api/knowledge-wiki/*` (distill)
3. **Filesystem**: `{SESSION_STORAGE_DIR}/{user}/documents/knowledge-wiki/` when no S3 bucket

Local host distill/sync publishes the full tree to
`s3://{bucket}/{user}/documents/knowledge-wiki/`. Runtime MCP does **not** need a public FastAPI.

Default `actor_id` fallback: `kyopark2014@gmail.com` (pass login id such as `ksdyb`)

## wiki_graph

위키 페이지 사이의 `[[wikilink]]`를 노드와 엣지로 바꿔 보여주는 도구입니다. LLM이나 임베딩을 쓰지 않고 마크다운에서 링크를 정규식으로 추출하는 것이 전부이며, `wiki_graph`만 MCP App(`ui://knowledge-wiki/viewer.html`)에 연결되어 결과를 그래프로 그립니다.

![wiki_graph 결과 (sample-wiki)](docs/wiki-graph.png)

### 의미

- 위키는 엔티티끼리 `[[링크]]`로 서로를 가리키므로, 링크 구조는 곧 지식의 지도입니다.
- 서로 무관한 문서를 함께 증류하면 색이 다른 덩어리로 갈라집니다. 위 그림에서는 Entra ID/게이트웨이(파랑)와 삼성 보험(주황)이 분리됩니다.
- 큰 노드는 링크를 많이 받는 중심 개념입니다(`entra-id-setup-guide`, `samsung-internet-term-life-2301`).
- 진회색은 `_index`, `escalations` 같은 허브 문서로, 모든 도메인을 연결하지만 덩어리 구분에는 쓰이지 않습니다.
- 회색 점(연결 없음)은 어떤 엔티티와도 링크되지 않은 문서입니다. 증류 후 정리가 필요한 후보입니다.

질문 답변에는 `_index.md` → `wiki_read` 경로를 쓰고 `wiki_graph`는 호출하지 않습니다. 위키 구조를 사람이 훑어보고 점검하는 용도입니다.

### 동작

```
wiki_graph (wiki_apps.py)
  → wiki_client.call("graph", limit=200)
  → (S3 pull →) knowledge_wiki.wiki_query.graph()
  → CallToolResult(structured_content={ok, kind:"graph", nodes, edges})
  → 호스트가 ui/notifications/tool-result 로 viewer iframe에 전달
  → ui/dist/wiki-viewer.html 이 canvas에 force-directed 그래프로 렌더링
```

`graph()` ([wiki_query.py](../../knowledge_wiki/wiki_query.py))의 처리 순서:

1. 위키의 모든 `.md`를 순회합니다. `_schema.md`, `SKILL.md`, `sources/`는 제외합니다. 설명용 예시 링크(`[[slug]]`, `[[A]]` 등)가 노드로 잡히는 것을 막기 위해서입니다.
2. 노드 id는 파일명(slug)입니다. `entities/entra-id.md`와 `metrics/entra-id.md`처럼 slug가 같은 파일은 한 노드로 합치고 `paths`에 모두 기록합니다.
3. 본문의 `[[대상]]`(`[[a|별칭]]`은 `|` 앞부분)마다 엣지를 만듭니다. 자기 자신 링크, 중복 링크, 대상 페이지가 없는 링크는 버립니다.
4. 엣지가 `limit`(기본 200)개가 되면 멈춥니다.
5. 허브(`_index`, `escalations`)를 뺀 연결 요소를 계산해 `group`을 붙입니다. 엔티티 파일이 있는 노드를 먼저 시드로 삼으므로 덩어리 이름이 엔티티 이름이 됩니다. 혼자인 노드는 `group`이 빈 문자열입니다.

반환 형식:

```json
{
  "nodes": [
    {"id": "entra-id", "path": "entities/entra-id.md",
     "paths": ["entities/entra-id.md", "metrics/entra-id.md"],
     "name": "entra-id.md", "kind": "entity", "group": "llm-gateway-poc"}
  ],
  "edges": [
    {"from": "entra-id", "to": "app-roles", "from_path": "entities/entra-id.md"}
  ]
}
```

`kind`는 `entity`(entities/에 파일 있음), `hub`(`_index`, `escalations`), `document`(그 외) 중 하나입니다.

### viewer ([ui/dist/wiki-viewer.html](ui/dist/wiki-viewer.html))

- `message` 이벤트로 받은 `structuredContent`에서 `nodes`/`edges`를 읽습니다. 라이브러리 없이 canvas에 직접 그립니다.
- 노드 크기는 연결 수, 색은 `group`, 라벨은 연결 3개 이상이거나 선택된 노드에만 표시합니다.
- 노드를 끌어 움직이고, 클릭하면 이웃 노드만 강조되며 하단에 파일 경로와 들어오는/나가는 링크 수가 나옵니다.
- 노드가 없으면 Distill을 먼저 실행하라는 안내를 보여줍니다.

### 한계

- 관계 이름(`sells`, `governed_by` 등)은 엣지에 담기지 않습니다. 링크가 있다는 사실만 표현합니다. 관계의 의미는 `relations/*.md`를 읽어야 합니다.
- `limit`에 걸리면 파일 순회 순서상 뒤쪽 파일의 엣지가 빠집니다.
- 노드 수가 수백 개를 넘으면 라벨이 겹치므로 `limit`과 `group`으로 줄여서 봐야 합니다.

## 질문 처리 흐름

Claude(MCP Host)가 질문을 받으면 다음 순서로 동작합니다.

```
질문 (Claude / MCP Host)
       │
       ▼
mcp_server_knowledge_wiki.py
  - INSTRUCTIONS: due-diligence analyst 프롬프트 적용
  - MCPServer 초기화 (extensions: apps + skills)
       │
       ├─── wiki_apps.py ──→ 7개 도구 등록 (wiki_tree/list/read/search/grep/graph/distill)
       │
       └─── wiki_skills.py ─→ skills/my-knowledge-wiki/SKILL.md 를 MCP skills/list·get 으로 노출
       │
       ▼
wiki_client.call(op, actor_id, ...)
  백엔드 우선순위:
  1. S3_BUCKET 설정 시  → S3에서 {user}/documents/knowledge-wiki/ pull (TTL 30초 캐시) → 로컬 kit
  2. KNOWLEDGE_WIKI_API_URL 설정 시  → HTTP REST API (FastAPI host)
  3. 둘 다 없을 때  → SESSION_STORAGE_DIR 로컬 파일시스템 + kit
```

### 1단계 — 질문 분석 (INSTRUCTIONS analyst 프롬프트)

1. `wiki_read`로 `_index.md` 앞 60줄(**Where to start**)을 읽어 필요한 파일 1~2개를 선택합니다.
2. `_index.md`에 후보가 없으면 `wiki_search` / `wiki_grep`으로 파일 목록을 먼저 나열한 뒤 읽습니다.
3. 긴 파일은 앞부분·섹션 제목부터 확인하고, 답이 나오면 즉시 중단합니다(불필요한 전체 읽기 금지).

### 2단계 — 도구 호출 (wiki_apps.py)

| 도구 | 용도 |
|------|------|
| `wiki_tree` | 폴더 트리 전체 구조 파악 |
| `wiki_list` | prefix/ext 기준 파일 목록 |
| `wiki_read` | 특정 페이지 본문 읽기 |
| `wiki_search` | 전문 검색 (키워드) |
| `wiki_grep` | 정규식 패턴 검색 |
| `wiki_graph` | 위키링크 그래프 (노드/엣지) |
| `wiki_distill` | 소스 문서 → 위키 재증류 (사용자 명시 요청 시만) |

`wiki_graph`만 `ui://knowledge-wiki/viewer.html`과 연결된 MCP App이며, 나머지 도구는 UI 없이 JSON 텍스트만 반환합니다. viewer는 노드/엣지를 force-directed 그래프로 그리고, `graph()`가 `_schema`/`SKILL`/`sources/`를 제외하고 같은 slug의 파일을 한 노드로 합치며 `kind`(entity/hub/document)와 `group`(연결 덩어리)을 붙여 줍니다.

### 3단계 — actor_id 격리

모든 도구는 `actor_id`(예: `ksdyb`)를 받아 사용자별 위키 세션을 격리합니다.  
비어 있을 때만 환경변수 기본값(`KNOWLEDGE_WIKI_DEFAULT_ACTOR_ID` → `kyopark2014@gmail.com`)으로 fallback합니다.  
vault Google 이메일로 치환하지 않습니다.

### 4단계 — 답변 원칙

- 사실에는 `[source | as-of]` 인용 필수
- 충돌 값은 `CONFLICT`로 양쪽 모두 명시
- 위키에 답이 없으면 **"Not in the wiki"** 라고 먼저 선언 후 필요한 문서 안내
- 추측 금지; projection/estimate는 그 성격 그대로 표기

### Skills 서빙 (wiki_skills.py)

SEP-2640 스펙에 따라 `skills/my-knowledge-wiki/SKILL.md`를 MCP의 `skills/list` / `skills/get` 메서드로 노출합니다.  
Claude Code 등 MCP 클라이언트가 이 skill을 로드하면 위 analyst 행동 패턴이 자동으로 적용됩니다.

## Wiki 결과의 예

[sample-wiki/](../../sample-wiki/)는 서로 무관한 문서 2개(`Entra ID 설정 가이드 (PDF).pdf`, `삼성인터넷정기보험(무배당).pdf`)를 넣고 Distill한 결과를 옮겨놓은 예시입니다.

### 파일 구성

```
sample-wiki/
├── _index.md                  # 진입점: "Where to start" + 도메인별 Catalog + Known gaps
├── _schema.md                 # 위키 스키마 규칙 (수정 금지)
├── SKILL.md                   # 이 위키를 읽는 에이전트용 탐색 가이드
├── escalations.md             # P0/P1/P2 리스크·미해결 사항
├── sources/                   # 원문 PDF를 페이지별로 추출한 마크다운 (출처 스탬프 포함)
├── entities/<slug>.md         # 개념 단위 사실 노드 (14개, 여러 문서가 공유)
├── relations/<doc-slug>.md    # 관계 트리플 (문서당 1파일)
├── metrics/<doc-slug>.md      # 수치 지표 (문서당 1파일)
└── open_questions/<doc-slug>.md  # 원문에서 확인되지 않은 사항 (문서당 1파일)
```

`entities/`는 **개념 슬러그**(예: `entra-id`), `relations/`·`metrics/`·`open_questions/`는 **문서 슬러그**(예: `entra-id-setup-guide`, `삼성인터넷정기보험-무배당`) 기준입니다.

### 입력 문서 → 추출 결과

| 도메인 | 원문 | 주요 엔티티 |
|--------|------|-------------|
| AWSome AI Gateway × Entra ID SSO | Entra ID 설정 가이드 (as-of 2026-12-10) | `entra-id`, `llm-gateway-poc-app-registration`, `app-roles`, `awsome-ai-gateway`, `admin-ui`, `claude-client-apps` |
| 삼성 인터넷정기보험(2301) 약관 | 삼성인터넷정기보험(무배당) (as-of 2024-01) | `samsung-internet-term-life-2301`, `samsung-life-insurance`, `disability-classification-table`, `insurance-cancellation-withdrawal-rights`, `insurance-grace-period-revival` |

### 각 파일의 형식

**entities** — frontmatter(`name`, `description`, `aliases`, `type`) + 모든 사실 줄 끝에 출처·기준일:

```markdown
- 제17조(청약의 철회): 보험증권 수령일부터 15일 이내(청약일부터 30일 이내로 제한) ... [source: 삼성인터넷정기보험(무배당).md | as-of: 2024-01]
```

**relations** — `[[주어]] | 관계 | [[목적어]] | valid_from= | valid_to= | [source]`

```markdown
[[samsung-life-insurance]] | sells | [[samsung-internet-term-life-2301]] | valid_from=2024-01 | valid_to= | [source: 삼성인터넷정기보험(무배당).md | as-of: 2024-01]
```

**metrics** — `이름 | 값 | 기준 | 기간 | [source]`

```markdown
청약철회가능기간 | 보험증권수령일+15일(청약일+30일 한도) | 계약자 권리 | as-of 2024-01 | [source: ...]
```

**open_questions** — 한 줄에 질문 하나, 해결된 항목은 삭제하지 않고 줄 끝에 `— RESOLVED` 표시.

### 질문별 답변 경로

| 질문 | 읽는 파일 | 답변 |
|------|-----------|------|
| `offline_access` 권한이 없으면? | `_index.md` → `entities/entra-id.md` | refresh token이 발급되지 않아 약 1시간마다 재로그인 `[source: Entra ID 설정 가이드 (PDF) \| as-of: 2026-12-10]` |
| 청약철회 기간은? | `_index.md` → `metrics/삼성인터넷정기보험-무배당.md` | 보험증권 수령일부터 15일(청약일부터 30일 한도) |
| 삼성생명과 이 상품의 관계는? | `relations/삼성인터넷정기보험-무배당.md` | `samsung-life-insurance` sells `samsung-internet-term-life-2301` |
| 보험 가입금액 한도는? | `open_questions/삼성인터넷정기보험-무배당.md` | **"Not in the wiki"** — 상품설명서 확인 필요 |
| 운영 전환 전 확인할 리스크는? | `escalations.md` | P0: Entra ID P1/P2 라이선스 보유 여부, 클라이언트 시크릿 만료/롤오버 절차 |

### 설계 특징

- **단일 출처 원칙**: 도메인별 사실은 하나의 원문에서만 파생되며 `_index.md`에 명시됩니다.
- **중복 ≠ 충돌**: 같은 원문이 `entra-id-setup-guide`와 `Entra ID 설정 가이드 (PDF)` 두 레이블로 인용돼도 내용이 같으면 중복으로 보고, 모순될 때만 `CONFLICT:`로 양쪽을 병기합니다.
- **병합 스텁**: 중복 슬러그를 합칠 때 `MOVED TO [[canonical]]` 스텁을 남깁니다(예: `llm-gateway-poc` → `llm-gateway-poc-app-registration`). 스텁에 고유 사실이 남을 수 있으므로 끝까지 읽어야 합니다.
- **이력 보존**: 대체된 수치는 `valid_to`로 닫고 새 값을 `valid_from`으로 추가하며, 삭제하지 않습니다.
- **as-of 날짜**: 모든 사실은 작성 시점 기준이므로 라이선스, 시크릿 만료 등 핵심 값은 운영 전 재확인이 필요합니다.
