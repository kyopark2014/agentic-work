# Cold start 분석: 첫 요청 동작과 시간 분해

측정일: 2026-12-24 (UTC 2026-12-23 23:42)

## 요약

| 요청 | 총 시간 | 첫 바이트 |
|---|---|---|
| 첫 요청 (cold) | **21.0초** | 0.04초 |
| 두 번째 요청 (warm, 같은 task) | **3.5초** | 0.03초 |

차이 약 17.5초의 대부분은 AgentCore Runtime 안에서 microVM을 기동하고 MCP 서버를 초기화하는 데 쓰였습니다. LLM 호출 자체는 약 2.7초입니다.

## 측정 방법

- 8501 포트는 다른 프로젝트(`agent-skills`)의 uvicorn이 사용 중이어서, `run_local.sh`(기존 프로세스를 kill함)를 쓰지 않았습니다.
- 같은 구성(DynamoDB Local :8001, `ALLOW_LOCAL_AUTH_BYPASS=1`)으로 이 repo를 **8511 포트**에 띄웠습니다.
- 흐름: `POST /api/session`(로컬 로그인) → `POST /api/tasks` → `POST /api/tasks/{id}/chat`.
- 모델은 Claude 5.0 Sonnet이고, MCP는 tavily, aws document, memory, korea-weather, agent-gateway이며, skill은 diagram-style, skill-creator입니다.
- 로컬 서버는 요청을 AWS의 AgentCore Runtime(`agentic_work-ONs8NHAp5u`)으로 넘깁니다. 구간별 시간은 런타임 CloudWatch 로그(`/aws/bedrock-agentcore/runtimes/agentic_work-ONs8NHAp5u-DEFAULT`)의 타임스탬프로 계산했습니다.

## 첫 요청이 하는 일

1. 웹 서버(`application/api/routes_chat.py`)가 task와 사용자를 확인하고 payload를 만듭니다.
2. `application/agentcore_client.py`가 `invoke_agent_runtime`을 호출합니다.
3. 런타임이 microVM을 새로 띄웁니다.
4. 런타임 `runtime_agent/langgraph/chat.py`가 agent를 새로 구성합니다.
   - 사용자별 workspace 준비 (`/mnt/workspace`, S3 Files)
   - 체크포인트 복원: 로컬 `/tmp/langgraph-checkpoints/{session_id}/`에 DB가 있으면 그것을 쓰고(로컬 우선), 없을 때만 S3에서 내려받습니다(`checkpoint_s3.restore`). 새 microVM은 `/tmp`가 비어 있어 S3를 조회하며, 처음 쓰는 세션은 S3에도 없어 404가 나고 새 DB로 시작합니다. 오류가 아닌 정상 경로이며 약 0.2초입니다.
   - SQLite checkpointer 생성
   - 내장 도구 준비
   - MCP 서버 6곳 초기화와 도구 목록 조회
   - skill 탐색
5. LangGraph가 Bedrock을 호출합니다.
6. 응답을 AgentCore Memory에 저장하고, 체크포인트를 S3에 업로드합니다.

## 시간 분해 (cold, 총 약 21.0초)

| 구간 | 시간 | 내용 |
|---|---|---|
| microVM 기동 (요청 전송 → 핸들러 시작) | **약 3.7초** | 컨테이너와 세션 cold start |
| 초기 설정 | 약 0.4초 | payload 처리, artifacts·skills 디렉터리 준비 |
| 자격 증명, 체크포인트 조회, SQLite, 내장 도구 | 약 1.2초 | |
| **MCP 초기화** | **약 11초** | 아래 세부 참고 |
| skill 탐색 | 약 1.0초 | skill 28개를 두 번씩 탐색 |
| **LLM 호출** | **약 2.7초** | 입력 43,716토큰, `cache_creation=43716`, `cache_read=0`, 비용 약 $0.13 |
| memory 저장과 체크포인트 업로드 | 약 0.5초 | |

### MCP 초기화 세부 (약 11초)

