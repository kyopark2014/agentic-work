# Token Management

에이전트가 도구를 한 번 호출할 때마다 이후 모든 요청에 앞선 호출과 결과가 다시 실립니다. 긴 작업일수록 요청이 커지고, 비용과 지연이 늘고, 끝내는 컨텍스트 창을 넘습니다. 이 문서는 agentic-work에 적용한 토큰 관리 방식을 정리합니다.

접근 순서는 **측정 → 도구 정의 줄이기 → 오래된 결과 정리 → 요약**입니다. 토큰이 어디에 쓰이는지 먼저 보고, 그 부분에 맞는 수단을 씁니다.

> 이 문서의 토큰 수는 모두 `글자 수 / 4`(UTF-8 바이트 기준) 추정입니다. 한국어와 JSON 스키마는 실제보다 낮게 잡히는 경향이 있어, 같은 화면에 보이는 Bedrock 보고값(`실제 입력`)과 다를 수 있습니다.

## 1. 전체 구조

모델 호출 한 번 안에서 컨텍스트가 줄어드는 순서입니다. 위에서 아래로 적용되고, 앞 단계가 충분하면 뒤 단계는 실행되지 않습니다.

| 단계 | 대상 | LLM 호출 | 시점 |
|---|---|---|---|
| 1. 도구 정의 지연 로딩 | 도구 스키마 | 없음 | 매 호출, `bind_tools` 직전 |
| 2. 도구 결과 상한 | 결과 하나가 10,000 tokens 초과 | 없음 | 도구 결과가 돌아온 직후, 그리고 모델 호출 직전 |
| 3. 오래된 도구 결과 정리 | 최근 5개를 뺀 오래된 결과 | 없음 | 추정 입력이 요약 트리거의 60% 초과 |
| 4. 대화 요약 압축 | 현재 턴 이전의 전체 대화 | 있음 | 추정 입력이 창 크기별 트리거 초과 |
| 관측 | 위 모든 단계의 결과 | 없음 | 매 호출 후 |

3, 4단계는 모델에 보내는 입력만 바꿉니다. 체크포인터와 UI에 저장된 대화는 원본 그대로입니다.

## 2. 측정: 컨텍스트 구성 표시

개선 전에 "어디에 쓰이는가"를 볼 수 있어야 해서 가장 먼저 넣었습니다.

### 무엇을 재는가
모델 호출마다 실제로 보낸 요청(2~4단계가 적용된 뒤의 메시지와 바인딩된 도구)을 항목별로 나눕니다. 구현은 [`token_breakdown.py`](./runtime_agent/langgraph/token_breakdown.py)다.

| 항목 | 의미 |
|---|---|
| System | 시스템 프롬프트 |
| Tool defs | 바인딩된 도구 정의(이름, 설명, 스키마) |
| User | 사용자 메시지 |
| AI text | 어시스턴트의 일반 텍스트 |
| Tool calls | 어시스턴트가 낸 도구 호출 인자 |
| Tool results | 도구 결과 |

여기에 결과가 큰 도구 상위 3개, 정의가 큰 도구 상위 3개, 바인딩된 도구 개수, Bedrock이 보고한 `input`/`cache_read`/`cache_creation`, 모델의 컨텍스트 창 크기를 함께 담습니다. 이미지 토큰은 글자로 추정할 수 없어 제외됩니다.

### 데이터가 흐르는 경로

```
call_model (runtime_agent/langgraph/langgraph_agent.py)
  └ custom stream: {"context_breakdown": {...}}
      └ agent.py            → SSE {"context": {...}}
          └ agentcore_sse.py → notification_queue.context()
              └ chat_stream_service.py → SSE {"type": "context"} 
                  └ useChatStream.ts → AgentActivityStrip / MessageBubble
```

### UI에서 보이는 것
- **진행 중:** 입력창 위 활동 스트립을 펼치면 막대, 범례, 상위 항목이 나옵니다. 모델 호출이 끝날 때마다 갱신됩니다.
- **완료 후:** 답변 아래에 `컨텍스트 구성 = 54,765 tokens (5.5%)` 접기 줄이 생깁니다. 퍼센트는 모델의 컨텍스트 창 대비 사용량입니다. 펼치면 같은 막대가 나옵니다.
- **저장:** 응답 한 건당 **마지막 호출의 값 하나만** 메시지의 `tool_events`에 저장합니다. 새로고침 후에도 보입니다. 이 기능 이전의 메시지와, 사용자가 Stop으로 중단한 응답에는 없을 수 있습니다.
- **헤더 단위:** `도구 13개`(바인딩된 도구 수), `실제 입력 90k tokens`(Bedrock 보고값), `캐시 적중 5k tokens`. `k`는 1,000 tokens다.

