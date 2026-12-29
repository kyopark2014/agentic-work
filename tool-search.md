# Tool Search 검토

agentic-work에서 MCP/내장 tool 정의가 context를 얼마나 차지하는지 검토하고, Tool Search 도입 방향을 정리한 문서입니다. 아래 수치는 코드 분석에 따른 **추정치**이며 실측값이 아닙니다.

## 1. 현재 구조: tool 정보가 context에 들어가는 방식

tool 정보는 지연 로딩이나 검색 없이 **전부** context에 들어갑니다.

1. [`chat.py`](./runtime_agent/langgraph/chat.py) (약 2612~2800행): UI에서 선택한 `mcp_servers`만 로드합니다.
   - 서버마다 `adapter.list_tools()`로 전체 tool을 가져옵니다.
   - MCP App 전용 tool은 모델에서 숨기고, 나머지를 `tools`에 추가합니다.
   - `skill.get_skill_tools()`(`get_skill_instructions`)를 더합니다.
2. [`langgraph_agent.py`](./runtime_agent/langgraph/langgraph_agent.py) `call_model` (2385행): `chatModel.bind_tools(tools)`로 **매 모델 호출마다** 전체 스키마(이름, description, JSON 스키마)를 보냅니다. tool loop를 돌 때마다 반복됩니다.
3. 완화책은 prompt caching뿐입니다. Claude/Nova는 `cache_control`(1h TTL)로 system, tools, 마지막 메시지를 캐시합니다. 입력 비용은 줄지만 context window 점유는 그대로입니다. 자세한 내용은 [prompt-caching.md](./prompt-caching.md)를 참고하세요.

`recall_memory`는 Settings에서 Memory 토글을 켰을 때 붙습니다. 이때 `MEMORY_RECALL_GUIDANCE`가 system prompt에 같이 들어가 질문마다 recall을 먼저 호출하게 합니다. "안녕하세요"에도 `recall_memory`가 실행된 이유입니다.

## 2. 크기 추정

### 내장 tool (직렬화 후 측정)

내장 tool 10개를 OpenAI tool 형식으로 직렬화한 값입니다. 합계 약 9,560자이고, 한영 혼합이라 약 **2.5~3천 토큰**으로 봅니다.

| tool | 글자 수 |
|---|---|
| execute_code | 1,931 |
| recall_memory | 1,480 |
| get_skill_instructions | 1,172 |
| grep | 1,002 |
| bash | 884 |
| view_image | 819 |
| write_file | 764 |
| upload_file_to_s3 | 688 |
| read_file | 509 |
| get_current_time | 313 |

### MCP 서버별 tool 개수

코드에서 센 값입니다. 원격 서버(tavily, websearch, notion, drive 등)는 서버 쪽 정의라 제외했습니다.

| 서버 | tool 수 |
|---|---|
| use-vault (원격, 도구 목록 기준) | 14 |
| knowledge-wiki | 8 |
| agentic-work-context | 6 |
| clinicaltrial | 6 |
| pubmed | 5 |
| arxiv | 4 |
| last30days (원격) | 4 |
| korea-weather (원격) | 3 |
| chembl, trade-info, llm-wiki | 각 2 |
| conversation-map | 1 |

한 tool의 스키마를 약 150~400토큰으로 보고 환산했습니다.

| 상황 | tool 수 | 추정 토큰 |
|---|---|---|
| "안녕하세요"만 (Memory만 켬) | 내장 10개 | 약 2.5~3천 |
| 서버 몇 개 선택 | 내장 + 약 20~30개 | 약 5천~1만 |
| 서버 대량 선택 | 내장 + 50개 이상 | 약 1.5만~2만 이상 |

system prompt(`BASE_SYSTEM_PROMPT`, skill 가이던스)는 별도이며 측정하지 않았습니다.

## 3. Tool Search (Anthropic 서버 측) 요약