- `agent-gateway`: **약 6초**. 도구 목록 조회(`tools/list`)는 한 번에 끝났고(약 0.1초), 나머지 약 5.6초는 MCP App UI 리소스 읽기(`resources/read`) 3번이 순차적으로 차지했습니다. 세 도구가 같은 `ui://korea-weather/weather.html`(34,556자)을 가리키는데도 도구마다 따로 읽었고, `agent-gateway`는 `HOST_FETCHED_SERVERS`에 없어서 읽기를 건너뛰지 못했습니다. 자세한 내용은 아래 "개선1"을 참고하세요.
- `tavily`, `korea-weather`: 각각 별도 AgentCore Runtime을 호출하며 둘 다 약 1.6초에 끝났습니다.
- `awslabs.aws-documentation-mcp-server`: stdio 서브프로세스이고, 시작 후 약 10.5초가 지나서야 준비됐습니다. 전체 MCP 대기 시간을 결정한 서버입니다. `uvx` fallback 경고가 없어 사전 설치본을 쓴 것으로 보입니다.
- 동시 실행 수를 제한하는 `_MCP_INIT_CONCURRENCY`(`runtime_agent/langgraph/chat.py`, 약 2700행 부근)가 대기를 늘렸는지는 확인하지 못했습니다.

## warm 요청과 비교

두 번째 요청은 3.5초입니다. agent와 MCP를 다시 만들지 않고, 같은 세션의 microVM과 MCP 연결을 재사용합니다. cold start의 비용은 **microVM 기동(약 3.7초) + agent/MCP 구성(약 12~13초)**에 몰려 있습니다.

## 개선 후보

1. **(개선1에서 적용)** MCP App UI 리소스의 중복 읽기를 제거하고 병렬화합니다.
2. aws-documentation stdio 서버를 원격 gateway 도구(`aws-document___aws___*`)로 대체하거나 lazy 초기화로 바꿉니다. 같은 기능이 gateway로도 등록돼 있어 중복입니다.
3. `agent-gateway`를 `HOST_FETCHED_SERVERS`에 포함하는 방안은 아직 검토 중입니다(개선1의 "남은 과제" 참고).
4. 첫 응답에 필요 없는 MCP는 지연 로딩합니다.
5. skill 탐색을 한 번만 하고 결과를 캐시합니다.
6. system prompt와 도구 정의를 줄입니다. 입력이 43.7K토큰이라 첫 요청마다 캐시 생성 비용이 듭니다.

## 개선1

### MCP App UI 리소스: 중복 읽기 제거와 병렬화

**문제.** `cache_apps_from_adapter()`(`runtime_agent/langgraph/mcp_apps_host.py`)가 도구마다 `for` 루프 안에서 `await client.read_resource(uri)`를 하나씩 기다렸습니다. `agent-gateway` 경유의 `korea-weather___*` 도구 3개가 같은 `ui://korea-weather/weather.html`을 가리키는데도 URI를 3번 읽었고, 이 읽기가 약 5.6초(호출당 약 1.7~2.0초)를 차지했습니다.

| 시각(UTC) | 동작 |
|---|---|
| 27.135 | gateway 연결 |
| 27.251 | `tools/list` (한 번에 전체 도구 반환) |
| 29.306 | `resources/read` 1번째, `get_metropolitan_weather` |
| 31.185 | `resources/read` 2번째, `get_short_term_forecast` |
| 32.873 | `resources/read` 3번째, `get_weather` |

**변경.**
- 도구를 리소스 URI별로 묶어, 같은 URI는 한 번만 읽고 결과를 그 URI를 쓰는 모든 도구에 등록합니다.
- 서로 다른 URI는 `asyncio.gather`로 동시에 읽습니다.
- `return_exceptions=True`로 URI 하나가 실패해도 나머지는 등록되고, 실패한 URI의 도구마다 기존과 같은 에러 로그를 남깁니다.
- `HOST_FETCHED_SERVERS`에 있는 서버는 기존처럼 URI만 등록하고 읽기를 건너뜁니다. 반환값(등록한 도구 수)과 `mcp_server`, `csp`, `mime_type` 등록 방식은 그대로입니다.

**검증.** 가짜 adapter로 도구 6개를 넣어 확인했습니다. 같은 URI의 도구 3개는 읽기 1번으로 모두 등록됐고, 다른 URI 1개는 정상 등록, 읽기가 실패하는 URI 1개는 에러 로그만 남기고 건너뛰었습니다. 각각 0.5초가 걸리는 읽기 3번이 합쳐서 0.50초에 끝나 동시 실행이 확인됐고, 기존 `test_mcp_skills.py` 12개도 통과했습니다.

**예상 효과.** `korea-weather` UI 읽기가 3번에서 1번이 되어 약 5.6초가 약 1.7~2.0초로 줄고, cold start에서 **약 3.7초가 줄 것으로 예상**합니다. 이 수치는 실제 AgentCore Runtime에서 측정한 값이 아닙니다.