### 해석 방법
- `Tool results`가 압도적이면 → 3단계(정리)나 도구 결과 상한이 효과적입니다.
- `Tool defs`가 크면 → 도구 지연 로딩의 core 목록이나 `SMALL_SERVER_MAX`를 조정합니다.
- `System`이 크면 → 스킬 본문이나 가이드 문구를 줄입니다.
- 추정(`≈`)과 `실제 입력`의 차이가 크면 → 추정이 낮게 나온 것입니다. 한국어 비중이 높을수록 커집니다.

환경변수 `TOKEN_BREAKDOWN=0`이면 로그와 UI 전송이 모두 꺼집니다. 계측에서 예외가 나도 에이전트 응답에는 영향이 없습니다.

## 3. 도구 정의 지연 로딩 (Tool Search)

모든 MCP 도구의 스키마를 매 호출에 싣지 않고, 자주 쓰는 소수만 항상 바인딩합니다. 나머지는 모델이 `search_tools`로 찾아서 불러옵니다. 구현은 [`tool_search.py`](./runtime_agent/langgraph/tool_search.py)이고, 자세한 배경은 [tool-search.md](./tool-search.md)를 참고합니다.

- **core(항상 바인딩):** `execute_code`, `bash`, `read_file`, `write_file`, `grep`, `get_skill_instructions`, `recall_memory`, `tavily_web_search` 등과, 도구가 4개 이하인 작은 MCP 서버.
- **deferred(지연):** 그 외 MCP 도구. 시스템 프롬프트에는 서버별 카탈로그만 들어갑니다.
- **불러오기:** `search_tools(server="…")` 또는 `search_tools(query="…")`. 불러온 도구는 다음 단계부터 바인딩됩니다.
- **안전장치:** `ToolNode`에는 모든 도구가 있어서, 검색을 건너뛰고 호출해도 실패하지 않습니다.
- **기억:** 불러온 도구는 대화 기록의 `LOADED_TOOLS:` 줄에서 복원합니다. 체크포인터와 압축에 영향받지 않습니다.
- **캐시 안정성:** 불러온 도구는 core 뒤에 덧붙이기만 합니다. 프롬프트 캐시 접두부가 유지됩니다.
- **활성 조건:** 지연 도구가 15개 이상일 때만 켜진다(`TOOL_SEARCH_MIN_DEFERRED`). 끄려면 `TOOL_SEARCH_ENABLED=0`.

효과는 2번의 막대에서 `Tool defs` 비중과 `도구 N개`로 확인합니다.

## 4. 도구 결과 상한

결과 하나가 **10,000 tokens**(`TOOL_RESULT_MAX_TOKENS`)를 넘으면 앞쪽과 뒤쪽을 절반씩 남기고 가운데를 잘라, `…N tokens truncated…` 표시를 남깁니다. LLM 요약은 하지 않습니다. 결과가 돌아온 직후와 모델 호출 직전, 두 번 적용됩니다.

결과마다 따로 적용되므로 10k 이하의 결과가 여러 개 쌓이는 것은 막지 못합니다. 그 부분은 다음 단계가 맡습니다.

## 5. 오래된 도구 결과 정리 (LLM 없이)

요약 전에 돌리는 가벼운 단계입니다. 이미 읽고 지나간 도구 결과의 본문을 한 줄 표시로 바꿉니다. 구현은 `clear_old_tool_results`이고 `compact_messages_for_model`의 맨 앞에서 실행됩니다.

### 동작
추정 입력이 **요약 트리거의 60%**를 넘으면, 최근 5개를 뺀 오래된 도구 결과를 다음 형태로 바꿉니다.

```
[tool result cleared: bash, ~8000 tokens. 결과의 첫 줄(80자)]
```

도구 이름, 원래 크기, 첫 줄이 남으므로 모델이 "무엇을 했고, 다시 필요한가"를 판단할 수 있습니다. 다시 필요하면 같은 도구를 다시 호출합니다.

### 원칙
| 항목 | 값 | 이유 |
|---|---|---|
| 유지하는 최근 결과 | 5개 | 지금 작업 중인 맥락 보존 |
| 최소 크기 | 300 tokens | 작은 결과는 지워도 이득이 없음 |
| 보호 대상 | `get_skill_instructions` | 스킬 절차를 잃으면 작업이 깨짐 |
| 정리 단위 | 5개씩 | 아래 "캐시와의 관계" 참고 |
| 이미 정리된 것 | 건너뜀 | 반복 적용해도 같은 결과(멱등) |