참고: [Tool search tool 문서](https://platform.claude.com/docs/en/agents-and-tools/tool-use/tool-search-tool)

- `tool_search_tool_regex_20251119` / `tool_search_tool_bm25_20251119`를 tools에 넣고, 나머지 tool에 `defer_loading: true`를 설정합니다. Claude가 검색한 tool만 context에 로드됩니다.
- 문서상 멀티 서버 구성에서 tool 정의 토큰을 **85% 이상** 줄이며, tool이 30~50개를 넘으면 선택 정확도가 떨어지는 문제도 완화합니다.
- 10개 미만이거나 정의가 작으면(총 100토큰 미만) 표준 방식이 낫습니다.
- 정의 전체는 요청마다 계속 보내야 합니다. `defer_loading`은 context 로딩만 줄입니다.
- `defer_loading` tool에는 `cache_control`을 붙일 수 없습니다. breakpoint는 non-deferred tool에 둡니다.

### 이 프로젝트에 적용할 때의 제약

| 제약 | 내용 |
|---|---|
| Converse API 불가 | Bedrock에서는 InvokeModel API만 지원합니다. Guardrail 사용 시 쓰는 `ChatBedrockConverse`, 그리고 `bedrock_data_retention.requires_aws_review`인 모델 경로는 서버 측 방식을 쓸 수 없습니다. |
| GPT 계열 불가 | `model_type`이 `openai`인 경로에는 적용되지 않습니다. |
| LangChain 지원 미확인 | `bind_tools`에 `defer_loading`과 `tool_search_tool_*`를 그대로 넘길 수 있는지 확인이 필요합니다. |

### 예상 효과

| 상황 | 현재 | 적용 후 | 절감 |
|---|---|---|---|
| "안녕하세요" (내장 10개) | 약 2.5~3천 | 약 1.5~2천 | 약 1천, 미미 |
| 서버 몇 개 선택 | 약 5천~1만 | 약 2~3천 + 검색된 tool | 약 50~70% |
| 서버 대량 선택 | 약 1.5~2만 이상 | 약 3~4천 | 약 80% 이상 |

- 이 프로젝트는 tool 정의가 짧은 편이라 문서의 85%에는 못 미칠 것으로 봅니다.
- 이미 1h prompt caching을 쓰고 있어 tool 스키마는 cache read 단가(0.1배)로 과금됩니다. 비용 절감보다 **context 점유와 tool 선택 정확도** 쪽 효과가 큽니다.
- 검색 왕복이 한 번 늘어 첫 호출 지연이 생깁니다.

## 4. 제안: 클라이언트 측 Tool Search

모델 종류와 호출 경로(InvokeModel, Converse, GPT)에 관계없이 쓸 수 있도록 클라이언트 측으로 구현합니다.

### 이미 유리한 구조

실행과 노출이 분리돼 있습니다.

- 실행: `ToolNode(tools)`가 전체 tool을 보유합니다 (`langgraph_agent.py` `buildChatAgent*`).
- 노출: `call_model`의 `bind_tools(...)`가 모델에 보여줄 목록을 정합니다.
- 따라서 ToolNode는 그대로 두고 `bind_tools`에 넘기는 부분집합만 줄이면 됩니다.

### 구성

```
chat.py (tools 조립 직후)
  └ tool_search.partition(tools) → core_tools, deferred_tools, catalog
langgraph_agent.py (call_model)
  └ bind_tools(core + search_tools + discovered)
tool_search.py (신규)
  ├ search_tools(query, server=None)   ← 모델이 부르는 tool
  └ discovered_from_history(messages)  ← 이미 찾은 tool 이름 복원
```

### 설계 결정

| 항목 | 제안 | 이유 |
|---|---|---|
| 항상 로드 (core) | 아래 "core list" 참고 | 거의 모든 요청에서 쓰거나, system prompt가 이름을 직접 가리키는 tool입니다. |
| 지연 대상 | tool이 N개(예: 5개) 이상인 서버 (`use-vault`, `knowledge-wiki` 등) | 작은 서버까지 지연하면 검색 왕복만 늘어납니다. |
| 검색 방식 | 서버 이름과 키워드(name, description, 인자명)에 대한 BM25 또는 정규식 | tool이 수십 개 수준이라 임베딩은 과합니다. |
| 로드된 tool 기억 | State를 바꾸지 않고 대화 기록의 `search_tools` ToolMessage에서 복원 | checkpointer와 호환되며 State 스키마 변경이 없습니다. |
| 카탈로그 힌트 | system prompt에 서버별 한 줄 (예: `use-vault: 노트 읽기/쓰기/검색 (14개)`) | 모델이 무엇을 검색할지 알 수 있습니다. 서버당 수십 토큰입니다. |
| 적용 조건 | 지연 대상 tool이 임계치(예: 15개) 이상일 때만 | 작은 구성에서는 현재 방식이 낫습니다. |

사용자가 UI에서 서버를 이미 골랐기 때문에 카탈로그가 작습니다. 의미 검색보다 `search_tools(server="use-vault")`처럼 **서버 단위로 한 번에 로드**하는 방식이 효과가 크고 오류도 적습니다.

### core list

기준: 거의 모든 요청에서 쓰는가, system prompt가 이름을 직접 가리키는가, 놓치면 흐름이 끊기는가.

`get_builtin_tools()`는 기본 12개(`execute_code`, `write_file`, `read_file`, `view_image`, `grep`, `bash`, `get_current_time`, web_fetch 4개, `sharing_url`이 있으면 `upload_file_to_s3`)이고, Memory를 켜면 `recall_memory`가 더해집니다. 2절의 내장 tool 측정에는 web_fetch 4개와 `upload_file_to_s3`가 빠져 있어 실제 내장 tool 토큰은 추정보다 조금 큽니다.

| tool | 구분 | 이유 |
|---|---|---|
| `execute_code`, `bash`, `write_file`, `read_file`, `grep` | core | 파일과 코드 작업의 기본이며 skill 지침이 전제로 합니다. |
| `get_skill_instructions` | core | 가이던스가 이 tool로 skill 로드를 지시합니다. |
| `recall_memory` | core | Memory를 켜면 모든 질문 전에 호출하도록 지시합니다. |
| `get_current_time` | core | 정의가 작고(313자) 자주 쓰입니다. |
| `tavily_web_search` | core | 병렬 조회와 last30days 가이던스가 이름을 지정합니다. |
| `search_documentation` | core | aws 질문 가이던스가 이름을 지정합니다. |
| `view_image` | 지연 | 이미지 요청에서만 씁니다. |
| `upload_file_to_s3` | **지연 (core 제외)** | 결정: core에 넣지 않습니다. 파일 산출물이 있을 때만 쓰며 `sharing_url`이 있을 때만 존재합니다. 아래 "가이던스 수정 필요" 참고. |
| `get_raw_text`, `get_rendered_html`, `get_markdown`, `get_markdown_summary` | 지연 (그룹) | URL 조회 때만 씁니다. |
| `recall_wiki`, `wiki_search`, `websearch` | **지연 (core 제외)** | 결정: core에 넣지 않습니다. 아래 "가이던스 수정 필요" 참고. |

규칙:

1. 선택된 서버의 tool이 4개 이하이면 전부 core입니다.
2. 5개 이상이면 위 표의 core tool만 남기고 나머지는 지연합니다.
3. `drive`, `notion-remote`는 가이던스가 tool 이름을 나열하므로 전부 core로 두거나, 이름 나열을 카탈로그 한 줄로 바꿔야 합니다 (미결정).

**가이던스 수정 필요**: `append_tool_guidance_to_prompt`는 `recall_wiki`, `wiki_search`, `websearch`가 있으면 "이 tool들을 병렬로 조회하라"고 지시합니다 (`chat.py` 약 2437~2450행). 이 tool들을 지연하면 이 문장이 모델이 아직 로드하지 못한 tool을 가리키게 됩니다. 병렬 조회 지시를 "먼저 `search_tools`로 해당 서버를 로드한 뒤 병렬로 호출"하도록 바꾸거나, 지연한 tool은 이 목록에서 빼야 합니다. 같은 이유로 `websearch`를 언급하는 last30days 가이던스도 확인이 필요합니다. `upload_file_to_s3`도 마찬가지입니다. `skill.py`의 base 지침이 "upload_file_to_s3가 돌려준 Download URL을 답변에 넣는다"고 이름으로 지시하므로, 산출물을 만든 뒤 이 tool을 로드해야 한다는 안내가 필요합니다. 로드하지 못하면 Download URL 없이 로컬 경로를 답하는 오류가 날 수 있습니다. (용어: Download URL은 파일에 대한 presigned URL을 가리키는 이름이며, 지침, tool 출력, 문서 모두 "Download URL"로 통일합니다.) 이 변경이 없으면 위키와 웹 검색 병렬 조회에 검색 왕복이 한 번 늘고, 첫 호출에서 모델이 tool을 못 찾을 수 있습니다.

### 주의할 점

- **prompt cache 무효화**: bind하는 tool 목록이 바뀌면 캐시 prefix가 깨집니다. 한 번 로드한 tool은 순서를 고정해 누적만 하고 빼지 않습니다. 로드한 턴에 한 번 비용이 생기고 이후 턴은 다시 캐시됩니다.
- **병렬 조회 가이던스**: 가이던스에 나오는 tool은 반드시 core에 둡니다.
- **MCP App 뷰**: 앱 UI가 있는 tool을 지연해도 `mcp_apps_host` 캐시 동작에 문제가 없는지 확인이 필요합니다.
- **compaction**: 대화 요약 때 `search_tools` 결과가 잘리면 로드된 tool 이름을 잃습니다. 해당 메시지를 보존하거나 이름 목록을 요약에 포함해야 합니다.
- **짧은 요청의 이득은 작습니다.** 이 기능의 가치는 서버를 많이 켠 요청에 있습니다.

## 5. 작업 순서

1. `call_model`에서 tool 개수와 직렬화 크기를 로그로 남깁니다. 실측 없이는 임계치를 정할 수 없습니다.
2. `tool_search.py`를 추가합니다 (partition, search_tools, 이력 복원). 단위 테스트를 함께 작성합니다.
3. `chat.py`에서 partition을 연결하고 `call_model`에서 부분집합만 bind합니다. 설정 토글은 기본값을 켜짐으로 두고, 임계치로 작은 구성에서는 적용되지 않게 합니다.
4. 서버를 많이 켠 시나리오에서 입력 토큰, 지연 시간, 캐시 적중률을 켠 경우와 끈 경우로 비교합니다.

임계치(지연 대상 서버 기준 tool 수, 활성화 기준)는 1번의 실측 후에 정합니다.

## 6. 구현 현황

클라이언트 측 Tool Search를 구현했습니다. **기본값은 켜짐**이며, 지연 대상 tool이 임계치 미만이면 적용되지 않습니다.

| 파일 | 내용 |
|---|---|
| [`tool_search.py`](./runtime_agent/langgraph/tool_search.py) (신규) | `partition`(core/지연 분리), `search_tools` tool, 이력에서 로드된 tool 복원, `visible_tools`, 카탈로그 힌트, 활성화 판단(`apply`) |
| [`chat.py`](./runtime_agent/langgraph/chat.py) | `create_agent`에서 `tool_search.apply`를 호출하고, 카탈로그 힌트를 system prompt에 덧붙이며, `tool_search` 설정을 `configurable`과 agent 캐시에 전달 |
| [`langgraph_agent.py`](./runtime_agent/langgraph/langgraph_agent.py) | `call_model`이 `bind_tools`에 core와 로드된 tool만 넘김 (`ToolNode`는 전체 tool 유지) |
| [`test_tool_search.py`](./runtime_agent/langgraph/test_tool_search.py) (신규) | 단위 테스트 8개 |

### 켜는 방법

| 환경 변수 | 기본값 | 의미 |
|---|---|---|
| `TOOL_SEARCH_ENABLED` | `1` | `0`이면 끔 |
| `TOOL_SEARCH_MIN_DEFERRED` | `15` | 지연 대상 tool이 이 값 이상일 때만 실제로 적용 |

끄거나 임계치 미만이면 기존 동작과 완전히 같습니다. 어느 쪽이든 `create_agent`가 tool 개수와 직렬화 크기를 로그로 남깁니다 (`tool_search: total=… core=… deferred=… (core≈… chars, deferred≈… chars)`). 이 로그가 작업 순서 1번의 실측 역할을 합니다.

### 동작

1. 지연 tool은 `bind_tools`에서 빠지고, system prompt에 서버별 카탈로그(`## Tool Search`)가 들어갑니다.
2. 모델이 `search_tools(server="use-vault")` 또는 `search_tools(query="note append")`를 호출하면 결과 첫 줄에 `LOADED_TOOLS: a, b`가 찍힙니다.
3. 다음 `call_model`이 대화 이력의 이 줄을 읽어 해당 tool을 bind 목록 **뒤에 덧붙입니다**. 한 번 로드한 tool은 빠지지 않고 순서가 고정되므로 prompt cache prefix가 안정적입니다.
4. 이력은 State에 있는 원본 메시지를 읽으므로, 모델 입력용 compaction이 일어나도 로드된 tool을 잊지 않습니다.
5. 지연된 tool을 모델이 로드 없이 호출해도 `ToolNode`가 전체 tool을 갖고 있어 실행됩니다.

### core 분류 (코드 기준)

- 항상 core: `execute_code`, `bash`, `write_file`, `read_file`, `grep`, `get_skill_instructions`, `get_current_time`, `recall_memory`, `tavily_web_search`, `search_documentation`
- 항상 지연: `recall_wiki`, `wiki_search`, `websearch`, `upload_file_to_s3`, `view_image`, web_fetch 4개
- 서버 tool이 4개 이하이면 전부 core, `drive`와 `notion-remote`는 전부 core
- 서버 매핑이 없는 tool(skill 등)은 안전하게 core
- `upload_file_to_s3`가 지연되면 카탈로그 힌트가 "먼저 로드한 뒤 업로드하여 Download URL을 제공하라"고 안내합니다.

### 아직 하지 않은 것

- **기존 가이던스 문구는 그대로입니다.** `append_tool_guidance_to_prompt`의 위키/websearch 병렬 조회 지시는 수정하지 않았습니다. 지연되는 tool을 가리키는 문장이 남아 있으므로, 카탈로그 힌트가 먼저 로드하라고 안내하는 것에 의존합니다. 켜기 전에 이 문구를 정리해야 합니다.
- **서버 이름 매칭은 `chat.py`의 `mcp_tool_servers`에 의존합니다.** 이 매핑에 없는 tool은 core로 취급됩니다.
- **실제 모델로 한 end-to-end 검증은 하지 않았습니다.** 단위 테스트(분류, 검색, 이력 복원, 순서 안정성)만 통과했습니다.
### 캐시 측정 (Bedrock 실호출, 2026-12-24)

[`test_tool_search_caching.py`](./runtime_agent/langgraph/test_tool_search_caching.py)로 `us.anthropic.claude-sonnet-5`(us-west-2)에서 측정했습니다. tool 58개(core 12 + 지연 46, 서버 tool은 개수만 실제와 맞춘 합성 정의), 각 시나리오 3번 호출, 호출마다 캐시를 새로 시작했습니다.

| 시나리오 | 호출별 cache_write / cache_read | 합계 write / read | 상대 비용 |
|---|---|---|---|
| A. 전체 tool bind (현재) | 17,035 / 0 → 56 / 17,035 → 58 / 17,091 | 17,149 / 34,126 | 37,717 |
| B. tool search, 로드 없음 | 8,043 / 0 → 56 / 8,043 → 58 / 8,099 | 8,157 / 16,142 | 17,934 |
| C. tool search, 2번째 호출 전에 3개 로드 | 8,041 / 0 → **8,754 / 0** → 55 / 8,754 | 16,850 / 8,754 | 34,581 |

상대 비용은 uncached 1.0배, 1h write 2.0배, read 0.1배로 환산한 값입니다.

- 전체 tool 정의는 약 17,000 토큰이고 tool search는 이를 약 8,000 토큰으로 줄입니다 (지연 46개에서 약 9,000 토큰 감소).
- **로드로 tool 목록이 바뀐 직후 호출(C-call2)은 cache_read가 0입니다.** system과 대화 이력까지 전부 다시 write합니다. 예상대로 prefix 맨 앞의 tools가 바뀌면 그 뒤가 모두 무효화됩니다. 바로 다음 호출(C-call3)부터는 다시 read로 돌아옵니다.
- 이 시나리오(초반 로드, 이력 짧음)에서는 C가 A보다 약 8% 쌉니다. 첫 호출에서 아낀 write와 재write 비용이 거의 상쇄되고, 이후 호출마다 read가 절반이라 차이가 쌓입니다.
- **미측정:** 대화가 긴 상태에서 처음 로드하는 경우입니다. 재write 대상에 이력 전체가 들어가므로 이 경우는 A보다 비쌀 수 있습니다. 이력이 길수록 손해가 커지는 구조입니다.

## 7. 개선 효과 (켰을 때 vs 껐을 때)

측정값은 위 캐시 측정(합성 tool 58개: core 12 + 지연 46, `us.anthropic.claude-sonnet-5`)에서 나온 것입니다. 실제 서버의 tool 설명은 더 길 수 있어 절대값은 달라질 수 있습니다. **추정**은 코드와 가격 배수로 계산한 값이고 측정하지 않았습니다.

### 1. context 점유 (실측)

| 항목 | 끔 | 켬 | 감소 |
|---|---|---|---|
| tool 정의 직렬화 | 38,496자 | 10,015자 | 약 74% |
| 모델 호출당 입력 prefix (system 포함) | 약 17,000토큰 | 약 8,000토큰 | 약 9,000토큰 (약 53%) |

호출마다 같은 크기로 줄어듭니다. 지연 tool이 많을수록 폭이 커지고, 서버를 적게 켜면 거의 줄지 않습니다. 내장 tool만 있는 "안녕하세요" 수준의 요청에서는 약 1천 토큰 안팎입니다.

### 2. 입력 비용 (실측, 조건부)

상대 비용은 uncached 1.0배, 1h write 2.0배, read 0.1배 환산입니다.

| 상황 | 끔 | 켬 | 절감 |
|---|---|---|---|
| 로드 없이 끝나는 대화 | 37,717 | 17,934 | 약 52% |
| 두 번째 호출 전에 3개 로드 | 37,717 | 34,581 | 약 8% |

로드로 tool 목록이 바뀌면 그 호출은 system과 대화 이력까지 전부 다시 write하고, 바로 다음 호출부터 read로 돌아옵니다. 절감은 로드가 적고 이른 짧은 대화에서 큽니다.

### 3. 긴 대화에서는 손해일 수 있음 (추정, 미측정)

- 현재 방식은 첫 턴에 한 번 write하면 이후 호출은 read(0.1배)입니다. 켜면 호출당 read 절감이 약 900토큰 상당으로 작습니다.
- 반면 이력이 50k토큰일 때 처음 로드하면 2배 단가로 재write하므로 약 11만 토큰 상당이 듭니다. 이 계산대로면 수십~백 호출 이상 써야 본전이라, 긴 대화 후반의 첫 로드는 비용 면에서 손해입니다.
- 실제 값은 이력 길이와 로드 시점에 따라 달라집니다.

### 4. 측정하지 못한 것

| 항목 | 상태 |
|---|---|
| tool 선택 정확도 | Anthropic 문서는 tool이 30~50개를 넘으면 정확도가 떨어지고 tool search가 이를 완화한다고 합니다. 이 프로젝트에서 얼마나 좋아지는지는 보지 못했습니다. |
| 지연 시간 | 입력이 작아져 첫 토큰이 빨라질 수 있지만 `search_tools` 왕복이 한 번 늘어납니다. 어느 쪽이 큰지 모릅니다. |
| 모델의 사용 패턴 | 서버 단위로 한 번에 로드하는지, 키워드로 여러 번 로드하는지에 따라 캐시 재write 횟수가 달라집니다. 여러 번 로드하면 8% 절감도 사라질 수 있습니다. |

### 5. 종합

- **확실한 개선:** 서버를 많이 켠 요청에서 호출당 context가 수천~1만 토큰 줄어듭니다 (실측).
- **조건부 개선:** 비용 절감은 로드가 적고 이른 짧은 대화에서만 큽니다. 최악의 경우 오히려 늘 수 있습니다.
- **근거 없음:** 정확도와 지연 시간은 아직 측정하지 않았습니다.
- 따라서 이 기능의 주된 이득은 비용보다 **context 여유와 tool 선택 정확도**로 보는 것이 맞습니다. 실제 서버 구성으로 `search_tools` 흐름 전체를 돌려 로드 횟수와 지연 시간까지 재는 것이 다음 단계입니다.

## 8. 적용: Bedrock 지연 로드 (2026-12-29)

구현은 [tool_search.py](./runtime_agent/langgraph/tool_search.py)와 [langgraph_agent.py](./runtime_agent/langgraph/langgraph_agent.py)의 `call_model`에 있습니다. 3절의 "LangChain 지원 미확인"은 확인되어, 아래 방식을 적용했습니다. 6, 7절의 측정값은 이 변경 전의 방식입니다.

| 경로 | 방식 |
|---|---|
| Bedrock Claude, InvokeModel (`ChatBedrock`) | 모든 tool을 `defer_loading`으로 보내고, `search_tools` 결과를 `tool_reference`로 바꿔 전송 |
| Bedrock Claude, Converse (guardrail 사용. 기본값이 켜짐이며 `guardrail_id`가 있을 때) | 찾은 tool을 `bind_tools`에 추가하고, `search_tools` 앞에 `cachePoint` |
| GPT, Kimi, Nova, Ergo, LLM gateway | 기존 방식 |

- InvokeModel은 `tools` 배열이 바뀌지 않아, tool을 로드해도 이전 cache를 읽습니다.
- State에는 텍스트 결과가 남고 모델에 보내기 직전에만 변환합니다. 검색 결과가 압축되면 모델이 다시 검색해야 합니다.
- 한국어 query는 tool 설명에 한글 앞 두 글자로도 매칭합니다.

`us.anthropic.claude-sonnet-5`, stub tool로 agent graph를 실행한 `cache read / write`입니다.

| 호출 | InvokeModel | Converse |
|---|---|---|
| 날씨 tool 로드 직후 | 3,296 / 177 | 2,504 / 945 |
| drive tool 로드 직후 | 3,606 / 1,201 | 2,504 / 2,814 |

실제 MCP 서버와 웹 UI, AgentCore Runtime 배포 환경에서는 확인하지 않았습니다. 검색 알고리즘 검토 등 상세 내용은 agent-skills의 `tool-search.md`를 참고하세요.

## 다운로드 링크 유효시간 설정

`upload_file_to_s3`가 돌려주는 Download URL은 더 이상 `Expires in`을 응답에 넣지 않습니다. 사용자가 클릭하는 링크는 앱의 `/api/artifacts/download/...`가 클릭 시점에 다시 서명하기 때문입니다.
유효시간은 `config.json`의 `artifact_download_expires_seconds`(초, 60 이상, 기본 43200=12시간)로 서버에서 바꿀 수 있고, 앱과 runtime이 같은 키를 읽습니다. 임시 자격증명 남은 수명이 더 짧으면 그 값으로 제한됩니다. 프롬프트에는 유효시간을 고정하지 않습니다.
