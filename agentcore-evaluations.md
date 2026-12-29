# AgentCore Evaluations

[Amazon Bedrock AgentCore Evaluations](https://docs.aws.amazon.com/bedrock-agentcore/latest/devguide/evaluations.html)는 agent의 trace를 읽어 응답과 도구 사용의 품질을 점수로 만드는 관리형 평가 서비스입니다. 이 문서는 agentic-work에서 Evaluations를 **왜 쓰는지**와 **어떻게 쓰는지**를 정리합니다.

## 왜 쓰는가

### 로그와 metric으로는 품질을 알 수 없습니다

Observability는 agent가 무엇을 했는지 보여 줍니다. 호출이 성공했고 지연 시간이 정상이어도, 답이 틀렸거나 엉뚱한 도구를 골랐을 수 있습니다. 2026-12-29에 task session 5개를 분석했을 때 목표 달성률(GoalSuccessRate)은 1.0이었지만, 2개 session에서는 실패가 발견됐습니다. 그래서 하나의 지표만 보지 않고 관점이 다른 evaluator를 함께 씁니다.

| 단계 | 기능 | 답하는 질문 |
| --- | --- | --- |
| 관찰 | Observability | agent가 무엇을 했는가? |
| 측정 | **Evaluations** | 얼마나 잘했는가? |
| 개선 | Optimizations | 무엇을 고치고, 고친 것이 더 나은가? |

### 사용하는 상황

| 상황 | 알고 싶은 것 |
| --- | --- |
| system prompt, model, 도구 설명을 바꿀 때 | 변경 전보다 나아졌는가, 다른 품질이 나빠지지 않았는가 |
| 운영 중 | 품질이 떨어지는 session이 있는가 |
| 문제 신고를 받았을 때 | 해당 session에서 어느 단계가 잘못됐는가 |
| 개선안을 만들 때 | [Optimizations](./agentcore-optimizations.md)의 Insights, Recommendation, A/B test에 쓸 근거 |

### 직접 만들지 않고 관리형을 쓰는 이유

- Runtime의 OpenTelemetry trace를 그대로 사용하므로 평가용 코드를 agent에 넣지 않습니다.
- built-in evaluator는 판정 prompt와 모델이 준비되어 있습니다.
- 운영 트래픽을 sampling해 자동으로 채점합니다.

점수는 LLM judge의 판단이므로 정답이 아닙니다. 낮은 점수나 실패 분석은 해당 trace를 열어 확인한 뒤에 고칩니다.

## 동작 방식

```mermaid
flowchart LR
    Agent["agent<br/>(AgentCore Runtime)"] --> Trace["OpenTelemetry trace<br/>(CloudWatch)"]
    Trace --> Eval["Evaluations<br/>(evaluator)"]
    Eval --> Result["점수와 판정 이유<br/>(CloudWatch Logs)"]
    Result --> Opt["Optimizations"]
```

### 평가 단위

| 단위 | 평가 대상 | 예 |
| --- | --- | --- |
| Session | 대화 전체 | `Builtin.GoalSuccessRate` |
| Trace | 요청 1건의 응답 | `Builtin.Helpfulness` |
| Tool call | 도구 호출 1건 | `Builtin.ToolSelectionAccuracy` |

session은 trace의 `session.id`로 묶습니다.

### 평가 방식

| 방식 | 언제 실행되는가 | 용도 |
| --- | --- | --- |
| On-demand | API 또는 CLI로 즉시 | 특정 session 확인, 개발 중 검증 |
| Batch | 지정한 기간이나 session을 비동기로 한 번 | 변경 전후 비교, 회귀 확인 |
| Online | 운영 session을 sampling해 자동으로 | 지속 모니터링 |

## 어떤 evaluator를 쓰는가

agentic-work의 online evaluation은 다음 4개를 씁니다. ([evaluation.py](./runtime_agent/langgraph/evaluation.py)의 `DEFAULT_EVALUATORS`)

| Evaluator | 확인하는 것 |
| --- | --- |
| `Builtin.GoalSuccessRate` | 사용자의 목표를 달성했는가 |
| `Builtin.Helpfulness` | 응답이 도움이 되는가 |
| `Builtin.ToolSelectionAccuracy` | 알맞은 도구를 골랐는가 |
| `Builtin.FailureAnalysis` | 어떤 실패가 있었는가. 점수는 **높을수록 나쁩니다** |

필요에 따라 추가합니다.

| 알고 싶은 것 | Evaluator |
| --- | --- |
| 지시를 따랐는가 | `Builtin.InstructionFollowing` |
| 근거에 충실한가 | `Builtin.Faithfulness` |
| 도구에 올바른 값을 넣었는가 | `Builtin.ToolParameterAccuracy` |
| 알맞은 skill을 고르고 지침을 따랐는가 | `Builtin.SkillSelectionAccuracy`, `Builtin.SkillInstructionFollowing` |
| 기대한 순서로 도구를 호출했는가 | `Builtin.Trajectory*` (기대 순서 필요) |
| 업무 고유의 기준 | [Custom evaluator](https://docs.aws.amazon.com/bedrock-agentcore/latest/devguide/custom-evaluators.html) (LLM judge 또는 Lambda 코드) |

형식 검사나 규칙 확인처럼 답이 정해진 항목은 Lambda 코드 evaluator가 적합합니다. 기대 응답 같은 정답(ground truth)을 참조하는 custom evaluator는 online 평가에 쓸 수 없습니다.

## 어떻게 쓰는가

### 1. 준비

1. CloudWatch **Transaction Search**를 켭니다.
2. agent를 OpenTelemetry로 계측합니다. agentic-work는 [Dockerfile](./runtime_agent/langgraph/Dockerfile)에서 ADOT와 LangChain instrumentation을 설치하고 `opentelemetry-instrument`로 실행합니다.
3. 메시지 내용을 평가할 수 있도록 `OTEL_INSTRUMENTATION_GENAI_CAPTURE_MESSAGE_CONTENT=true`를 설정합니다.
4. 평가용 IAM 역할을 만듭니다.

installer가 위 항목을 설정합니다.

```bash
cd runtime_agent/langgraph
python3 installer.py
```

이 명령은 이미지 빌드와 Runtime 갱신까지 수행합니다. 메시지 내용이 trace에 저장되므로 log group의 접근 권한과 보존 기간을 확인합니다.

### 2. 평가 session 맞추기

agentic-work의 `runtimeSessionId`는 사용자별 고정값(S3 mount 경계)입니다. 그대로 두면 한 사용자의 모든 task가 session 하나가 되어 평가 한도를 넘습니다. [trace_session.py](./runtime_agent/langgraph/trace_session.py)는 trace의 `session.id`만 task uuid로 바꿉니다. **아래 명령의 session ID에는 task uuid를 넣습니다.**

### 3. On-demand: session 하나 확인하기

agent를 호출하고 2~5분 뒤에 실행합니다. `Evaluate` API는 session ID만 받지 않으므로, span과 log record를 CloudWatch에서 조회해 전달합니다. 한 번에 evaluator 1개를 실행합니다.

```python
import json
import time

import boto3

REGION = "us-west-2"
SESSION_ID = "<task-uuid>"
LOG_GROUPS = ["aws/spans", "/aws/bedrock-agentcore/runtimes/<runtime-id>-DEFAULT"]

logs = boto3.client("logs", region_name=REGION)
client = boto3.client("bedrock-agentcore", region_name=REGION)


def query(log_group: str) -> list[dict]:
    now = int(time.time())
    query_id = logs.start_query(
        logGroupName=log_group,
        startTime=now - 48 * 3600,
        endTime=now,
        queryString=(
            f'fields @message | filter @message like "{SESSION_ID}" '
            "and ispresent(traceId) | limit 10000"
        ),
    )["queryId"]
    while True:
        result = logs.get_query_results(queryId=query_id)
        if result["status"] not in ("Scheduled", "Running"):
            break
        time.sleep(2)
    return [
        json.loads(field["value"])
        for row in result["results"]
        for field in row
        if field["field"] == "@message"
    ]


spans = [record for group in LOG_GROUPS for record in query(group)]

for evaluator in ("Builtin.GoalSuccessRate", "Builtin.Helpfulness"):
    response = client.evaluate(
        evaluatorId=evaluator,
        evaluationInput={"sessionSpans": spans},
    )
    for item in response["evaluationResults"]:
        print(evaluator, item.get("value"), item.get("label"), item.get("errorMessage"))
        print("  ", item.get("explanation"))
```

특정 요청만 평가하려면 `evaluationTarget={"traceIds": ["<trace-id>"]}`를 추가합니다.

### 4. Batch: 변경 전후 비교하기

1. 대표 질문을 정해 변경 전 agent를 호출하고 task uuid를 기록합니다.
2. batch evaluation을 실행합니다.
3. agent를 변경해 배포한 뒤 **같은 질문**으로 다시 호출하고 실행합니다.
4. evaluator별 평균과, 점수가 달라진 session을 비교합니다.

```python
client = boto3.client("bedrock-agentcore", region_name="us-west-2")

batch = client.start_batch_evaluation(
    batchEvaluationName="before_prompt_change",  # 계정 안에서 중복되지 않는 이름
    evaluators=[
        {"evaluatorId": "Builtin.GoalSuccessRate"},
        {"evaluatorId": "Builtin.Helpfulness"},
        {"evaluatorId": "Builtin.ToolSelectionAccuracy"},
    ],
    dataSourceConfig={"cloudWatchLogs": {
        "serviceNames": ["agentic_work.DEFAULT"],
        "logGroupNames": ["/aws/bedrock-agentcore/runtimes/<runtime-id>-DEFAULT"],
        "filterConfig": {"sessionIds": ["<task-uuid-1>", "<task-uuid-2>"]},
    }},
)

while True:
    job = client.get_batch_evaluation(batchEvaluationId=batch["batchEvaluationId"])
    if job["status"] in ("COMPLETED", "COMPLETED_WITH_ERRORS", "FAILED", "STOPPED"):
        break
    time.sleep(20)

for summary in job["evaluationResults"].get("evaluatorSummaries", []):
    print(summary["evaluatorId"], summary.get("statistics"))
```

session이 적으면 평균은 참고값으로만 봅니다.

### 5. Online: 운영 모니터링

installer가 설정을 만들거나 갱신합니다.

| 항목 | 값 |
| --- | --- |
| 설정 이름 | `agentic_work_langgraph_online_eval` |
| Sampling | 10% |
| Session idle timeout | 5분 |
| Data source | Runtime log group, service `agentic_work.DEFAULT` |
| 결과 log group | `/aws/bedrock-agentcore/evaluations/results/<config-id>` |

- session이 5분 동안 idle이면 채점합니다.
- sampling 10%이므로 호출한 session에 점수가 없을 수 있습니다. 검증 기간에는 비율을 올립니다. 비용이 늘어나며, installer를 다시 실행하면 10%로 돌아갑니다.
- 설정 값은 [evaluation.py](./runtime_agent/langgraph/evaluation.py)에서 바꿉니다.
- installer는 `Builtin.FailureAnalysis` evaluator만 설정합니다. `insights` 항목(실패, 사용자 의도, 실행 요약), 반복 주기(`clusteringConfig`), Agent Insight Store 활성화는 설정하지 않습니다.

## 결과 확인

콘솔의 **Amazon Bedrock AgentCore > Evaluations** 또는 CloudWatch Logs Insights에서 확인합니다. 결과 log group에서 다음 query를 실행합니다.

```text
filter ispresent(attributes.gen_ai.evaluation.name)
| stats avg(attributes.gen_ai.evaluation.score.value) as avg_score,
        count(*) as n,
        count_distinct(attributes.session.id) as sessions,
        count(attributes.error.type) as errors
  by attributes.gen_ai.evaluation.name
```

다음 순서로 읽습니다.

1. **표본 수**를 먼저 봅니다. session이 몇 개 안 되면 평균으로 agent 품질을 판단하지 않습니다.
2. **오류 수**를 봅니다. 채점에 실패한 항목은 평균에 반영되지 않습니다.
3. **낮은 점수의 session**을 골라 판정 이유와 trace를 확인합니다.
4. 원인을 고친 뒤 batch evaluation으로 다시 비교합니다.

반복되는 실패 패턴은 [Insights](./agentcore-optimizations.md#generate-insights)로 묶어 봅니다. 점수가 쌓여도 Insights의 모든 분석이 자동으로 생성되지는 않으며, batch 또는 online 설정의 `insights` 항목을 지정해야 합니다.

## 비용과 한도

### 비용

[AgentCore 요금](https://aws.amazon.com/bedrock/agentcore/pricing/) 기준입니다.

- evaluator마다 평가 작업 단위로 과금합니다.
- built-in evaluator는 판정 모델의 입력, 출력 token 비용이 더해집니다.
- custom evaluator의 모델 추론이나 Lambda 비용은 별도로 청구됩니다.
- online, on-demand, batch의 요율은 같습니다.

비용은 session 수, evaluator 수, trace 길이에 따라 늘어납니다. 2026-12-30에 task session 하나를 on-demand로 평가했을 때 입력 token은 Helpfulness 3건에 약 64,000개, GoalSuccessRate 1건에 약 34,000개였습니다.

### 주요 한도

[AgentCore quotas](https://docs.aws.amazon.com/bedrock-agentcore/latest/devguide/bedrock-agentcore-limits.html) 기준입니다. 값은 바뀔 수 있습니다.

| 항목 | 값 |
| --- | --- |
| 평가 1건의 입력 token | 200,000 |
| On-demand 1회의 span / payload | 20,000개 / 200 MB |
| On-demand 1회의 evaluator | 1개 |
| Online 설정 1개의 evaluator | 25개 |

## 문제 해결

| 증상 | 확인할 것 |
| --- | --- |
| 결과가 없음 | sampling 대상인지, idle timeout이 지났는지, Transaction Search가 켜져 있는지 |
| `no spans with supported scope` | LangChain instrumentation이 적용됐는지 |
| `none of the spans contain the required workflow` | agent span이 없는 session인지. agentic-work에서는 `AgentCore.Runtime.Invoke` span만 남는 사용자 단위 session에서 발생합니다. |
| token budget 또는 span 크기 초과 | `session.id`가 task 단위인지 |
| 판정에 메시지 내용이 없음 | content capture 설정 |

## 참고 자료

- [AgentCore Evaluations](https://docs.aws.amazon.com/bedrock-agentcore/latest/devguide/evaluations.html)
- [Create online evaluation](https://docs.aws.amazon.com/bedrock-agentcore/latest/devguide/create-online-evaluations.html)
- [Create evaluator](https://docs.aws.amazon.com/bedrock-agentcore/latest/devguide/create-evaluator.html)
- [Insights in batch evaluation](https://docs.aws.amazon.com/bedrock-agentcore/latest/devguide/batch-evaluations-insights.html)