### 구조를 깨뜨리지 않는 방법
- 메시지 개수와 순서는 그대로입니다. 본문만 바뀝니다.
- AI의 도구 호출 기록과 `tool_call_id`는 그대로라, Bedrock의 호출/결과 쌍 규칙이 유지됩니다.
- 그래서 `conversation_summary_through` 같은 인덱스 기반 상태도 영향받지 않습니다.

### 캐시와의 관계
도구 결과를 매 턴 하나씩 지우면 앞쪽 내용이 계속 바뀌어 프롬프트 캐시가 매번 깨집니다. 그래서 **5개 단위**로만 늘립니다. 판단은 도구 결과 개수만으로 정해지는 무상태 계산이라, 같은 대화는 항상 같은 접두부를 만듭니다. 5개가 더 쌓이기 전까지는 모델이 보는 앞부분이 동일해 캐시가 유지됩니다.

### 판단 기준을 추정치로 하는 이유
마지막 API 사용량(보고값)을 기준점으로 쓰면 이미 정리된 입력을 반영해, 정리 후 값이 작아져 다음 판단이 흔들립니다. 그래서 정리 여부는 원본 메시지의 글자 수/4 추정으로 정합니다.

### 조정
- `TOOL_RESULT_CLEAR=0`: 끄기
- `TOOL_RESULT_CLEAR_KEEP=N`: 유지할 최근 개수
- 시작 시점은 코드 상수 `TOOL_CLEAR_TRIGGER_RATIO`(0.60)

## 6. 대화 요약 압축

정리로도 부족할 때 마지막 수단입니다. 현재 턴(마지막 사용자 메시지 이후)보다 앞의 대화를 LLM으로 요약해 합칩니다.

### 트리거: 창 크기별
기존에는 모든 모델에 90%를 썼습니다. 창이 클수록 늦게 요약하면 비용과 지연이 크고 긴 컨텍스트에서 품질도 떨어질 수 있어, 크기별로 나눴습니다.

| 컨텍스트 창 | 트리거 | 하드 상한 | 해당 모델 예 |
|---|---|---|---|
| 800k 이상 | 60% (600k) | 75% | Claude 1M급 |
| 250k ~ 800k | 70% | 85% | GPT 272k, Nova 300k |
| 250k 미만 | 75% | 90% | 200k급 |

- 하드 상한은 `트리거 + 15%p`이고 95%를 넘지 않습니다.
- 환경변수 `COMPACTION_TRIGGER_PCT=55`처럼 주면 모든 모델에 그 비율을 씁니다.
- 1M급은 5단계(정리)가 먼저 일하므로 40%가 아닌 60%로 두었습니다.
- 참고로 Claude Code는 200k 창의 약 83%, Codex는 90%를 씁니다(공개 자료 기준으로 버전에 따라 다를 수 있습니다). 두 도구 모두 사용자가 더 일찍 하도록만 바꿀 수 있습니다.

### 결과 구조
```
[요약] + 최근 사용자 메시지(최대 20,000 tokens) + 현재 턴 전체
```

- 요약 목표 길이는 약 8,000자입니다.
- 현재 턴은 전부 남겨 도구 호출/결과 쌍을 지킵니다.
- 요약 후에도 하드 상한을 넘으면 보존하는 사용자 메시지 예산을 4분의 1로 줄입니다.
- 요약 호출이 실패하면 이전 요약을 유지하고 계속 진행합니다.

### 정리 시작 시점이 따라 움직입니다
5단계의 시작은 요약 트리거의 60%라서, 트리거를 바꾸면 같이 움직입니다.

| 창 | 요약 트리거 | 정리 시작 |
|---|---|---|
| 1M급 | 600k | 360k |
| 272k~300k | 약 190k~210k | 약 115k~126k |
| 200k급 | 150k | 90k |

## 7. 환경변수와 상수 요약

| 이름 | 기본값 | 효과 |
|---|---|---|
| `TOKEN_BREAKDOWN` | 1 | 0이면 컨텍스트 구성 계측·표시 끄기 |
| `TOOL_SEARCH_ENABLED` | 1 | 0이면 도구 지연 로딩 끄기 |
| `TOOL_SEARCH_MIN_DEFERRED` | 15 | 지연 도구가 이 수 이상일 때만 활성화 |
| `TOOL_RESULT_CLEAR` | 1 | 0이면 오래된 결과 정리 끄기 |
| `TOOL_RESULT_CLEAR_KEEP` | 5 | 정리하지 않고 유지할 최근 도구 결과 수 |
| `COMPACTION_TRIGGER_PCT` | (창 크기별) | 요약 트리거 비율(%)을 모든 모델에 강제 |