### 남은 과제

- **배포와 재측정**: `runtime_agent/langgraph`는 런타임 컨테이너에 들어가므로 이미지를 다시 빌드해 배포해야 효과가 납니다. 배포하지 않았고, 개선 후 cold start도 재측정하지 않았습니다. 배포 후 `Registered MCP App UI ...` 로그가 정상으로 나오는지 확인해야 합니다(같은 MCP 클라이언트에서 `read_resource`를 동시에 호출하는 동작은 가짜 adapter로만 확인했습니다).
- **`HOST_FETCHED_SERVERS` 확대**: 웹 호스트(`application/mcp_app_resources.py`, `mcp_apps_host.py`)는 서버 이름별로 읽는 경로가 하드코딩돼 있고 `agent-gateway`는 어디에도 없습니다. 목록에 단순히 추가하면 날씨 UI가 뜨지 않으므로, gateway 도구를 원래 서버 이름(`korea-weather`)으로 매핑해 등록하는 방법 등을 포함해 검토 중입니다. 이 경우 프런트엔드가 `mcpServer` 값을 쓰는 곳도 확인해야 합니다.

## 개선2

개선1 이후 변경(workspace 디렉터리 확인 1회화, skill 중복 탐색 제거, `memory` stdio MCP를 in-process `recall_memory` 도구로 교체, `graph memory` 이름을 `conversation-map`으로 변경)을 AgentCore Runtime에 배포하고 같은 조건으로 다시 측정했습니다.

### 배포와 측정

- 런타임 `agentic_work-ONs8NHAp5u`를 v127(이미지 `20261224101658`)로 배포했고 READY가 된 뒤 측정했습니다.
- 로컬 앱에서 새 사용자(`coldstart-d2`)로 `서울 날씨?`를 첫 요청으로 보냈습니다. MCP는 `agent-gateway`, `use-vault`, `agentic-work-context`, `conversation-map`을 선택했고 Memory는 켰습니다.
- 첫 요청은 클라이언트 기준 **44초**, 같은 task의 두 번째 요청(`부산은?`)은 **12초**였습니다.
- 측정은 각 1회입니다. 개선 전 실제 브라우저 요청(약 59초, 같은 조건이 아님)과 단순 비교하면 안 됩니다. 이번에는 `use-vault`와 `agentic-work-context`가 둘 다 실패했고, 그 시도에 쓰인 시간이 결과에 섞여 있습니다.

### 런타임 로그 기준 구간 (UTC 01:27, 첫 요청)

| 구간 | 시간 | 내용 |
|---|---|---|
| 요청 수신 → agent 빌드 시작 | 약 2.1초 | artifacts·skills 디렉터리 확인은 각 1번만 로그에 남았습니다(개선 확인) |
| checkpoint 복구 + SQLite 초기화 | 약 2.9초 | 빌드 시작(`07.365`) 후 2.6초가 지나서야 S3 `404`(`09.992`)가 로그에 찍힙니다 |
| 내장 도구 준비 (SQLite 초기화 → `builtin_tools` 로그) | 약 2.2초 | 이 구간에 어떤 호출이 있는지 로그가 없어 원인 미확인입니다. `list_agent_runtimes`는 아닙니다(아래 후보 2) |
| MCP 초기화 | **약 18.2초** (12.4 → 30.5) | 가장 긴 서버가 전체를 결정했습니다 |
| skill 탐색 + 프롬프트 구성 | 약 1.0초 | 28개 skill을 한 번만 탐색했습니다(개선 확인) |
| LLM 1회차 | 약 2.5초 | `cache_creation=30170` |
| 도구 실행(날씨) + LLM 2회차 | 약 11.0초 | 도구 약 4.7초, 2회차 생성 약 6초 |

### 확인된 개선

- **`memory` stdio 서버가 사라졌습니다.** 개선 전 같은 요청에서 이 서버 하나가 약 31.4초를 썼습니다. 지금은 `recall_memory`가 내장 도구(`builtin_tools count: 13 (memory_enabled=True)`)로 등록되고 실제로 호출되어 약 4.7초에 완료됐습니다(AgentCore Memory 조회).
- **`agent-gateway` UI 읽기**: `Registered MCP App UI ...` 3건이 같은 시각(`18.321`)에 등록되고 `Cached 3 ...`이 나왔습니다. 읽기는 한 번이었습니다.
- **디렉터리·skill 중복 로그 제거**: `user artifacts dir ready`, `user skills dir ready`, `Skill discovered`가 각각 1번씩만 찍혔습니다.

