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

## 측정으로 남은 부작용

- 로컬 DynamoDB(:8001)에 `coldstart-test` 사용자와 task 1건이 생겼습니다.
- AWS에는 AgentCore Memory 이벤트, S3 체크포인트(`checkpoints/.../3de4dacd-4c9d-4df4-974b-a286e676e5b3/`), CloudWatch 메트릭이 기록됐습니다.
- 로컬 `application/.session_storage/coldstart-test/` 디렉터리가 생겼습니다.

## 한계

- 측정은 각 요청 1회씩입니다. 편차는 확인하지 못했습니다.
- microVM 기동 시간은 요청 전송 시각과 런타임 첫 로그 시각의 차이로 추정한 값이라, 네트워크 구간이 포함됩니다.