코드 상수(`runtime_agent/langgraph/langgraph_agent.py`)는 다음과 같습니다.

| 상수 | 값 |
|---|---|
| `TOOL_RESULT_MAX_TOKENS` | 10,000 |
| `COMPACTION_TRIGGER_FRACTION_1M / _MID / _SMALL` | 0.60 / 0.70 / 0.75 |
| `COMPACTION_HARD_MARGIN` | 0.15 |
| `TOOL_CLEAR_TRIGGER_RATIO` | 0.60 |
| `TOOL_CLEAR_KEEP_RECENT` | 5 |
| `TOOL_CLEAR_MIN_TOKENS` | 300 |
| `TOOL_CLEAR_BATCH` | 5 |
| `COMPACTION_RETAIN_USER_TOKENS` | 20,000 |
| `COMPACTION_SUMMARY_TARGET_CHARS` | 8,000 |

## 8. 스킬 본문 분할

스킬을 한 번 불러오면 본문이 이후 모든 턴에 남습니다. 그래서 큰 스킬은 핵심 절차만 `SKILL.md`에 두고, 세부 내용은 `references/`로 나눠 필요할 때만 `read_file`로 읽게 합니다.

`graphify`를 먼저 적용했습니다.

| 파일 | 크기 | 내용 |
|---|---|---|
| `SKILL.md` | 56KB → 21KB | 사용법, 서브커맨드 분기표, 핵심 단계 |
| `references/semantic-extraction.md` | 12.6KB | 영상 전사, 병렬 서브에이전트 추출 |
| `references/exports.md` | 7.3KB | HTML, Obsidian, Neo4j, SVG, GraphML, MCP |
| `references/update-and-cluster.md` | 5.9KB | `--update`, `--cluster-only` |
| `references/query-path-explain.md` | 9.2KB | `query`, `path`, `explain` |
| `references/add-watch-hooks.md` | 3.6KB | `add`, `--watch`, git hook |

`query`/`path`/`explain`은 이제 SKILL.md와 해당 참조 파일만 읽습니다(약 30KB, 이전 56KB). 코드 전용 코퍼스나 내보내기 플래그가 없는 실행은 해당 참조 파일을 읽지 않습니다. 서브에이전트 프롬프트와 코드 블록은 원문 그대로 옮겼습니다.

## 9. 알려진 한계

- **추정 오차:** 글자 수/4 추정은 한국어와 스키마에서 낮게 나옵니다. 임계값 판단이 실제보다 늦을 수 있습니다.
- **정리 후 재조회:** 정리된 결과가 다시 필요하면 같은 도구를 다시 호출해야 합니다. 비용이 큰 도구라면 그 비용이 반복될 수 있습니다.
- **정리 대상은 도구 결과뿐입니다.** 사용자 메시지나 AI 텍스트가 큰 경우는 요약 단계가 담당합니다.
- **응답 공간 미예약:** 트리거는 창의 비율이며 `창 − 최대 응답 − 버퍼` 방식은 아직 적용하지 않았습니다.
- **표시 범위:** 완료 후 표시는 마지막 모델 호출 시점의 값입니다. 한 응답 중 가장 컸던 시점이 아닙니다.
- **임계값은 판단 값입니다.** 60%, 5개, 5개 단위, 트리거 비율은 실측으로 검증한 값이 아닙니다. 컨텍스트 구성 막대로 실제 대화를 보며 조정합니다.
- **Programmatic tool calling은 쓰지 않습니다.** 코드로 도구를 호출해 결과를 걸러내는 Anthropic의 기능은 Amazon Bedrock에서 사용할 수 없습니다. 비슷한 효과가 필요한 결과가 큰 호출은 `execute_code`로 처리하게 하는 방식이 대안입니다.

## 10. 관련 파일

| 영역 | 파일 |
|---|---|
| 계측 | `runtime_agent/langgraph/token_breakdown.py` |
| 압축·정리·트리거 | `runtime_agent/langgraph/langgraph_agent.py` (`compact_messages_for_model`, `clear_old_tool_results`, `compaction_trigger_fraction`) |
| 도구 지연 로딩 | `runtime_agent/langgraph/tool_search.py` |
| 이벤트 전달 | `runtime_agent/langgraph/agent.py`, `application/agentcore_sse.py`, `application/notification_queue.py`, `application/services/chat_stream_service.py` |
| UI | `application/web/src/components/AgentActivityStrip.tsx`, `MessageBubble.tsx`, `ChatInput.tsx`, `hooks/useChatStream.ts` |
| 테스트 | `runtime_agent/langgraph/test_tool_result_clear.py`, `test_tool_search.py`, `test_conversation_compaction.py` |