### 남은 병목: `conversation-map` stdio 약 18초

- MCP 초기화 약 18.2초 동안 `agent-gateway`는 `14.655`에 끝났고, `conversation-map`이 `30.541`에야 초기화됐습니다. 이 서버가 전체 대기를 결정했습니다.
- 같은 서버를 로컬 python3.13에서 stdio로 띄워 `initialize`까지 재면 **0.38초**입니다. 모듈 import도 mcp 패키지 약 0.35초가 대부분입니다. 코드 자체가 느린 것이 아니라 **AgentCore microVM에서 Python 서브프로세스를 새로 띄우는 비용**(디스크·CPU, 동시에 도는 다른 MCP 연결)이 큽니다. 개선 전 `memory`가 31초, aws-documentation이 10~23초였던 것과 같은 패턴입니다.
- 이 서버가 하는 일은 `graph.json`을 읽는 것뿐이라 subprocess가 필요 없습니다.

### 개선 후보와 결정

1. **`conversation-map`을 in-process `@tool`로 전환** (하지 않기로 함).
   - 이번 측정에서 MCP 초기화 약 18초를 이 서버가 결정했지만, 자주 쓰는 기능이 아니고 기본 선택 MCP도 아닙니다. 선택한 사용자만 stdio 기동 비용을 내므로 현재 구조를 유지합니다.
   - 선택하지 않으면 이 비용은 없습니다. 이번 측정은 일부러 선택한 경우라 cold start 수치가 기본 구성보다 크게 나왔습니다.
   - 나중에 전환한다면 `recall_memory`와 같은 방식입니다. 사용자는 `identity_tool_interceptor.get_current_user_id()`로 읽고, 등록 조건은 Settings의 Knowledge Graph(`knowledge_graph_enabled`)로 합니다.
2. **runtime ARN 조회 결과 캐시** (적용함, 이번 cold start에는 효과 없음).
   - `mcp_config._find_agent_runtime_arn`에 프로세스 단위 캐시(`_RUNTIME_ARN_CACHE`, 키는 region+이름)를 넣었습니다. 성공한 조회만 저장하므로 일시 실패나 아직 배포되지 않은 runtime은 다음 요청에서 다시 시도합니다. `test_runtime_arn_cache.py`가 캐시 적중, region·이름별 분리, 실패 미저장을 확인하고, 캐시를 빼면 3개가 모두 실패합니다.
   - **배포된 런타임은 `list_agent_runtimes`를 호출하지 않았습니다.** 런타임 `config.json`에 `agentic_work_context_mcp_url`이 이미 들어 있어 `get_aws_context_mcp_url()`이 URL을 바로 반환합니다. 해당 시간대 로그에 `Discovered ...`나 `Error discovering ...`가 없었고 CloudWatch에도 `ListAgentRuntimes` 문자열이 없었습니다. 처음에 이 구간을 ARN 조회로 추정한 것은 틀렸습니다.
   - 따라서 캐시 효과는 `config.json`에 URL·ARN이 없는 경우(로컬 실행, 설정 누락, `llm-wiki`·`last30days` 등 이름 조회 경로)에 한정됩니다. 로컬에서 재면 조회 한 번이 0.6초입니다.
   - 실제 2.2초 구간(SQLite 초기화 `10.229` → `builtin_tools` 로그 `12.386`)은 `get_builtin_tools()`와 `memory_tool` import가 지배할 가능성이 큽니다. 로컬에서 `web_fetch_tools` import는 0.47초, `memory_tool` import는 0.47초였고 둘 다 대부분 `langchain_core` import입니다. microVM에서는 더 느릴 수 있지만 측정하지 않았습니다. 구간별 타이머 로그를 넣어 확인하는 것이 먼저입니다.
