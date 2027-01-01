# AWS Ops Agent 만들기와 agentic-work 연결 (A2A)

AWS Ops Agent(구 AWS DevOps Agent)를 만들고, agentic-work의 LangGraph agent가 A2A 1.0으로 호출하도록 연결하는 방법입니다. 2026-12-27 기준입니다.

## 전체 흐름

```mermaid
sequenceDiagram
  participant U as 사용자
  participant W as Web UI (ECS)
  participant A as LangGraph agent (AgentCore Runtime)
  participant O as AWS Ops Agent (Agent Space)
  U->>W: "ECS가 정상이야?"
  W->>A: invoke_agent_runtime
  A->>A: LLM이 ask_ops_agent tool 선택
  A->>O: POST /a2a/message:stream (SigV4, chat)
  O->>O: 리소스·로그 조회
  O-->>A: SSE 이벤트 (진행 상황과 답변)
  A-->>W: 답변 스트리밍
  W-->>U: 답변 표시
```

| 단계 | 내용 |
|---|---|
| 0 | [Ops Agent 만들기](#0단계-ops-agent-만들기) |
| 1 | [발견: Agent Card 조회](#1단계-발견-agent-card-조회) |
| 2 | [인증: SigV4와 IAM](#2단계-인증-sigv4와-iam) |
| 3 | [요청: 메시지 전송](#3단계-요청-메시지-전송) |
| 4 | [작업 추적: Task 상태](#4단계-작업-추적-task-상태) |
| 5 | [결과: Artifact 읽기](#5단계-결과-artifact-읽기) |
| 6 | [@tool로 구현](#6단계-tool로-구현) |
| 7 | [배포](#7단계-배포) |
| 8 | [확인](#8단계-확인) |

## 0단계. Ops Agent 만들기

Ops Agent는 직접 코드를 배포하는 agent가 아니라 AWS가 운영하는 agent입니다. **Agent Space**를 만들고 조회 권한을 가진 IAM Role을 연결하면 만들어집니다. A2A 서버는 별도 설정 없이 제공됩니다.

| 만드는 것 | 역할 |
|---|---|
| Agent Space Role | Ops Agent가 리소스와 로그를 조회할 때 사용 |
| Operator Role | 운영자 Web App에서 사용 |
| Agent Space | agent의 작업 범위 |
| 계정 연결 (`monitor`) | 어느 계정을 볼지 지정 |
| Operator App | 운영자용 Web UI |

아래 `create_ops_agent.py`는 `aws-ops-agent` 저장소 `installer.py`의 핵심만 옮긴 것입니다. 이미 Space가 있으면 실행하지 마세요. 이 계정에는 `my-ops-space`가 있습니다.

```python
import json
import time

import boto3

REGION = "us-east-1"          # Agent Space 리전
NAME = "my-ops-space"

iam = boto3.client("iam")
ops = boto3.client("devops-agent", region_name=REGION)
account = boto3.client("sts").get_caller_identity()["Account"]


def trust(actions):
    return {"Version": "2012-10-17", "Statement": [{
        "Effect": "Allow",
        "Principal": {"Service": "aidevops.amazonaws.com"},
        "Action": actions,
        "Condition": {
            "StringEquals": {"aws:SourceAccount": account},
            "ArnLike": {"aws:SourceArn": f"arn:aws:aidevops:{REGION}:{account}:agentspace/*"},
        },
    }]}


def create_role(name, actions, policy):
    arn = iam.create_role(
        RoleName=name, AssumeRolePolicyDocument=json.dumps(trust(actions)))["Role"]["Arn"]
    iam.attach_role_policy(RoleName=name, PolicyArn=f"arn:aws:iam::aws:policy/{policy}")
    return arn


space_role = create_role(f"DevOpsAgentRole-AgentSpace-{NAME}",
                         ["sts:AssumeRole"], "AIDevOpsAgentAccessPolicy")
iam.put_role_policy(
    RoleName=f"DevOpsAgentRole-AgentSpace-{NAME}",
    PolicyName="AllowCreateServiceLinkedRoles",
    PolicyDocument=json.dumps({"Version": "2012-10-17", "Statement": [{
        "Effect": "Allow", "Action": "iam:CreateServiceLinkedRole",
        "Resource": f"arn:aws:iam::{account}:role/aws-service-role/"
                    "resource-explorer-2.amazonaws.com/AWSServiceRoleForResourceExplorer"}]}))
operator_role = create_role(f"DevOpsAgentRole-WebappAdmin-{NAME}",
                            ["sts:AssumeRole", "sts:TagSession"], "AIDevOpsOperatorAppAccessPolicy")
time.sleep(15)  # IAM 전파 대기

space_id = ops.create_agent_space(
    name=NAME, description="Account-wide operations monitoring",
    awsSourceMode="standalone")["agentSpace"]["agentSpaceId"]
ops.associate_service(
    agentSpaceId=space_id, serviceId="aws",
    configuration={"aws": {"assumableRoleArn": space_role,
                           "accountId": account, "accountType": "monitor"}})
ops.validate_aws_associations(agentSpaceId=space_id)
ops.enable_operator_app(agentSpaceId=space_id, authFlow="iam",
                        operatorAppRoleArn=operator_role)
print("agent_space_id =", space_id)
```

출력된 `agent_space_id`를 6단계의 설정에 씁니다. Skill 등록, Entra 로그인, AgentCore 조회 권한 추가는 `aws-ops-agent` 저장소의 README를 참고하세요.

## 1단계. 발견: Agent Card 조회

A2A 클라이언트는 먼저 상대의 **Agent Card**를 읽어 주소, 전송 방식, 기능, 인증 방식을 확인합니다.

```python
import httpx2

card = httpx2.get(
    "https://connect.aidevops.us-east-1.api.aws/.well-known/agent-card.json").json()

print(card["name"], card["version"], card["capabilities"])
for i in card["supportedInterfaces"]:
    print(i["protocolBinding"], i["protocolVersion"], i["tenant"], i["url"])
print([s["id"] for s in card["skills"]], list(card["securitySchemes"]))
```

| 항목 | Ops Agent의 값 |
|---|---|
| 전송 방식 | `HTTP+JSON` |
| 프로토콜 버전 | `1.0` |
| tenant | `chat`, `investigation` |
| 인증 | `bearer`, `sigv4` |
| 스트리밍 / push 알림 | 지원 / 미지원 |

agentic-work의 tool은 주소와 tenant가 고정이므로 호출할 때마다 카드를 읽지는 않습니다. 카드는 연동을 만들거나 점검할 때 확인합니다.

## 2단계. 인증: SigV4와 IAM

AgentCore Runtime은 IAM Role로 실행되므로 토큰을 보관할 필요가 없는 **SigV4**를 씁니다. 서명의 서비스 이름은 `aidevops`입니다. 기존 [agentcore_sigv4_auth.py](runtime_agent/langgraph/agentcore_sigv4_auth.py)를 서비스 이름만 바꿔 재사용합니다.

```python
auth = AgentCoreSigV4Auth("us-east-1", service="aidevops")
headers = {"A2A-Version": "1.0", "X-Agent-Space-Id": space_id}
```

| 헤더 | 뜻 |
|---|---|
| `A2A-Version: 1.0` | 필수. 없으면 HTTP 400 |
| `X-Agent-Space-Id` | SigV4에서 필수. 대상 Space 지정 |
| `Authorization` | SigV4 서명이 자동으로 추가 |

Runtime Role에는 [installer.py](runtime_agent/langgraph/installer.py)의 `create_bedrock_agentcore_invoke_policy`가 아래 권한을 추가합니다. `ops_agent_space_id`가 설정된 경우에만 들어가며 그 Space 하나로 제한됩니다.

```json
{
  "Sid": "CallAwsOpsAgent",
  "Effect": "Allow",
  "Action": [
    "aidevops:CreateChat",
    "aidevops:SendMessage",
    "aidevops:CreateBacklogTask",
    "aidevops:GetBacklogTask",
    "aidevops:ListBacklogTasks"
  ],
  "Resource": ["arn:aws:aidevops:us-east-1:<ACCOUNT_ID>:agentspace/<AGENT_SPACE_ID>"]
}
```

## 3단계. 요청: 메시지 전송

`chat`은 `POST /a2a/message:stream`, `investigation`은 `POST /a2a/message:send`로 Message를 보냅니다. `chat`을 `message:send`로 보내면 답을 기다리는 동안 약 5분에 연결이 끊긴 사례가 있어 스트리밍을 씁니다.

```json
{
  "tenant": "chat",
  "message": {
    "messageId": "9f1c2d3e-...",
    "role": "ROLE_USER",
    "parts": [{ "text": "us-west-2의 service-for-agentic-work ECS가 정상이야?" }]
  }
}
```

| 필드 | 뜻 |
|---|---|
| `tenant` | `chat`은 바로 답변, `investigation`은 비동기 조사 |
| `messageId` | 클라이언트가 만드는 고유 ID |
| `role` | 요청은 `ROLE_USER` |
| `parts` | 내용. Ops Agent는 text를 받음 |
| `taskId` | 이전 채팅을 이어갈 때만 |

Ops Agent는 agentic-work의 대화 내용을 모르므로 질문에 리소스 이름, 리전, 시간 범위를 넣어야 합니다.

## 4단계. 작업 추적: Task 상태

`investigation`의 응답은 **Task**이고, `chat`의 응답은 SSE 이벤트입니다.

| tenant | 첫 응답 | 다음 할 일 |
|---|---|---|
| `chat` | `task` 이벤트 (`TASK_STATE_WORKING`) | `statusUpdate`를 `TASK_STATE_COMPLETED`까지 읽기 |
| `investigation` | `TASK_STATE_WORKING` | 5~8분 뒤 `GET /a2a/tasks/{id}?tenant=investigation` |

```mermaid
stateDiagram-v2
  [*] --> SUBMITTED
  SUBMITTED --> WORKING
  WORKING --> COMPLETED
  WORKING --> FAILED
  WORKING --> CANCELED
```

조사는 몇 분이 걸리므로 tool 안에서 기다리지 않습니다. "시작"과 "조회"를 다른 tool로 나눠, agent가 `task_id`를 사용자에게 알려 주고 나중에 다시 조회합니다.

## 5단계. 결과: Artifact 읽기

`chat` 스트림은 `data:` 줄마다 이벤트 하나가 옵니다. 답변은 `statusUpdate.status.message.parts[].text`에 나뉘어 옵니다. 완료 전에 스트림이 끊기면 tool은 `state: ERROR`와 그때까지 받은 `partial_text`를 돌려줍니다.

```text
data: {"task": {"id": "<task-id>", "status": {"state": "TASK_STATE_WORKING"}}}
data: {"statusUpdate": {"taskId": "<task-id>", "status": {"state": "TASK_STATE_WORKING", "message": {"role": "ROLE_AGENT", "parts": [{"text": "..."}]}}}}
data: {"statusUpdate": {"taskId": "<task-id>", "status": {"state": "TASK_STATE_COMPLETED"}}}
```

조사 조회(`GET`)의 응답은 아래 형태입니다.

```json
{
  "task": {
    "id": "<task-id>",
    "status": { "state": "TASK_STATE_COMPLETED" },
    "artifacts": [{ "artifactId": "<id>", "parts": [{ "text": "..." }] }]
  }
}
```

- 조사 결과는 `artifacts[].parts[].text`에 있습니다. 조회(`GET`)는 최상위에 Task가 옵니다.
- 조사가 `COMPLETED`여도 `metadata.artifactAvailability`가 `UNAVAILABLE`이면 최종 결과가 없는 것입니다.
- `chat` 답변에는 최종 답 앞에 Ops Agent의 계획 문장과 단계 제목이 섞일 수 있습니다. agentic-work의 LLM이 정리해 답합니다.

## 6단계. @tool로 구현

| tool | 입력 | 하는 일 |
|---|---|---|
| `ask_ops_agent` | `question`, `task_id`(선택) | 상태·로그·비용 질문에 바로 답변 |
| `start_ops_investigation` | `description` | 근본 원인 조사 시작 |
| `get_ops_investigation` | `task_id` | 조사 상태와 결과 조회 |

LangChain `@tool`의 docstring은 LLM이 tool을 고르는 근거입니다. 언제 쓰고 언제 쓰지 말아야 하는지를 적습니다.

### 전체 코드: [ops_agent_tool.py](runtime_agent/langgraph/ops_agent_tool.py)

```python
"""In-process tools that call AWS Ops Agent over A2A 1.0 (HTTP+JSON, SigV4).

The tools are attached only when an Agent Space is configured, either with
``ops_agent_space_id`` in config.json or the ``OPS_AGENT_SPACE_ID`` env var.
The Space region comes from ``ops_agent_region`` / ``OPS_AGENT_REGION``
(default us-east-1). Ops Agent bills for the time it works on a request.
"""
from __future__ import annotations

import asyncio
import json
import logging
import os
import re
import uuid

import httpx2
from langchain_core.tools import tool

import utils
from agentcore_sigv4_auth import AgentCoreSigV4Auth

logger = logging.getLogger("ops_agent_tool")

# Deep lookups and investigation-like chats often exceed a few minutes, so wait
# up to the same 20-minute window used by the web SSE client. Chat uses
# message:stream because a blocking message:send was disconnected at about
# 5 minutes without a response.
_TIMEOUT = 1200
# Keep the app↔agent SSE / ALB idle timer alive while A2A is quiet.
_HEARTBEAT_SECONDS = 60
_TASK_ID = re.compile(r"[A-Za-z0-9_-]+")


def _settings() -> tuple[str, str]:
    """Return ``(agent_space_id, region)``; the space id is empty when unset."""
    config = utils.load_config()
    space_id = os.environ.get("OPS_AGENT_SPACE_ID") or config.get("ops_agent_space_id") or ""
    region = os.environ.get("OPS_AGENT_REGION") or config.get("ops_agent_region") or "us-east-1"
    return space_id, region


def _stream_writer():
    """LangGraph custom stream writer, or None outside a graph run."""
    try:
        from langgraph.config import get_stream_writer

        return get_stream_writer()
    except Exception:
        return None


async def _await_with_heartbeat(coro):
    """Await ``coro``, emitting SSE pings while the A2A call is quiet."""
    writer = _stream_writer()
    task = asyncio.ensure_future(coro)
    try:
        while True:
            done, _pending = await asyncio.wait({task}, timeout=_HEARTBEAT_SECONDS)
            if done:
                return task.result()
            if writer is not None:
                try:
                    writer({"ping": True})
                except Exception:
                    logger.debug("ops agent keepalive write failed", exc_info=True)
    except asyncio.CancelledError:
        task.cancel()
        try:
            await task
        except (asyncio.CancelledError, Exception):
            pass
        raise


def _client() -> httpx2.AsyncClient:
    space_id, region = _settings()
    return httpx2.AsyncClient(
        base_url=f"https://connect.aidevops.{region}.api.aws",
        auth=AgentCoreSigV4Auth(region, service="aidevops"),
        headers={"A2A-Version": "1.0", "X-Agent-Space-Id": space_id},
        timeout=_TIMEOUT,
    )


async def _request(method: str, path: str, **kwargs) -> dict:
    async def _do() -> dict:
        async with _client() as client:
            response = await client.request(method, path, **kwargs)
        if response.status_code >= 400:
            raise RuntimeError(f"HTTP {response.status_code}: {response.text[:500]}")
        return response.json()

    return await _await_with_heartbeat(_do())


def _message(text: str, task_id: str = "") -> dict:
    message = {
        "messageId": str(uuid.uuid4()),
        "role": "ROLE_USER",
        "parts": [{"text": text}],
    }
    if task_id:
        message["taskId"] = task_id
    return message


def _texts(container: dict) -> list[str]:
    return [part["text"] for part in container.get("parts", []) if part.get("text")]


async def _stream_chat(text: str, task_id: str = "") -> dict:
    """Send a chat message over SSE and collect the answer into one result."""
    body = {"tenant": "chat", "message": _message(text, task_id)}
    result = {"task_id": "", "state": "", "text": ""}
    texts: list[str] = []

    async def _read() -> None:
        async with _client() as client:
            async with client.stream("POST", "/a2a/message:stream", json=body) as response:
                if response.status_code >= 400:
                    detail = (await response.aread()).decode(errors="replace")
                    raise RuntimeError(f"HTTP {response.status_code}: {detail[:500]}")
                async for line in response.aiter_lines():
                    if not line.startswith("data:"):
                        continue
                    event = json.loads(line[5:])
                    if "error" in event:
                        raise RuntimeError(str(event["error"])[:500])
                    task = event.get("task")
                    update = event.get("statusUpdate")
                    artifact = event.get("artifactUpdate")
                    if task:
                        result["task_id"] = task["id"]
                    for item in (task, update, artifact):
                        if item and item.get("taskId"):
                            result["task_id"] = item["taskId"]
                    status = (task or update or {}).get("status")
                    if status:
                        result["state"] = status["state"].removeprefix("TASK_STATE_")
                        texts.extend(_texts(status.get("message") or {}))
                    if artifact:
                        texts.extend(_texts(artifact.get("artifact") or {}))

    try:
        await _await_with_heartbeat(asyncio.wait_for(_read(), _TIMEOUT))
        if result["state"] in ("", "SUBMITTED", "WORKING"):
            raise RuntimeError("the stream ended before the answer was complete")
    except Exception as exc:
        # Keep what already arrived: asking again starts the work over and bills it again.
        failed = _error(exc)
        failed["task_id"] = result["task_id"]
        if texts:
            failed["partial_text"] = "\n".join(texts)
        return failed
    result["text"] = "\n".join(texts)
    return result


async def _send(tenant: str, text: str) -> dict:
    body = {"tenant": tenant, "message": _message(text)}
    return (await _request("POST", "/a2a/message:send", json=body))["task"]


def _result(task: dict) -> dict:
    """Reduce an A2A task to what the model needs."""
    result = {"task_id": task["id"], "state": task["status"]["state"].removeprefix("TASK_STATE_")}
    texts = []
    for artifact in task.get("artifacts", []):
        # A finished investigation can carry a placeholder instead of a result.
        if (artifact.get("metadata") or {}).get("artifactAvailability") == "UNAVAILABLE":
            result["result_available"] = False
        texts += [part["text"] for part in artifact.get("parts", []) if part.get("text")]
    result["text"] = "\n".join(texts)
    return result


def _error(exc: Exception) -> dict:
    detail = str(exc).strip() or type(exc).__name__
    logger.warning("Ops Agent request failed: %s", detail)
    return {"state": "ERROR", "text": f"Ops Agent request failed: {detail}"}


@tool
async def ask_ops_agent(question: str, task_id: str = "") -> dict:
    """Ask AWS Ops Agent about this AWS account: resource health, logs, cost, architecture, topology.

    Use for read-only operational questions. The answer can take several minutes, and this
    tool waits up to 20 minutes. For root cause analysis of an incident use
    start_ops_investigation instead. The returned text may include the agent's intermediate
    step notes before the answer.

    Args:
        question: A self-contained question naming the resource, region and time range.
        task_id: task_id from a previous answer, to continue that conversation.
    """
    try:
        return await _stream_chat(question, task_id)
    except Exception as exc:
        return _error(exc)


@tool
async def start_ops_investigation(description: str) -> dict:
    """Start an AWS Ops Agent root cause investigation of an incident.

    Use only when the user asks to investigate a failure. It costs more than a question and
    returns at once with a task_id; the analysis takes several minutes. Tell the user the
    task_id, then read the outcome with get_ops_investigation. Do not start it twice.

    Args:
        description: Symptom, affected resource, region and when it started.
    """
    try:
        return _result(await _send("investigation", description))
    except Exception as exc:
        return _error(exc)


@tool
async def get_ops_investigation(task_id: str) -> dict:
    """Get the state and result of an AWS Ops Agent investigation.

    While state is SUBMITTED or WORKING the analysis is still running; report that to the
    user instead of calling this repeatedly.

    Args:
        task_id: task_id returned by start_ops_investigation.
    """
    if not _TASK_ID.fullmatch(task_id):
        return {"state": "ERROR", "text": "Invalid task_id."}
    try:
        task = await _request("GET", f"/a2a/tasks/{task_id}", params={"tenant": "investigation"})
        return _result(task)
    except Exception as exc:
        return _error(exc)


def get_ops_agent_tools() -> list:
    """Return the Ops Agent tools, or an empty list when no Agent Space is configured."""
    if not _settings()[0]:
        return []
    return [ask_ops_agent, start_ops_investigation, get_ops_investigation]
```

### agent에 연결: [langgraph_agent.py](runtime_agent/langgraph/langgraph_agent.py)

```python
def get_builtin_tools() -> list:
    """Return the list of built-in tools for the skill-aware agent."""
    from web_fetch_tools import WEB_FETCH_TOOLS
    from ops_agent_tool import get_ops_agent_tools  # empty unless configured

    ...
    return base + list(WEB_FETCH_TOOLS) + get_ops_agent_tools()
```

MCP 서버가 아니라 런타임 안의 tool이므로 Web UI에서 따로 켤 필요가 없고, Web UI 코드도 바뀌지 않습니다.

### 설정: `runtime_agent/langgraph/config.json`

```json
"ops_agent_space_id": "<AGENT_SPACE_ID>",
"ops_agent_region": "us-east-1"
```

이 파일은 git에서 제외되며 이미지에 포함됩니다. `ops_agent_space_id`가 없으면 tool이 붙지 않습니다.

## 7단계. 배포

설정을 넣은 뒤 Runtime installer를 실행합니다. Docker가 실행 중인 arm64 환경이 필요합니다.

```bash
cd runtime_agent/langgraph
python3 -m pytest -q test_ops_agent_tool.py
python3 installer.py
```

installer는 IAM 정책 갱신, 이미지 빌드와 ECR push, AgentCore Runtime 갱신을 수행하며 Guardrail, Observability, Dashboard 설정도 다시 적용합니다.

> **주의:** installer는 빌드 후 로컬 Docker에서 `builder prune -af`, `image prune -af`, `container prune -f`, `volume prune -f`를 실행합니다. 정지한 컨테이너와 쓰지 않는 이미지·볼륨이 있다면 지워집니다.

이번 배포(버전 152, 이미지 `20261227224640`)는 전체 installer 대신 필요한 세 단계만 실행했습니다.

```python
import installer as i

c = i.load_config()
i.create_bedrock_agentcore_invoke_policy(c)   # IAM 권한
i.push_to_ecr()                               # 이미지 빌드와 push (Docker 정리 포함)
c = i.load_config()
i.update_agent_runtime_func(                  # Runtime 갱신
    c, i.ecr_repository_name(c), c["agent_runtime_arn"].split("/")[-1], c["latest_image_tag"])
```

## 8단계. 확인

Web UI에서 다음처럼 물어봅니다. **Ops Agent 요금이 발생합니다.**

```text
AWS Ops Agent에게 us-west-2의 service-for-agentic-work ECS가 정상인지 물어봐줘
```

| 항목 | 결과 (2026-12-27) |
|---|---|
| 단위 테스트 | 통과 |
| 배포한 Runtime에서 `ask_ops_agent` 호출 | 성공. ECS `ACTIVE`, 태스크 1/1 답변 |
| 조사 시작·조회 tool | 배포 환경에서는 시험하지 않음 (mock 테스트만) |
| Web UI 화면 | 시험하지 않음 (Runtime을 직접 호출) |
| 0단계 생성 코드 | 실행하지 않음 (Space가 이미 있음) |

## 문제 해결

| 증상 | 원인과 조치 |
|---|---|
| tool이 보이지 않음 | `ops_agent_space_id`가 없음. 설정 후 이미지를 다시 빌드 |
| `AccessDeniedException`, HTTP 403 | Runtime Role에 `CallAwsOpsAgent`가 없음 |
| `Agent space not resolved` | `X-Agent-Space-Id`가 비어 있음 |
| HTTP 400, `A2A-Version` | 헤더 누락 또는 `1.0`이 아님 |
| 조사가 끝나지 않음 | 5~8분 뒤 `get_ops_investigation` 다시 호출 |

## 보안과 비용

- **agentic-work의 모든 사용자가 Ops Agent에게 계정 전체를 물을 수 있습니다.** Ops Agent Role은 계정 전체를 조회하며 로그에는 다른 사용자의 대화가 있을 수 있습니다. 사용자별 제한은 구현하지 않았습니다.
- Runtime Role의 권한은 tool뿐 아니라 Runtime 안에서 실행되는 코드(`bash`, `execute_code`)도 사용할 수 있습니다.
- `get_ops_investigation`은 사용자 구분 없이 같은 Space의 조사를 조회합니다.
- 채팅과 조사는 Ops Agent가 일한 시간에 따라 과금됩니다.
- 연결을 끊으려면 `config.json`에서 `ops_agent_space_id`를 지우고 다시 배포합니다.

## 참고

- [Ops Agent A2A server](https://docs.aws.amazon.com/devopsagent/latest/userguide/connecting-to-devops-agent-remote-servers-integrating-with-the-devops-agent-a2a-server.html)
- [Authentication and security](https://docs.aws.amazon.com/devopsagent/latest/userguide/connecting-to-devops-agent-remote-servers-authentication-and-security.html)
- [Ops Agent IAM permissions](https://docs.aws.amazon.com/devopsagent/latest/userguide/aws-devops-agent-security-devops-agent-iam-permissions.html)
- [A2A Specification](https://a2a-protocol.org/latest/specification/)
