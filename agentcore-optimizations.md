# AgentCore Optimization

Amazon Bedrock [AgentCore optimization](https://docs.aws.amazon.com/bedrock-agentcore/latest/devguide/optimization.html)은 운영 중인 agent의 품질을 데이터로 개선하는 기능입니다. agent trace로 실패 패턴을 찾고, system prompt와 tool description 같은 설정의 개선안을 만든 뒤, 실험으로 검증합니다.

이 문서는 2026-12-29 기준 AWS 공식 문서와 agentic-work의 Runtime, tracing, online evaluation을 기준으로 적용 방향을 정리합니다. 평가 session 분리, insights와 recommendation 실행 결과는 [적용 검토](#agentic-work-적용-검토)에 있습니다.

## 요약

- AgentCore Optimizations는 운영 중인 agent의 trace로 **문제를 찾고(Insights), 개선안을 만들고(Recommendations), 실제 트래픽으로 검증(A/B test)** 하는 기능입니다. [AgentCore Evaluations](https://docs.aws.amazon.com/bedrock-agentcore/latest/devguide/optimization.html) 위에서 동작합니다.
- 모델을 학습시키지 않습니다. 바뀌는 대상은 **system prompt, tool description, model ID 같은 설정**이며, A/B test의 target 방식을 쓰면 코드 변경도 비교할 수 있습니다.
- AgentCore Runtime 밖(Lambda, EKS, ECS 등)의 agent도 사용할 수 있습니다.
- 서울 리전을 포함해 [지원 리전](https://docs.aws.amazon.com/bedrock-agentcore/latest/devguide/agentcore-regions.html)이 넓습니다. 중국과 GovCloud는 지원하지 않습니다.
- agentic-work는 Runtime, tracing, online evaluation이 이미 있습니다. 평가 session을 task 단위로 고친 뒤 insights와 recommendation을 실행했고, A/B test는 아직 실행할 수 없습니다. ([적용 검토](#agentic-work-적용-검토))

## 전체 흐름

```mermaid
flowchart TD
    Trace["agent trace (CloudWatch)"]
    Insights["Insights<br/>(실패 원인)"]
    Rec["Recommendation<br/>(prompt/tool 설명 개선안)"]
    Bundle["Configuration bundle<br/>(설정 버전)"]
    Gateway["Gateway"]
    AB["A/B test (검증)"]
    Rule["Gateway rule (승자 적용)"]

    Trace --> Insights
    Insights --> Rec
    Rec --> Bundle
    Bundle --> Gateway
    Gateway --> AB
    Gateway --> Rule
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

## Generate insights

### 목적

운영 session 여러 개를 한 번에 분석해 **반복되는 실패 패턴, 근본 원인, 수정 제안**을 찾습니다. 점수만으로는 알 수 없는 "왜 실패했는가"를 알려 주므로, 무엇을 고칠지 정하는 첫 단계입니다. 목표를 달성한 session에서도 절차 위반을 찾아낼 수 있습니다.

### 사용법

| 방식 | 설명 | 용도 |
| --- | --- | --- |
| Online | 실시간 트래픽을 sampling해 계속 분석합니다. | 상시 모니터링 |
| Batch | 지정한 기간이나 session을 한 번 분석합니다. | 배포 후 점검, 장애 조사 |

1. Observability와 Transaction Search를 켜고 trace가 쌓였는지 확인합니다(호출 후 2~5분 뒤 반영).
2. Online 방식은 계정·리전의 **Agent Insight Store**(기본값 `DISABLED`)를 먼저 켭니다. ([Insights prerequisites](https://docs.aws.amazon.com/bedrock-agentcore/latest/devguide/insights-prerequisites.html))
3. 콘솔의 **Generate insights** 버튼 또는 API로 실행합니다.
4. 결과의 영향 session 수와 root cause를 보고, 실제 trace와 대조합니다.

```bash
agentcore --region us-west-2 eval insight-store update \
  --id default-insight-store --enablement-status ENABLED
```

### 코드: batch 실행과 결과 조회

```python
import time
import boto3

client = boto3.client("bedrock-agentcore", region_name="us-west-2")

batch = client.start_batch_evaluation(
    batchEvaluationName="my_insights",
    evaluators=[
        {"evaluatorId": "Builtin.FailureAnalysis"},
        {"evaluatorId": "Builtin.GoalSuccessRate"},
    ],
    dataSourceConfig={
        "cloudWatchLogs": {
            "serviceNames": ["<service-name>"],
            "logGroupNames": ["<log-group-name>"],
            "filterConfig": {"sessionIds": ["<session-id>"]},  # 기간은 timeRange로 지정
        }
    },
)
batch_id = batch["batchEvaluationId"]

while True:
    job = client.get_batch_evaluation(batchEvaluationId=batch_id)
    if job["status"] in ("COMPLETED", "COMPLETED_WITH_ERRORS", "FAILED", "STOPPED"):
        break
    time.sleep(10)

for insight in job.get("insightResults", []):
    print(insight["name"], insight["affectedSessionCount"])
    for cause in insight.get("rootCauses", []):
        print(" -", cause["name"], "->", cause.get("suggestedFix"))

# Agent Insight Store에 저장된 결과
client.list_agent_insights(batchEvaluationId=batch_id)
```

`Builtin.FailureAnalysis`의 점수는 **높을수록 나쁩니다**(실패가 발견된 비율). AWS 블로그에는 user intent, execution summary 분석도 소개되어 있지만, 이 문서에서는 failure analysis만 실행했습니다. Online 방식은 online evaluation 설정에 evaluator를 넣어 사용합니다.

### agentic-work 실행 결과 (2026-12-29)

배포 전의 작은 session 10개를 분석했습니다. 10개 모두 완료됐고, GoalSuccessRate는 1.0이었지만 session의 60%에서 실패가 발견됐습니다.

| 발견 사항 | 영향 session | 조치 |
| --- | --- | --- |
| 한국 날씨에서 skill 지침 로드를 건너뜀 | 2 | `SKILL_USAGE_GUIDE` 보강 |
| system prompt가 요구하는 `recall_memory` 호출 누락 | 2 | `MEMORY_RECALL_GUIDANCE` 보강 |
| 서로 다른 회사의 memory 기록을 섞음 | 1 | `MEMORY_RECALL_GUIDANCE` 보강 |
| 키워드 검색 한 번으로 tool이 없다고 판단 | 1 | tool search 안내 보강 |
| `invoke_agent` span이 오류이고 응답이 비어 있음 | 1 | 미조치. runtime 코드 확인 필요 |

Session 수가 적으므로 비율은 참고값입니다.

## Create recommendation

### 목적

실제 trace와 목표 evaluator를 근거로 **system prompt 또는 tool description의 개선안**을 만듭니다. Insights가 "무엇이 문제인가"를 알려 준다면, recommendation은 "문장을 어떻게 바꿀 것인가"를 제안합니다. 설정을 자동으로 바꾸지는 않습니다.

### 사용법

| 유형 | 입력 | evaluator |
| --- | --- | --- |
| `SYSTEM_PROMPT_RECOMMENDATION` | 현재 prompt + trace | 필수, 정확히 1개 |
| `TOOL_DESCRIPTION_RECOMMENDATION` | 현재 tool 이름·설명 + trace | 불필요 |

1. 최적화할 대상을 정합니다. 동적으로 조립되는 prompt는 고정 부분만 넣습니다.
2. Trace 원천을 고릅니다: CloudWatch Logs, inline span, batch evaluation, online evaluation.
3. System prompt라면 evaluator를 고릅니다. 작업 완료가 중요하면 `Builtin.GoalSuccessRate`, 대화 품질이 중요하면 `Builtin.Helpfulness`를 씁니다. `Builtin.FailureAnalysis`는 최적화 기준으로 쓸 수 없습니다.
4. 콘솔의 **Create recommendation** 버튼 또는 API로 실행합니다.
5. 개선안과 `explanation`을 검토하고, 필요한 부분만 적용한 뒤 테스트합니다.

### 코드: system prompt

Batch evaluation 결과를 trace 원천으로 쓰는 예입니다. ([System prompt recommendation](https://docs.aws.amazon.com/bedrock-agentcore/latest/devguide/recommendations-system-prompt.html))

```python
rec = client.start_recommendation(
    name="my_prompt_rec",
    type="SYSTEM_PROMPT_RECOMMENDATION",
    recommendationConfig={
        "systemPromptRecommendationConfig": {
            "systemPrompt": {"text": "<현재 system prompt>"},
            "agentTraces": {
                "batchEvaluation": {"batchEvaluationArn": job["batchEvaluationArn"]}
            },
            "evaluationConfig": {"evaluators": [
                {"evaluatorArn": "arn:aws:bedrock-agentcore:::evaluator/Builtin.Helpfulness"}
            ]},
        }
    },
)

while True:
    got = client.get_recommendation(recommendationId=rec["recommendationId"])
    if got["status"] in ("COMPLETED", "FAILED"):
        break
    time.sleep(10)

result = got["recommendationResult"]["systemPromptRecommendationResult"]
print(result.get("recommendedSystemPrompt"), result.get("explanation"))
```

### 코드: tool description

CloudWatch Logs를 trace 원천으로 쓰는 예입니다. ([Tool description recommendation](https://docs.aws.amazon.com/bedrock-agentcore/latest/devguide/recommendations-tool-description.html))

```python
from datetime import datetime, timedelta, timezone

now = datetime.now(timezone.utc)

client.start_recommendation(
    name="my_tool_desc_rec",
    type="TOOL_DESCRIPTION_RECOMMENDATION",
    recommendationConfig={
        "toolDescriptionRecommendationConfig": {
            "toolDescription": {"toolDescriptionText": {"tools": [
                {"toolName": "get_markdown", "toolDescription": {"text": "<현재 설명>"}},
            ]}},
            "agentTraces": {"cloudwatchLogs": {
                "logGroupArns": ["<aws/spans ARN>", "<runtime log group ARN>"],
                "serviceNames": ["<service-name>"],
                "startTime": now - timedelta(days=7),
                "endTime": now,
            }},
        }
    },
)
```

### agentic-work 실행 결과 (2026-12-29)

System prompt와 tool description을 대상으로 7건을 실행해 3건이 성공하고 4건이 실패했습니다. 제안은 설정에 자동으로 적용되지 않으므로, 검토한 뒤 선별해 코드에 반영했습니다.

| 유형 | 대상 | 결과 |
| --- | --- | --- |
| System prompt | 고정 부분 1,637자 | 성공 |
| Tool description | [web_fetch_tools.py](./runtime_agent/langgraph/web_fetch_tools.py) 4개 | 성공 |
| Tool description | `recall_memory` ([memory_tool.py](./runtime_agent/langgraph/memory_tool.py)) | 성공 |
| Tool description | 코드에 정의한 tool 17개 전체 | 실패: prompt attack protection이 차단 |
| Tool description | `get_skill_instructions` | 실패: prompt attack protection이 차단 |
| Tool description | Ops Agent 3개 | 실패: `start_ops_investigation`, `get_ops_investigation`이 sampling된 trace에 없음 |
| Tool description | [langgraph_agent.py](./runtime_agent/langgraph/langgraph_agent.py) 8개 | 실패: `grep`, `view_image`가 sampling된 trace에 없음 |

### System prompt 제안

`SKILL_SYSTEM_PROMPT`, `SKILL_USAGE_GUIDE`, memory 지침, tool search 안내를 넣고, batch evaluation과 `Builtin.Helpfulness`로 실행했습니다.

| 제안 | 제안 근거 | 처리 | 리뷰 |
| --- | --- | --- | --- |
| 모든 질문(단순 인사 포함)에서 `recall_memory`를 먼저 호출 | 점수가 가장 낮은 trace(0.75)는 호출하지 않았고, 가장 높은 trace(0.915)는 시작하자마자 호출 | 반영. Memory 설정이 꺼진 경우를 위해 `MEMORY_RECALL_GUIDANCE`에만 넣음 | **재검토 필요.** 모든 요청에 호출이 하나 늘고, 근거는 trace 몇 건의 점수 차이입니다. |
| 파일 쓰기·외부 전송·삭제 전에 승인 받기 | 설명에 구체적인 실패 사례가 없음 | 제외 | Gmail·Calendar의 "확인 없이 실행" 지침과 충돌합니다. |
| 번역 결과에 한국어 설명 추가 | 영어로만 번역한 trace 1건 | 제외 | 근거가 적습니다. |
| 링크의 `Expires` 값 숨기기 | 유효시간을 안내한 trace 1건 | 제외 | Insights에서 확인된 문제가 아닙니다. |

`recall_memory` 제안의 문장은 다음과 같습니다.

```text
사용자 입력을 받으면 즉시 recall_memory(action="retrieve", query=<사용자 질문>)를 호출하여 사용자 맥락을 확인한다.
```

### Tool description 제안

| Tool | 제안 | 처리 | 리뷰 |
| --- | --- | --- | --- |
| `get_markdown` | 웹 읽기의 기본 도구로 쓰고, 검색으로 URL을 찾은 뒤 본문이 필요할 때 사용 | 반영 | 검색 후 본문을 읽는 순서가 명확해집니다. |
| `get_markdown_summary` | URL을 읽거나 요약할 때 검색이나 코드 실행보다 먼저 사용 | 반영. `get_markdown`도 함께 안내 | 도구 이름만으로 URL 읽기 용도를 알기 어려워 필요한 설명입니다. |
| `get_raw_text` | JSON, XML, CSV 같은 원문 파일에 사용하고 HTML은 `get_rendered_html` 사용 | 수정해 반영. HTML은 `get_markdown` 계열로 안내 | 본문 읽기는 Markdown 도구가 알맞습니다. |
| `get_rendered_html` | bot 차단 등으로 빈 결과가 올 수 있음. 웹 검색을 함께 사용 | 앞 부분만 반영 | 검색 병행은 호출 수를 늘립니다. |
| `recall_memory` | 사용자 언어로 여러 키워드 검색, 빈 결과면 재호출하지 않음. 다른 도구와 함께 선제적으로 호출 | 선제 호출을 빼고 반영 | 선제 호출은 호출 수를 늘립니다. |

제안의 설명(`explanation`)은 일부 trace만 분석한 결과입니다. `get_markdown_summary`가 한 번도 호출되지 않았다고 설명했지만, 최근 7일에 65회 호출됐습니다. 근거는 실제 trace와 대조해야 합니다.

### 테스트 케이스 검토 (2026-12-30)

DynamoDB의 과거 질문을 바탕으로 [50개 케이스](./evaluation_tests/testcases.csv)를 만들고 [run_tests.py](./evaluation_tests/run_tests.py)로 배포된 runtime(version 162)을 호출했습니다. 모델은 Claude 5.5 Haiku, 사용자는 테스트 전용 `eval-test`이고 memory는 껐습니다.

통과 기준은 응답 여부, 기대한 tool 호출, 기대 키워드입니다. **답변 품질 평가는 아닙니다.**

```bash
cd evaluation_tests
python3 make_cases.py   # testcases.csv 생성
python3 run_tests.py    # results.csv 생성
```

| 분류 | 케이스 | 첫 실행 통과 | AWS 문서 케이스 수정 후 |
| --- | --- | --- | --- |
| 일반 대화 | 9 | 9 | 9 |
| 날씨 | 4 | 4 | 4 |
| AWS 문서 | 13 | 0 | 13 |
| 웹 검색 | 8 | 7 | 7 |
| URL 요약 | 10 | 10 | 10 |
| YouTube | 2 | 2 | 2 |
| Skill | 2 | 2 | 2 |
| Tool 사용 | 2 | 1 | 1 |
| 합계 | 50 | 35 | 48 |

| 실패 | 원인 | 판단 |
| --- | --- | --- |
| AWS 문서 13건 | 케이스에 MCP 서버 이름을 `aws documentation`으로 적었습니다. runtime이 인식하는 이름은 `aws-document`입니다. | 케이스 오류. 이름을 고쳐 13건만 다시 실행해 모두 통과 |
| TC34 (Claude artifact 설명) | 검색하지 않고 모델 지식으로 답변 | 최신 기능 질문에 검색하지 않은 점은 확인 대상 |
| TC49 (현재 시각) | tool 호출 없이 시각을 답변 | 답변에 시각이 포함됐으므로 기대 tool 조건이 지나쳤을 가능성 |

`aws documentation`은 이전 이름이며, 2026-12-30에 조회한 DynamoDB의 task 303개에 저장돼 있습니다(`aws-document`는 4개). 현재 코드에서 이 이름을 `aws-document`로 바꾸는 처리는 찾지 못했습니다. 이런 task를 다시 사용하면 AWS 문서 tool 없이 답할 수 있으므로, 화면에서 선택값이 어떻게 전달되는지 확인이 필요합니다.

#### Recommendation 반영 내용과의 관계

- URL 요약 10건은 모두 통과했고 `get_markdown_summary`나 `get_markdown`을 사용했습니다. 반영 전 결과가 없어 설명 변경의 효과라고 판단할 수는 없습니다.
- Memory를 껐으므로 `recall_memory` 제안의 효과는 확인하지 않았습니다. 켰을 때와 껐을 때의 점수와 지연 시간을 비교해야 합니다.
- 응답 시간의 중앙값은 약 22초이고, 가장 오래 걸린 케이스는 YouTube 정리(약 650초)입니다.

### 결과

Recommendation에서 제공하는 Prompt 수정 결과입니다.

<img width="1440" height="543" alt="image" src="https://github.com/user-attachments/assets/579cd9c6-bcb1-43d7-9376-a7fb41b114e8" />



## Create an A/B test

### 목적

개선안이 **실제 트래픽에서 더 나은지** 통계적으로 확인합니다. Gateway가 session을 control과 treatment로 나누고, online evaluation 점수를 비교해 p-value를 계산합니다.

| 방식 | 비교 대상 | Online evaluation 설정 |
| --- | --- | --- |
| [Configuration bundle](https://docs.aws.amazon.com/bedrock-agentcore/latest/devguide/ab-testing-config-bundle.html) | 같은 runtime, 다른 bundle 버전 (prompt, model ID, tool 설명) | 1개 공유 |
| [Target-based](https://docs.aws.amazon.com/bedrock-agentcore/latest/devguide/ab-testing-target-based.html) | 다른 runtime endpoint (코드, framework, model 변경) | variant마다 1개 |

### 사용법

1. Gateway에 agent runtime을 HTTP target으로 등록합니다.
2. Online evaluation 설정을 만듭니다. 테스트 중에는 sampling 100%를 권장합니다.
3. 콘솔의 **Create A/B test** 버튼 또는 API로 생성합니다. IAM role이 필요합니다.
4. Gateway URL로 트래픽을 보냅니다. 같은 runtime session ID는 항상 같은 variant로 갑니다.
5. 결과를 조회합니다. p-value < 0.05이면 유의한 차이입니다.
6. Test를 중지하고, 승자를 Gateway rule로 적용합니다.

Gateway당 A/B test는 1개이고, variant는 control 1개와 treatment 1개입니다.

### 코드: configuration bundle

Bundle을 만들고, agent가 SDK로 읽습니다. Gateway가 요청의 W3C baggage header에 bundle ARN과 버전을 넣습니다. ([Use configuration bundles at runtime](https://docs.aws.amazon.com/bedrock-agentcore/latest/devguide/configuration-bundles-runtime.html))

```bash
agentcore eval config-bundle create \
  --name customerSupportControl \
  --components '{"<runtime-arn>": {"configuration": {"system_prompt": "You are a helpful assistant."}}}' \
  --json
```

```python
from bedrock_agentcore.runtime import BedrockAgentCoreContext

config = BedrockAgentCoreContext.get_config_bundle()  # bundle이 없으면 {}
system_prompt = config.get("system_prompt", DEFAULT_SYSTEM_PROMPT)
```

### 코드: A/B test 생성, 조회, 중지

```python
test = client.create_ab_test(
    name="myPromptTest",
    gatewayArn="<gateway-arn>",
    roleArn="<ab-test-role-arn>",
    evaluationConfig={"onlineEvaluationConfigArn": "<online-eval-arn>"},
    variants=[
        {"name": "C", "weight": 80, "variantConfiguration": {"configurationBundle": {
            "bundleArn": "<control-bundle-arn>", "bundleVersion": "<version-id>"}}},
        {"name": "T1", "weight": 20, "variantConfiguration": {"configurationBundle": {
            "bundleArn": "<treatment-bundle-arn>", "bundleVersion": "<version-id>"}}},
    ],
    enableOnCreate=True,
)

result = client.get_ab_test(abTestId=test["abTestId"])
for metric in result.get("results", {}).get("evaluatorMetrics", []):
    for v in metric["variantResults"]:
        print(metric["evaluatorArn"], v["variantName"], v["sampleSize"],
              v["mean"], v.get("pValue"), v["isSignificant"])

client.update_ab_test(abTestId=test["abTestId"], executionStatus="STOPPED")
```

Target-based 방식은 variant의 `variantConfiguration`을 `{"target": {"name": "<gateway-target>"}}`로 지정하고, `evaluationConfig`에 `perVariantOnlineEvaluationConfig`를 씁니다. Target은 다음과 같이 등록합니다.

```python
control = boto3.client("bedrock-agentcore-control", region_name="us-west-2")
control.create_gateway_target(
    gatewayIdentifier="<gateway-id>",
    name="agent-control",
    targetConfiguration={"http": {"agentcoreRuntime": {
        "arn": "<runtime-arn>", "qualifier": "<endpoint-name>"}}},
)
```

결과는 session idle timeout이 지난 뒤 약 15분 안에 나타납니다. **Test를 중지하면 트래픽은 기본 설정으로 돌아갑니다.** 승자를 반영하려면 rule을 만듭니다. Bundle이나 Gateway를 삭제할 때는 rule을 먼저 삭제합니다.

```bash
aws bedrock-agentcore-control create-gateway-rule \
  --gateway-identifier <gateway-id> \
  --priority 100 \
  --conditions '[{"matchPaths":{"anyOf":["/customer-support/*"]}}]' \
  --actions '[{"configurationBundle":{"staticOverride":{"bundleArn":"<arn>","bundleVersion":"<version-id>"}}}]'
```

### agentic-work 적용 판단 (2026-12-29)

**아직 실행할 수 없습니다.**

| 필요한 것 | 현재 상태 |
| --- | --- |
| Runtime을 HTTP target으로 둔 Gateway | 없음. 기존 `agent-gateway`는 MCP용 |
| Gateway를 거치는 호출 | ECS가 runtime을 직접 호출 |
| Variant 배정 단위 | `runtimeSessionId`가 사용자 단위라 배정이 사용자별로 고정 |
| 표본 | 최근 2시간의 task session이 2개 |
| Configuration bundle | 없음. agent가 bundle을 읽는 코드도 없음 |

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

2026-12-29에 코드를 읽고 us-west-2의 평가 설정과 CloudWatch 데이터를 조회한 결과입니다. 아래 "현재 데이터"는 수정 전에 조회한 값입니다.

### 결론

- 기반은 대부분 갖춰져 있습니다. **새로 만들기보다 평가가 제대로 되도록 고치는 것이 먼저입니다.**
- 가장 큰 문제였던 session 단위(사용자 한 명의 모든 태스크가 하나의 session)는 수정해 배포했습니다.
- Batch insights와 recommendation을 실행했고 prompt 수정은 배포했습니다(runtime version 160). A/B test는 지금은 권장하지 않습니다.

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
- [Dockerfile](./runtime_agent/langgraph/Dockerfile)의 `opentelemetry-instrumentation-langchain>=0.55.0` 지정은 배포했습니다(runtime version 161).
- 완료 기준: 태스크별로 session이 나뉘고, 한도 초과 오류가 없어야 합니다.

**2단계: Insights 확인**

배포 전의 작은 session으로 batch insights를 실행했습니다([결과](#generate-insights)). 새 task 단위 session이 더 쌓이면 다시 실행해 비교합니다.

**3단계: Recommendation**

| 대상 | 적용 위치 | 상태 |
| --- | --- | --- |
| Tool description | `@tool` 설명 | 5개 선별 반영, 배포 |
| System prompt 고정 부분 | [skill.py](./runtime_agent/langgraph/skill.py), [tool_search.py](./runtime_agent/langgraph/tool_search.py) | 배포 (runtime version 160) |

System prompt는 `build_skill_prompt()`가 경로와 skill 목록을 넣고 `chat.py`가 지침을 덧붙여 만듭니다. 전체를 최적화 결과로 바꾸면 이 동적 내용이 사라지므로 **고정 부분만 대상으로 합니다.** 관련 테스트 32개가 통과했습니다. 점수 개선 여부는 아직 측정하지 않았습니다.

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

### 판단

다음 순서는 **새 session 축적 → batch insights와 evaluation 재실행 → 수정 전 결과와 비교**입니다. A/B test는 session이 충분히 쌓이고 Gateway 경로를 만들 이유가 생길 때 검토합니다.

## 확인이 필요한 사항

- 기능별 GA/preview 상태: 출시 블로그는 preview로 안내했고, 일부 SDK 기능에도 preview 표시가 있습니다.
- 데이터 처리 리전: Evaluations는 cross-region inference를 사용할 수 있으므로, 데이터 위치 제약이 있으면 [문서](https://docs.aws.amazon.com/bedrock-agentcore/latest/devguide/cross-region-inference.html)를 확인해야 합니다.
- `invoke_agent` span이 오류이고 응답이 비어 있던 원인
- 한국어 session에 대한 Insights와 Recommendation의 품질
- Trace에 메시지 내용이 저장되므로(`OTEL_INSTRUMENTATION_GENAI_CAPTURE_MESSAGE_CONTENT=true`), log group의 접근 권한과 보존 기간




## 참고 자료

- [AgentCore optimization 개요](https://docs.aws.amazon.com/bedrock-agentcore/latest/devguide/optimization.html)
- [How it works](https://docs.aws.amazon.com/bedrock-agentcore/latest/devguide/optimization-how-it-works.html)
- [A/B testing](https://docs.aws.amazon.com/bedrock-agentcore/latest/devguide/ab-testing.html)
- [Gateway rules](https://docs.aws.amazon.com/bedrock-agentcore/latest/devguide/gateway-rules.html)
- [Track agent failures with continuous insights](https://aws.amazon.com/blogs/machine-learning/track-agent-failures-with-continuous-insights-in-amazon-bedrock-agentcore/)
- [Introducing agent quality optimization in AgentCore](https://aws.amazon.com/blogs/machine-learning/introducing-agent-quality-optimization-in-agentcore-now-in-preview/)