3. **S3 checkpoint 404 확인을 건너뛰기** (하지 않기로 함).
   - 처음에는 "새 session이면 S3에 객체가 없으니 404 확인을 건너뛰면 약 2.6초를 줄인다"고 적었으나 근거가 약했습니다.
   - **런타임은 새 세션인지 알 수 없습니다.** 받는 것은 `session_id`뿐이고, 새 id인지 이전 대화가 있는 id인데 microVM만 새로 뜬 것인지 구분하지 못합니다. ECS가 DynamoDB의 메시지 유무로 `is_new_session` 같은 플래그를 payload에 실을 수는 있습니다. 하지만 플래그가 틀리면(재시도로 첫 메시지가 두 번 처리되는 경우 등) checkpoint 없이 응답하고 이후 업로드가 S3의 이전 checkpoint를 덮어써 대화를 잃습니다.
   - **절약량도 작습니다.** 2.6초는 빌드 시작(`07.365`)부터 404 로그(`09.992`)까지이고, 그 안에 boto3 import, S3 클라이언트 생성, 자격 증명 조회(`Found credentials from IAM Role` `09.071`)가 들어 있습니다. 자격 증명과 클라이언트는 뒤의 Bedrock·AgentCore 호출에도 필요해서 건너뛰어도 비용이 다음 단계로 옮겨갈 뿐입니다. 404 응답 구간은 약 0.9초(`09.071` → `09.992`)입니다. 앞선 측정에서는 0.2초였습니다.
   - 위험은 크고 이득은 약 1초 이하라서 하지 않습니다. 새 세션의 404는 정상 동작입니다.
4. **`use-vault`, `agentic-work-context` 실패 원인 조사** (성능이 아니라 정상 동작 문제).
   - 둘 다 AgentCore Runtime 호출이 `401 Unauthorized`로 끝났고 `Server returned an error response`로 로드에 실패했습니다. 로컬 `ALLOW_LOCAL_AUTH_BYPASS=1` 세션에서 보낸 요청이라 사용자 JWT(`CUSTOM_JWT`)가 없어서 생긴 현상일 가능성이 큽니다. 실제 로그인 세션에서도 그런지는 확인하지 못했습니다. 이번 cold start 수치에는 이 둘이 빠져 있다는 점만 주의하면 됩니다.
5. **2회차 LLM 입력이 큼** (확인 필요, 원인 미확정).
   - 1회차 입력은 30,174토큰, 2회차는 56,066토큰이라 도구 결과 2건(`recall_memory`, `korea-weather___get_weather`)으로 약 25.9K토큰이 늘었습니다. 도구 결과 한 건의 상한은 `TOOL_RESULT_MAX_TOKENS = 10_000`이라 두 건이면 최대 약 20K가 되는데, 늘어난 양이 이보다 큽니다.
   - 클라이언트로 나간 스트림의 `tool_result.data`는 8,000자로 잘린 값이라 모델이 본 입력과 같다고 볼 수 없습니다. 그래서 각 결과가 모델에 몇 토큰으로 들어갔는지는 이번 로그만으로 분해하지 못했습니다.
   - 2회차 응답 생성에 약 6초가 걸렸고 이 구간이 cold start 이후에도 응답 시간을 좌우합니다. `recall_memory`가 반환하는 항목 수(`max_results`)와 결과 크기부터 확인하는 것이 순서입니다.

### 한계

- 측정은 로컬 앱 → 배포된 런타임 구성이고, 사용자 인증이 로컬 우회라 `use-vault`와 `agentic-work-context`가 로드되지 않았습니다. 실제 브라우저 요청과 같은 조건이 아닙니다.
- 표의 구간 시간은 로그 시각 차이이며, 구간 사이의 겹침은 반영하지 않았습니다.
- `conversation-map` 18초의 원인이 서브프로세스 기동 자체인지, 동시에 연결하는 다른 MCP와의 경합인지는 이번 측정만으로 구분하지 못했습니다. 로컬 단독 기동이 0.38초였다는 사실만 확인했습니다.
- 개선1에 적었던 `HOST_FETCHED_SERVERS`와 `aws-documentation` 관련 과제는 이번 배포에 포함되지 않았습니다.

## 측정으로 남은 부작용

- 로컬 DynamoDB(:8001)에 `coldstart-test` 사용자와 task 1건이 생겼습니다.
- AWS에는 AgentCore Memory 이벤트, S3 체크포인트(`checkpoints/.../3de4dacd-4c9d-4df4-974b-a286e676e5b3/`), CloudWatch 메트릭이 기록됐습니다.
- 로컬 `application/.session_storage/coldstart-test/` 디렉터리가 생겼습니다.

## 한계

- 측정은 각 요청 1회씩입니다. 편차는 확인하지 못했습니다.
- microVM 기동 시간은 요청 전송 시각과 런타임 첫 로그 시각의 차이로 추정한 값이라, 네트워크 구간이 포함됩니다.
