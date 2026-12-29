# AgentCore Optimizations 검토

2026-12-29 기준 AWS 공식 문서를 검토한 내용입니다. 문서와 코드를 읽고 운영 데이터를 조회해 정리했으며, AWS 리소스를 생성·변경하지는 않았습니다. 이후 평가 session 분리, evaluator 목록 수정, tool description recommendation을 실행했으며 결과는 [적용 검토](#agentic-work-적용-검토)에 있습니다.

## 요약

- AgentCore Optimizations는 운영 중인 agent의 trace로 **문제를 찾고(Insights), 개선안을 만들고(Recommendations), 실제 트래픽으로 검증(A/B test)** 하는 기능입니다. [AgentCore Evaluations](https://docs.aws.amazon.com/bedrock-agentcore/latest/devguide/optimization.html) 위에서 동작합니다.
- 모델을 학습시키지 않습니다. 바뀌는 대상은 **system prompt, tool description, model ID 같은 설정**이며, A/B test의 target 방식을 쓰면 코드 변경도 비교할 수 있습니다.
- AgentCore Runtime 밖(Lambda, EKS, ECS 등)의 agent도 사용할 수 있습니다.
- 서울 리전을 포함해 [지원 리전](https://docs.aws.amazon.com/bedrock-agentcore/latest/devguide/agentcore-regions.html)이 넓습니다. 중국과 GovCloud는 지원하지 않습니다.
- agentic-work는 Runtime, tracing, online evaluation이 이미 있습니다. **먼저 평가 session 단위를 고쳐야 합니다.** ([적용 검토](#agentic-work-적용-검토))

## 전체 흐름

```text
agent trace (CloudWatch)
   │
   ▼
Insights ──► Recommendation ──► Configuration bundle ──► Gateway
(실패 원인)    (prompt/tool        (설정 버전)              │
               설명 개선안)                               ├─ A/B test (검증)
                                                          └─ Gateway rule (승자 적용)
```

콘솔의 "How it works" 그림에 있는 항목은 다음과 같습니다.

| 콘솔 항목 | 역할 | 필수 여부 |
| --- | --- | --- |
| Insights | 여러 session에서 반복되는 실패 패턴과 원인을 찾습니다. | 선택 |
| Recommendation | 개선된 system prompt 또는 tool description을 생성합니다. | 선택 |
| Configuration bundle | prompt, model ID, tool description을 버전으로 관리합니다. 버전은 변경할 수 없습니다. | 선택 |
| Rules | 조건에 따라 bundle 버전이나 target을 지정합니다. | A/B test 후 승자 적용에 사용 |
| A/B test | control과 treatment에 트래픽을 나누고 통계적 유의성을 계산합니다. | 선택 |
| Gateways dynamic routing | A/B test와 rule에 따라 Gateway가 요청을 보냅니다. | A/B test에 필수 |

각 기능은 따로 쓸 수 있습니다. 예를 들어 Recommendation만 받아서 코드에 직접 반영해도 됩니다.

## 사전 준비

[Optimization prerequisites](https://docs.aws.amazon.com/bedrock-agentcore/latest/devguide/optimization-prereqs.html) 기준입니다.

1. AgentCore Runtime에 배포하고 observability를 켠 agent, 또는 지원 framework와 AgentCore Observability를 구성한 agent
2. CloudWatch **Transaction Search** 활성화
3. CloudWatch Logs에 쌓인 session telemetry (호출 후 2~5분 뒤에 반영)
4. boto3(Python 3.10 이상), `bedrock-agentcore` SDK 1.8 이상
5. CLI를 쓰는 경우 `npm install -g @aws/agentcore`

IAM 권한은 `bedrock-agentcore`의 `*ConfigurationBundle*`, `*Recommendation*`, `*ABTest*` 작업과 CloudWatch Logs 조회 권한이 필요합니다.

## 사용 방법

### 1. Insights: 실패 패턴 찾기

`Builtin.FailureAnalysis` evaluator가 실패한 session을 모아 원인(root cause)과 수정 제안을 만듭니다.

| 방식 | 설명 | 용도 |
| --- | --- | --- |
| Online | 실시간 트래픽을 sampling해 계속 갱신합니다. | 상시 모니터링 |
| Batch | 지정한 기간이나 session을 한 번 분석합니다. | 배포 후 점검, 장애 조사 |

계정·리전마다 있는 **Agent Insight Store**는 기본값이 `DISABLED`입니다. Online insights는 먼저 켜야 합니다. ([Insights prerequisites](https://docs.aws.amazon.com/bedrock-agentcore/latest/devguide/insights-prerequisites.html))

```bash
agentcore --region us-west-2 eval insight-store update \
  --id default-insight-store --enablement-status ENABLED
```

Batch 분석 예시입니다. ([Insights in batch evaluation](https://docs.aws.amazon.com/bedrock-agentcore/latest/devguide/batch-evaluations-insights.html))

```python
import boto3

client = boto3.client("bedrock-agentcore", region_name="us-west-2")

response = client.start_batch_evaluation(
    batchEvaluationName="MyFailureAnalysis",
    evaluators=[
        {"evaluatorId": "Builtin.FailureAnalysis"},
        {"evaluatorId": "Builtin.GoalSuccessRate"},
    ],
    dataSourceConfig={
        "cloudWatchLogs": {
            "serviceNames": ["<service-name>"],
            "logGroupNames": ["<log-group-name>"],
            "filterConfig": {
                "timeRange": {
                    "startTime": "2026-12-01T00:00:00Z",
                    "endTime": "2026-12-29T00:00:00Z",
                }
            },
        }
    },
)
# get_batch_evaluation(batchEvaluationId=...)의 insightResults에서 결과를 확인합니다.
```

AWS 블로그와 FAQ에는 failure 외에 user intent, execution summary(trajectory) 분석도 소개되어 있습니다. 다만 현재 개발자 가이드의 batch insights 표에는 `Builtin.FailureAnalysis`만 있으므로, 나머지는 콘솔에서 제공 여부를 확인해야 합니다.

### 2. Recommendations: 개선안 생성

| 유형 | 입력 | evaluator |
| --- | --- | --- |
| `SYSTEM_PROMPT_RECOMMENDATION` | 현재 prompt + trace | 필수, 정확히 1개 |
| `TOOL_DESCRIPTION_RECOMMENDATION` | 현재 tool 이름·설명 + trace | 불필요 |

Trace는 CloudWatch Logs, inline span, batch evaluation, online evaluation 중에서 지정합니다.

Evaluator가 최적화 방향을 결정합니다. ([System prompt recommendation](https://docs.aws.amazon.com/bedrock-agentcore/latest/devguide/recommendations-system-prompt.html))

- 완료할 작업이 분명한 agent: `Builtin.GoalSuccessRate`
- 대화 품질이 중요한 agent: `Builtin.Helpfulness`
- 도메인 기준이 있는 경우: custom evaluator (숫자 점수를 반환해야 함)

`Builtin.FailureAnalysis`는 숫자 점수가 아니므로 최적화 기준으로 쓸 수 없습니다.

```python
from datetime import datetime, timedelta, timezone

now = datetime.now(timezone.utc)

response = client.start_recommendation(
    name="my_prompt_rec",
    type="SYSTEM_PROMPT_RECOMMENDATION",
    recommendationConfig={
        "systemPromptRecommendationConfig": {
            "systemPrompt": {"text": "<현재 system prompt>"},
            "agentTraces": {
                "cloudwatchLogs": {
                    "logGroupArns": ["<log-group-arn>"],
                    "serviceNames": ["<service-name>"],
                    "startTime": now - timedelta(days=7),
                    "endTime": now,
                }
            },
            "evaluationConfig": {
                "evaluators": [
                    {"evaluatorArn": "arn:aws:bedrock-agentcore:::evaluator/Builtin.GoalSuccessRate"}
                ]
            },
        }
    },
)

# 비동기 작업입니다. status가 COMPLETED가 될 때까지 조회합니다.
result = client.get_recommendation(recommendationId=response["recommendationId"])
```

결과에는 `recommendedSystemPrompt`와 `explanation`이 있습니다. LLM이 생성한 것이므로 **검토하고 테스트한 뒤 적용**해야 합니다.

Tool description은 `toolDescriptionRecommendationConfig`에 `toolName`과 설명 목록을 전달합니다. 비슷한 tool 사이의 선택 혼동을 줄이는 방향으로 설명을 다시 씁니다. ([Tool description recommendation](https://docs.aws.amazon.com/bedrock-agentcore/latest/devguide/recommendations-tool-description.html))

### 3. Configuration bundle: 설정 분리

```bash
agentcore eval config-bundle create \
  --name customerSupportControl \
  --components '{
    "<runtime-arn>": {
      "configuration": {
        "system_prompt": "You are a helpful customer support assistant."
      }
    }
  }' --json
```

Gateway가 요청의 W3C baggage header에 bundle ARN과 버전을 넣고, agent는 SDK로 읽습니다. ([Use configuration bundles at runtime](https://docs.aws.amazon.com/bedrock-agentcore/latest/devguide/configuration-bundles-runtime.html))

```python
from bedrock_agentcore.runtime import BedrockAgentCoreContext

config = BedrockAgentCoreContext.get_config_bundle()  # bundle이 없으면 {}
system_prompt = config.get("system_prompt", DEFAULT_SYSTEM_PROMPT)
```

Tool description은 MCP target의 경우 Gateway가 `tools/list` 응답에서 바꿔 주므로 agent 코드를 수정하지 않아도 됩니다.

### 4. A/B test: 실제 트래픽으로 검증

| 방식 | 비교 대상 | Online evaluation 설정 |
| --- | --- | --- |
| [Configuration bundle](https://docs.aws.amazon.com/bedrock-agentcore/latest/devguide/ab-testing-config-bundle.html) | 같은 runtime, 다른 bundle 버전 | 1개 공유 |
| [Target-based](https://docs.aws.amazon.com/bedrock-agentcore/latest/devguide/ab-testing-target-based.html) | 다른 endpoint (코드, framework, model 변경) | variant마다 1개 |

순서는 다음과 같습니다.

1. Gateway에 agent를 HTTP target으로 등록합니다.
2. Online evaluation 설정을 만듭니다. 테스트 중에는 sampling 100%를 권장합니다.
3. A/B test를 생성합니다. 기본적으로 바로 시작됩니다.
4. Gateway URL로 트래픽을 보냅니다. 같은 session ID는 항상 같은 variant로 갑니다.
5. 결과를 조회합니다. p-value < 0.05이면 유의한 차이입니다.
6. Test를 중지하고, 승자를 Gateway rule로 적용합니다.

```bash
agentcore eval ab-test config-based run \
  --name customerSupportPromptTest \
  --gateway <gateway-id> \
  --control '{"config-bundle":"<control-id>","bundle-version":"<version-id>"}' \
  --treatment '{"config-bundle":"<treatment-id>","bundle-version":"<version-id>"}' \
  --online-eval <online-eval-config-id> \
  --treatment-weight 20

agentcore eval ab-test get  --id <ab-test-id>
agentcore eval ab-test stop --id <ab-test-id>
```

결과는 session이 끝났다고 판단되는 idle timeout이 지난 뒤 약 15분 안에 나타납니다.

**Test를 중지하면 트래픽은 기본 설정으로 돌아갑니다.** Treatment가 이겼다면 rule을 만들어야 반영됩니다.

```bash
aws bedrock-agentcore-control create-gateway-rule \
  --gateway-identifier <gateway-id> \
  --priority 100 \
  --conditions '[{"matchPaths":{"anyOf":["/customer-support/*"]}}]' \
  --actions '[{"configurationBundle":{"staticOverride":{"bundleArn":"<arn>","bundleVersion":"<version-id>"}}}]'
```

Bundle이나 Gateway를 삭제할 때는 rule을 먼저 삭제해야 합니다.

## 비용과 제한

### 비용

[AgentCore 요금](https://aws.amazon.com/bedrock/agentcore/pricing/) 기준입니다.

- Insights, Recommendations 자체는 무료이며, 함께 사용한 Evaluations 비용이 발생합니다.
- A/B test는 사용한 Gateway, Runtime, Evaluations 비용이 발생합니다.
- Online evaluation은 sampling 비율에 비례해 비용이 늘어납니다.

### 주요 quota

[AgentCore quotas](https://docs.aws.amazon.com/bedrock-agentcore/latest/devguide/bedrock-agentcore-limits.html) 기준입니다.

| 항목 | 값 |
| --- | --- |
| Recommendation당 sampling session | 20 |
| Recommendation prompt 길이 | 20,000자 |
| 동시 실행 recommendation / batch evaluation | 각 5 (조정 가능) |
| Batch evaluation당 session | 500 (조정 가능) |
| Gateway당 A/B test | 1 |
| A/B test variant | control 1 + treatment 1 |

## agentic-work 적용 검토

2026-12-29에 코드를 읽고, us-west-2의 평가 설정과 최근 7일 CloudWatch 데이터를 조회(읽기 전용)한 결과입니다.

### 결론

- 기반은 대부분 갖춰져 있습니다. **새로 만들기보다 평가가 제대로 되도록 고치는 것이 먼저입니다.**
- 가장 큰 문제는 session 단위입니다. 사용자 한 명의 모든 태스크가 평가에서 **하나의 session**으로 묶입니다.
- Insights와 Recommendation은 이 문제를 고친 뒤 진행하고, A/B test는 지금은 권장하지 않습니다.

### 이미 갖춰진 것

| 항목 | 상태 |
| --- | --- |
| Hosting | AgentCore Runtime, `BedrockAgentCoreApp` 사용 ([agent.py](./runtime_agent/langgraph/agent.py)) |
| Tracing | ADOT와 LangChain instrumentation, `opentelemetry-instrument` 실행 ([Dockerfile](./runtime_agent/langgraph/Dockerfile)) |
| Transaction Search | 설치 시 활성화 ([observability.py](./runtime_agent/langgraph/observability.py)) |
| Online evaluation | `ACTIVE`, sampling 10%, idle timeout 5분 ([evaluation.py](./runtime_agent/langgraph/evaluation.py)) |
| Evaluator | FailureAnalysis, GoalSuccessRate, Helpfulness, ToolSelectionAccuracy |
| Agent Insight Store | `ENABLED`, `ACTIVE` |

### 현재 데이터 (최근 7일)

| 항목 | 값 |
| --- | --- |
| Trace에 기록된 session ID | 15개 |
| 평가 결과가 있는 session | 3개 |
| GoalSuccessRate | 평균 0.89 (19건) |
| Helpfulness | 평균 0.80 (56건) |
| ToolSelectionAccuracy | 평균 0.89 (170건) |
| 평가 오류 | 12건 |
| 조회된 Agent Insight | 0건 |

점수는 3개 session에서 나온 값이므로 agent 전체의 품질로 보기 어렵습니다.

### 해결할 문제

#### 1. Session 단위가 사용자입니다 (배포 완료)

`invoke_agent_runtime`의 `runtimeSessionId`에는 사용자 ID에서 만든 값이 들어갑니다. ([agentcore_client.py](./application/agentcore_client.py), [runtime-session-id.md](./runtime-session-id.md)) 평가는 trace의 `session.id`로 session을 묶으므로, 한 사용자의 태스크가 계속 쌓입니다.

실제 평가 오류에도 나타납니다.

- `Failure analysis input token budget exceeded: estimated 1803544 tokens, maximum 800000 tokens`
- `the size of all spans in the session exceeds the maximum limit`

`runtimeSessionId`는 S3 mount의 사용자 격리 경계이므로 **바꾸면 안 됩니다.** 대신 trace의 `session.id`만 태스크 ID(payload의 `runtime_session_id`)로 바꿨습니다.

**코드 반영과 배포 (2026-12-29)**

- [trace_session.py](./runtime_agent/langgraph/trace_session.py)가 `session.id` baggage를 설정하고, 이미 열려 있는 현재 span의 값도 바꿉니다.
- [agent.py](./runtime_agent/langgraph/agent.py)는 identity token 검증 뒤 태스크 ID가 정해지면 이를 호출합니다.
- [test_trace_session.py](./runtime_agent/langgraph/test_trace_session.py)와 로컬 ADOT 실행에서, streaming 응답의 span과 log record에 태스크 ID가 붙고 동시 요청끼리 섞이지 않는 것을 확인했습니다.

배포 후 확인 (runtime version 159, 테스트 호출 1회):

- LangChain, Starlette, S3, Bedrock span은 task uuid로 기록됐습니다.
- AgentCore 서비스가 남기는 `AgentCore.Runtime.Invoke` span은 사용자 단위 header 값으로 남았습니다.

아직 확인할 사항:

- 위 header 값의 span이 별도 session으로 평가되는지 확인합니다.
- 태스크 하나가 긴 경우에도 평가 한도를 넘지 않는지 확인합니다.
- CloudWatch GenAI Observability의 session 집계가 태스크 기준으로 바뀌는지 확인합니다.

#### 2. 설치를 다시 실행하면 FailureAnalysis가 빠집니다 (코드 반영)

운영 설정에는 `Builtin.FailureAnalysis`가 있었지만 [evaluation.py](./runtime_agent/langgraph/evaluation.py)의 `DEFAULT_EVALUATORS`에는 없었습니다. installer는 기존 설정을 이 목록으로 덮어쓰므로 목록에 추가했습니다.

#### 3. session ID가 없는 trace가 많습니다

trace 1,251개 중 980개에 `session.id`가 없었고, 이들의 최상위 span 이름은 모두 `InternalOperation`입니다. health check 같은 호출로 보이지만 확인하지 않았습니다.

### 단계별 적용

**1단계: 평가 정상화**

- 문제 1은 배포했고, 문제 2는 코드에 반영했습니다.
- 검증 기간에는 sampling을 10%에서 100%로 올립니다. Evaluations 비용이 늘어납니다.
- [Dockerfile](./runtime_agent/langgraph/Dockerfile)의 `opentelemetry-instrumentation-langchain`에 `>=0.55.0`을 지정합니다.
- 완료 기준: 태스크별로 session이 나뉘고, 한도 초과 오류가 없어야 합니다.

**2단계: Insights 확인**

새 session이 쌓인 뒤 Agent Insight를 확인합니다. 기존 데이터는 session ID가 바뀌지 않습니다.

```bash
agentcore eval insight list --application-name agentic_work.DEFAULT
```

**3단계: Recommendation**

| 대상 | 적용 위치 |
| --- | --- |
| Tool description | [langgraph_agent.py](./runtime_agent/langgraph/langgraph_agent.py) 등의 `@tool` 설명 |
| System prompt 고정 부분 | [skill.py](./runtime_agent/langgraph/skill.py)의 `SKILL_SYSTEM_PROMPT`, `SKILL_USAGE_GUIDE` |

System prompt는 `build_skill_prompt()`가 경로와 skill 목록을 넣고 `chat.py`가 지침을 덧붙여 만듭니다. 전체를 최적화 결과로 바꾸면 이 동적 내용이 사라지므로 **고정 부분만 대상으로 합니다.** 결과는 검토 후 코드에 직접 반영합니다.

**4단계: Batch evaluation으로 회귀 확인**

대표 질문 dataset으로 변경 전후의 세 가지 점수를 비교합니다.

**5단계: Configuration bundle (필요할 때)**

`BedrockAgentCoreApp`을 사용하므로 `get_config_bundle()`을 바로 쓸 수 있습니다. 고정 prompt 부분을 bundle 값으로 바꾸도록 구현합니다.

```python
overrides = BedrockAgentCoreContext.get_config_bundle()
skill_system_prompt = overrides.get("skill_system_prompt", SKILL_SYSTEM_PROMPT)
```

- system prompt가 `_cached_system_prompt`에 cache되므로, bundle 값은 요청마다 적용되어야 합니다.
- runtime 실행 role에 `bedrock-agentcore:GetConfigurationBundleVersion` 권한을 추가합니다.
- Gateway의 tool description override는 Gateway를 거치는 MCP tool에만 적용됩니다.

**6단계: A/B test (보류)**

- variant는 runtime session ID로 고정되므로 **사용자 단위**로 배정됩니다. 7일간 session ID가 15개인 수준에서는 유의한 결과를 얻기 어렵습니다.
- 1단계처럼 `session.id`를 바꾸면 배정 단위(사용자)와 평가 단위(태스크)가 달라집니다. 통계 해석과 variant 귀속을 먼저 확인해야 합니다.
- 현재 ECS가 runtime을 직접 호출하므로, Gateway의 runtime target을 거치도록 바꿔야 합니다. identity token 검증과 streaming도 다시 확인해야 합니다.

### Tool description recommendation 실행 결과 (2026-12-29)

최근 7일 trace로 코드에 정의된 tool 17개를 대상으로 실행했습니다.

| 대상 | 결과 |
| --- | --- |
| 17개 전체 | 실패: prompt attack protection이 차단 |
| [web_fetch_tools.py](./runtime_agent/langgraph/web_fetch_tools.py) 4개 | 성공 |
| `recall_memory` ([memory_tool.py](./runtime_agent/langgraph/memory_tool.py)) | 성공 |
| `get_skill_instructions` | 실패: prompt attack protection이 차단 |
| Ops Agent 3개 | 실패: `start_ops_investigation`, `get_ops_investigation`이 sampling된 trace에 없음 |
| [langgraph_agent.py](./runtime_agent/langgraph/langgraph_agent.py) 8개 | 실패: `grep`, `view_image`가 sampling된 trace에 없음 |

반영한 내용:

| Tool | 추가한 설명 |
| --- | --- |
| `get_markdown` | 웹 검색으로 URL을 찾은 뒤 전체 내용이 필요할 때 사용 |
| `get_markdown_summary` | 사용자가 URL을 주면 검색이나 코드 실행 대신 `get_markdown` 계열 사용 |
| `get_raw_text` | HTML 페이지에는 `get_markdown` 계열 사용 |
| `get_rendered_html` | bot 차단 등으로 빈 결과가 올 수 있음 |
| `recall_memory` | 사용자 언어로 여러 키워드 검색, 결과가 없으면 다시 호출하지 않음 |

제안 중 "web search를 함께 호출"과 "memory를 선제적으로 호출"은 호출 수를 늘릴 수 있어 제외했습니다.

분석은 일부 trace만 봅니다. 최근 7일에 65회 호출된 `get_markdown_summary`를 호출된 적이 없다고 설명했으므로, 결과의 근거는 실제 trace와 대조해야 합니다.

### 판단

**1단계를 먼저 진행하는 것을 권장합니다.** 코드 변경이 작고, 이후 단계가 모두 이 데이터에 의존합니다. Recommendation은 session을 최대 20개만 sampling하므로, session이 태스크 단위여야 쓸 만한 입력이 됩니다.

## 확인이 필요한 사항

- 기능별 GA/preview 상태: 출시 블로그는 preview로 안내했고, 일부 SDK 기능에도 preview 표시가 있습니다.
- 데이터 처리 리전: Evaluations는 cross-region inference를 사용할 수 있으므로, 데이터 위치 제약이 있으면 [문서](https://docs.aws.amazon.com/bedrock-agentcore/latest/devguide/cross-region-inference.html)를 확인해야 합니다.
- Agent Insight가 0건인 이유 (평가 오류, sampling, 실패 없음 중 무엇인지)
- 한국어 session에 대한 Insights와 Recommendation의 품질
- Trace에 메시지 내용이 저장되므로(`OTEL_INSTRUMENTATION_GENAI_CAPTURE_MESSAGE_CONTENT=true`), log group의 접근 권한과 보존 기간

## 참고 자료

- [AgentCore optimization 개요](https://docs.aws.amazon.com/bedrock-agentcore/latest/devguide/optimization.html)
- [How it works](https://docs.aws.amazon.com/bedrock-agentcore/latest/devguide/optimization-how-it-works.html)
- [A/B testing](https://docs.aws.amazon.com/bedrock-agentcore/latest/devguide/ab-testing.html)
- [Gateway rules](https://docs.aws.amazon.com/bedrock-agentcore/latest/devguide/gateway-rules.html)
- [Track agent failures with continuous insights](https://aws.amazon.com/blogs/machine-learning/track-agent-failures-with-continuous-insights-in-amazon-bedrock-agentcore/)
- [Introducing agent quality optimization in AgentCore](https://aws.amazon.com/blogs/machine-learning/introducing-agent-quality-optimization-in-agentcore-now-in-preview/)
