# runtimeSessionId와 runtime_session_id

채팅 한 번에 ID가 두 개 나갑니다. 이름만 보면 같은 값처럼 보이지만, **넣는 위치와 수명이 다릅니다.**

| 구분 | 헤더 `runtimeSessionId` | payload `runtime_session_id` |
|---|---|---|
| 값 | `workspace_session_id(user_id)` | 태스크의 `runtime_session_id` |
| 누가 만드나 | ECS, 사용자 ID로 HMAC | DynamoDB 태스크 생성 시 `uuid4()` |
| 수명 | 같은 사용자면 모든 태스크에서 동일 | 태스크마다 다름. 같은 태스크의 다음 턴에서는 유지 |
| invoke에서 위치 | `invoke_agent_runtime(runtimeSessionId=...)` | payload JSON의 `"runtime_session_id"` |
| AgentCore가 아는가 | 앎. 세션 헤더로 받음 | 모름. 앱이 넣은 일반 payload 필드 |
| 주 용도 | microVM 세션, `/mnt/workspace` 마운트 prefix | LangGraph 대화 이력, checkpoint, 취소 |

한 줄로 말하면 다음과 같습니다.

- **헤더 값**은 “이 사용자의 작업 공간”입니다.
- **payload 값**은 “이 대화방의 이력”입니다.

## 헷갈리는 이유

코드와 AWS 쪽에 `runtimeSessionId`라는 이름이 여러 번 나옵니다.

1. AgentCore API 파라미터 `runtimeSessionId`  
   invoke 헤더입니다. 이 프로젝트에서는 **사용자 ID**를 넣습니다.
2. 런타임 마운트 템플릿 `{runtimeSessionId}`  
   AgentCore가 위 헤더 값으로 치환합니다. 태스크 UUID가 아닙니다.
3. 앱/DB 필드 `runtime_session_id`  
   태스크마다 다른 UUID입니다. invoke payload로만 갑니다.
4. 런타임 함수 `chat._runtime_session_id()`  
   이름과 달리 **헤더 값**을 읽습니다. `BedrockAgentCoreContext.get_session_id()`입니다.

로그의 `runtime_session_id: ...`도 호출 위치에 따라 다른 값을 찍습니다. `agentcore_client.py`는 payload로 보낼 **태스크 UUID**를 찍고, 바로 다음 줄 invoke에는 **사용자 ID**를 넣습니다.

## 실제 값 예시

`kyopark2014@gmail.com` 계정의 왼쪽 태스크는 payload ID가 모두 다릅니다.

| 태스크 | payload `runtime_session_id` |
|---|---|
| 강남역 맛집? | `7f27437d-f48b-43cd-860e-b603cc3abc22` |
| 서울 날씨는? | `ed70bcdc-bd6f-498c-ae97-bb41fb12b858` |
| aws SIR ... | `d16ba0a7-4b74-423a-8c6a-e61b8ddb99e3` |
| github.com/.../aws-ops-agent | `784cf2b7-b6d5-4ff9-9e2b-77b08b881ef4` |

같은 사용자가 이 태스크들을 열어도, invoke 헤더 `runtimeSessionId`는 하나입니다.

```text
6d904ff8-c668-5ff0-9aea-fe82506fcf39
```

그래서 `/mnt/workspace`에 마운트되는 S3 prefix도 하나입니다.

```text
users/6d904ff8-c668-5ff0-9aea-fe82506fcf39/
```

다른 사용자 `ksdyb`는 다른 헤더 값을 받습니다.

```text
users/ccd1a2df-7aed-5248-8159-e5fee09a0598/
```

## invoke 한 줄에서 두 값이 갈라집니다

채팅 요청이 AgentCore로 나갈 때, 두 ID가 **같은 호출의 서로 다른 인자**로 들어갑니다.

```python
# application/agentcore_client.py
payload = self.build_payload(
    ...
    runtime_session_id=runtime_session_id,  # 태스크 UUID
    ...
)
# payload JSON 안에 "runtime_session_id": "<태스크 UUID>" 가 들어간다.

response = agent_core_client.invoke_agent_runtime(
    agentRuntimeArn=agent_runtime_arn,
    runtimeSessionId=self._workspace_session_id(user_id),  # 사용자 고정 ID
    payload=payload,
    qualifier="DEFAULT",
)
```

`_workspace_session_id()`는 태스크를 보지 않습니다.

```python
# application/agentcore_client.py
@staticmethod
def _workspace_session_id(user_id) -> str:
    """Per-user AgentCore session; its id scopes the runtime's S3 mount."""
    return workspace_session_id(user_id)
```

payload를 만드는 쪽은 태스크 UUID를 그대로 넣습니다.

```python
# application/agentcore_client.py  build_payload()
return json.dumps(
    {
        ...
        "user_id": user_id,
        ...
        "runtime_session_id": runtime_session_id,  # 태스크 UUID
        "task_id": task_id or "",
        "identity_token": self._identity_token(
            user_id, runtime_session_id, task_id
        ),
        ...
    }
)
```

identity token에는 두 값이 같이 서명됩니다. 런타임이 나중에 “payload의 태스크 ID”와 “헤더의 사용자 ID”가 서로 맞는지 검사하기 위해서입니다.

```python
# application/runtime_identity.py  mint()
payload = json.dumps(
    {
        "uid": uid,                              # user_id
        "sid": sid,                              # 태스크 runtime_session_id
        "tid": (task_id or "").strip(),
        "wsid": (workspace_session_id or "").strip(),  # 헤더에 넣을 사용자 ID
        "exp": int(time.time()) + int(max_age_seconds),
    },
    ...
)
```

```python
# application/agentcore_client.py  _identity_token()
return runtime_identity.mint(
    user_id,
    runtime_session_id,
    task_id or "",
    workspace_session_id=workspace_session_id(user_id),
)
```

---

## 1. 헤더 `runtimeSessionId` = 사용자 `workspace_session_id`

### 용도

이 값은 AgentCore Runtime이 “이번 invoke는 어느 세션인가”를 판단하는 ID입니다. 이 프로젝트는 그 세션을 **사용자 단위**로 고정했습니다.

그래서 이 값이 하는 일은 다음과 같습니다.

- 같은 사용자의 연속 요청을 같은 microVM 세션으로 보냅니다.
- S3 마운트 prefix `users/{runtimeSessionId}/`를 채웁니다.
- 런타임 안의 `/mnt/workspace`가 그 사용자 폴더만 보게 합니다.
- ECS가 업로드 파일·스킬 등을 같은 prefix에 올릴 때 키를 만듭니다.

대화 이력을 나누는 키로는 쓰지 않습니다. 같은 사용자의 다른 태스크도 같은 헤더 값을 씁니다.

### 값을 만드는 코드

```python
# application/agentcore_runtime.py
def workspace_session_id(user_id: str | None) -> str:
    """Per-user AgentCore runtimeSessionId (36 chars, passes the 33+ rule).

    The runtime's s3BucketMount prefix is users/{runtimeSessionId}/, so
    this value *is* the mount boundary: one user, one prefix.
    """
    digest = hmac.new(
        _session_id_key(),
        f"session:{_workspace_segment(user_id)}".encode("utf-8"),
        hashlib.sha256,
    ).digest()
    return str(uuid.UUID(bytes=digest[:16], version=5))
```

입력은 `user_id`와 서버 서명 키뿐입니다. 태스크 ID는 들어가지 않습니다. 그래서 `강남역 맛집?`을 열든 `서울 날씨는?`을 열든 결과가 같습니다.

### invoke에 넣는 코드

```python
# application/agentcore_client.py
response = agent_core_client.invoke_agent_runtime(
    agentRuntimeArn=agent_runtime_arn,
    runtimeSessionId=self._workspace_session_id(user_id),
    payload=payload,
    qualifier="DEFAULT",
)
```

여기의 `runtimeSessionId=`가 AgentCore 헤더입니다. 마운트 템플릿 `{runtimeSessionId}`는 이 인자 값으로 채워집니다.

### 마운트 설정

런타임 생성 시 prefix는 실제 UUID가 아니라 템플릿입니다.

```python
# runtime_agent/langgraph/installer.py
SESSION_STORAGE_MOUNT_PATH = "/mnt/workspace"
# AgentCore substitutes {runtimeSessionId}; the ECS app derives it per user.
SESSION_MOUNT_PREFIX = "users/{runtimeSessionId}/"

def session_storage_filesystem_configurations(config: dict):
    return [
        {
            "s3BucketMount": {
                "bucket": _session_bucket(config),
                "prefix": SESSION_MOUNT_PREFIX,
                "mountPath": SESSION_STORAGE_MOUNT_PATH,
            }
        }
    ]
```

배포된 런타임 `agentic_work-ONs8NHAp5u`의 설정도 같습니다.

```json
{
  "s3BucketMount": {
    "bucket": "storage-for-agentic-work-262976740991-us-west-2",
    "mountPath": "/mnt/workspace",
    "prefix": "users/{runtimeSessionId}/"
  }
}
```

invoke가 들어오면 AgentCore가 `{runtimeSessionId}`를 헤더 값으로 바꿉니다.

```text
템플릿:  users/{runtimeSessionId}/
실제:    users/6d904ff8-c668-5ff0-9aea-fe82506fcf39/
마운트:  /mnt/workspace  ==  위 prefix
```

런타임에서 `/mnt/workspace/kyopark2014@gmail.com/upload/a.pdf`를 열면, S3에서는 아래 객체가 됩니다.

```text
users/6d904ff8-c668-5ff0-9aea-fe82506fcf39/kyopark2014@gmail.com/upload/a.pdf
```

### ECS가 같은 prefix로 파일을 올리는 코드

런타임이 나중에 마운트에서 읽어야 하는 파일은, ECS가 미리 같은 사용자 prefix에 올립니다.

```python
# application/agentcore_runtime.py
def workspace_object_prefix(user_id: str | None) -> str:
    return f"users/{workspace_session_id(user_id)}/"
```

```python
# application/utils.py
def session_object_key(*parts: str) -> str:
    """Key of an object on the runtime mount: users/{sid}/{user}/..."""
    ...
    return workspace_object_prefix(cleaned[0]) + "/".join(cleaned)
```

산출물 다운로드도 같은 사용자 ID로 키를 찾습니다.

```python
# application/api/routes_artifacts.py
sid = workspace_session_id(user_id)
if sid:
    keys.append(f"users/{sid}/{segment}/artifacts/{rest}")
```

### 런타임이 헤더 값을 읽는 코드

런타임 프로세스에서 AgentCore 세션 헤더는 `BedrockAgentCoreContext.get_session_id()`로 읽습니다. 함수 이름은 `_runtime_session_id`이지만, 반환값은 **사용자 workspace ID**입니다.

```python
# runtime_agent/langgraph/chat.py
def _runtime_session_id() -> str | None:
    try:
        from bedrock_agentcore.runtime.context import BedrockAgentCoreContext

        return BedrockAgentCoreContext.get_session_id()
    except Exception:
        return None
```

마운트 경로를 S3 키로 되돌릴 때도 이 헤더 값을 씁니다.

```python
# runtime_agent/langgraph/chat.py
def _workspace_key_prefix() -> str:
    """users/{workspaceSessionId}/ - what AgentCore mounts at /mnt/workspace.

    The id is the AgentCore session header (per user), not the per-task
    runtime_session_id used for checkpoints and cancel flags.
    """
    sid = (_runtime_session_id() or "").strip()
    return f"users/{sid}/" if sid else ""
```

산출물 S3 키도 헤더 값을 씁니다. `langgraph_agent.py`의 `_workspace_session_id()` 역시 `chat._runtime_session_id()`를 호출하므로, 태스크 UUID가 아닙니다.

```python
# runtime_agent/langgraph/langgraph_agent.py
def _workspace_session_id() -> str:
    try:
        return (chat._runtime_session_id() or "").strip()
    except Exception:
        return ""

def _session_artifact_s3_key(full_path: str) -> str | None:
    ...
    sid = _workspace_session_id()
    return _nfc_s3_key(f"users/{sid}/{rel}")
```

### 런타임이 헤더를 검증하는 코드

요청이 들어오면 런타임은 payload만 믿지 않습니다. identity token의 `wsid`와 실제 헤더가 같은지 봅니다.

```python
# runtime_agent/langgraph/agent.py
_claims, _identity_error = runtime_identity.authenticate(
    payload, chat._runtime_session_id()  # 헤더 = workspace_session_id
)
```

```python
# runtime_agent/langgraph/runtime_identity.py
if str(payload.get("runtime_session_id") or "").strip() != claims["sid"]:
    raise IdentityError("runtime_session_id does not match identity token")
header = (header_session_id or "").strip()
# The AgentCore session header is the per-user workspace session
# (it scopes the s3BucketMount prefix); the signed claim pins it.
expected_header = claims["wsid"] or claims["sid"]
if header and header != expected_header:
    raise IdentityError("session header does not match identity token")
```

여기서 `claims["sid"]`는 태스크 UUID이고, `claims["wsid"]`와 `header_session_id`는 사용자 workspace ID입니다.

---

## 2. payload `runtime_session_id` = 태스크 UUID

### 용도

이 값은 “지금 왼쪽에서 연 대화방”의 ID입니다. AgentCore 마운트와는 무관하고, 앱이 대화 상태를 태스크별로 나누기 위해 씁니다.

- 같은 태스크의 다음 질문에서 이전 대화를 이어 갑니다.
- 다른 태스크의 대화가 섞이지 않게 합니다.
- 중지 버튼이 그 태스크의 실행만 취소하게 합니다.

`/mnt/workspace` prefix에는 들어가지 않습니다. `강남역 맛집?`의 `7f27437d-...`로 마운트 경로가 바뀌지 않습니다.

### 값을 만드는 코드

태스크를 만들 때 `task_id`와 별도로 UUID를 하나 더 만듭니다.

```python
# application/task_store.py  create_task()
task_id = str(uuid.uuid4())
item = {
    "user_id": user_id,
    "task_id": task_id,
    "title": title,
    "runtime_session_id": str(uuid.uuid4()),
    ...
}
```

이후 같은 태스크에서 다시 질문해도 이 값은 그대로입니다. 새 태스크를 만들면 새 UUID가 생깁니다.

### 채팅 시작 시 꺼내는 코드

```python
# application/services/chat_stream_service.py
runtime_session_id = task.get("runtime_session_id") or task_id
...
self.start_agent_worker(
    ...
    runtime_session_id=task["runtime_session_id"],
    ...
)
```

워커는 이 값을 `run_agent()`에 넘기고, `run_agent()`는 다시 `build_payload()`에 넣습니다. invoke 헤더로 바꾸지 않습니다.

```python
# application/agentcore_client.py  run()
payload = self.build_payload(
    ...
    runtime_session_id=runtime_session_id,
    ...
)
logger.info("runtime_session_id: %s", runtime_session_id)  # 태스크 UUID
response = agent_core_client.invoke_agent_runtime(
    agentRuntimeArn=agent_runtime_arn,
    runtimeSessionId=self._workspace_session_id(user_id),  # 사용자 ID
    payload=payload,  # 태스크 UUID는 이 안에 있음
    qualifier="DEFAULT",
)
```

### 런타임이 payload 값을 받아 대화에 묶는 코드

런타임 엔트리포인트는 payload에서 태스크 UUID를 꺼내고, checkpoint 세션으로 지정합니다.

```python
# runtime_agent/langgraph/agent.py
runtime_session_id = payload.get("runtime_session_id")
if not runtime_session_id:
    runtime_session_id = chat._runtime_session_id()  # payload가 없을 때만 헤더로 대체
logger.info(f"runtime_session_id: {runtime_session_id}")
chat.set_checkpoint_session_id(runtime_session_id)
if runtime_session_id:
    run_cancel.clear(runtime_session_id)
...
os.environ["RUNTIME_SESSION_ID"] = str(runtime_session_id)
```

정상 경로에서는 payload 값이 있으므로, 여기서부터 `runtime_session_id`는 태스크 UUID입니다.

그다음 에이전트를 만들 때도 같은 값을 넘깁니다.

```python
# runtime_agent/langgraph/agent.py
app, config = await chat.get_or_create_agent(
    mcp_servers,
    skill_list,
    runtime_session_id=runtime_session_id,
)
```

### 대화 이력을 태스크별로 나누는 코드

LangGraph는 `thread_id`가 같으면 이전 메시지를 이어 읽고, 다르면 새 대화로 봅니다. 이 프로젝트는 `thread_id`에 태스크 UUID를 넣습니다.

```python
# runtime_agent/langgraph/chat.py
def set_checkpoint_session_id(session_id: str | None) -> None:
    """Bind the current request to a task's runtime_session_id."""
    global _current_checkpoint_session_id
    _current_checkpoint_session_id = session_id.strip() if session_id else None

def _thread_scope(runtime_session_id: str | None) -> str:
    """Isolate LangGraph checkpoint threads per application task."""
    if runtime_session_id:
        return runtime_session_id
    ...
```

```python
# runtime_agent/langgraph/chat.py  create_agent()
session_id = runtime_session_id or _checkpoint_session_id()
set_checkpoint_session_id(session_id)
thread_scope = _thread_scope(session_id)
...
agent_config = {
    "recursion_limit": 500,
    "configurable": {
        "thread_id": thread_id,  # == 태스크 runtime_session_id
        ...
    },
}
```

그래서 `강남역 맛집?`의 thread는 `7f27437d-...`이고, `서울 날씨는?`의 thread는 `ed70bcdc-...`입니다. 두 태스크가 같은 microVM, 같은 `/mnt/workspace`를 써도 대화 내용은 섞이지 않습니다.

### checkpoint 파일을 태스크별로 나누는 코드

대화 이력 SQLite도 태스크 UUID로 경로를 나눕니다. 이 파일은 `/mnt/workspace`가 아니라 런타임 로컬 `/tmp`와 S3 API에 있습니다.

```python
# runtime_agent/langgraph/chat.py
def get_checkpoint_db_path() -> str:
    session_id = _checkpoint_session_id()  # 태스크 UUID
    if session_id:
        local_dir = os.path.join("/tmp", "langgraph-checkpoints", session_id)
        ...
        return os.path.join(local_dir, "langgraph_checkpoints.sqlite")
```

```python
# runtime_agent/langgraph/checkpoint_s3.py
def s3_key(session_id: str, user_id: str | None = None) -> str | None:
    """Object key checkpoints/{user}/{session}/... bound to the owner."""
    ...
    return f"{KEY_PREFIX}/{user}/{sid}/{DB_NAME}"
```

예:

```text
/tmp/langgraph-checkpoints/7f27437d-f48b-43cd-860e-b603cc3abc22/langgraph_checkpoints.sqlite
s3://.../checkpoints/{user해시}/7f27437d-f48b-43cd-860e-b603cc3abc22/langgraph_checkpoints.sqlite
```

마운트 prefix `users/6d904ff8-.../` 아래가 아닙니다.

### 중지와 스케줄에서 쓰는 코드

실행 중 취소 여부도 태스크 UUID로 확인합니다.

```python
# runtime_agent/langgraph/agent.py
if runtime_session_id and run_cancel.is_cancelled(runtime_session_id):
    cancelled = True
```

ECS 쪽 스트림 처리도 같은 태스크 UUID를 취소 키로 넘깁니다.

```python
# application/agentcore_client.py
self.process_event_stream(
    response,
    notification_queue,
    stream_state,
    cancel_ids=[runtime_session_id] if runtime_session_id else [],
)
```

스케줄 스크립트는 환경변수에서 태스크 UUID를 읽습니다.

```python
# runtime_agent/langgraph/skills/my-schedule/scripts/lib_schedule.py
def resolve_runtime_session_id(cli: Optional[str] = None) -> Optional[str]:
    for candidate in (
        cli,
        os.environ.get("RUNTIME_SESSION_ID"),
    ):
        ...
```

---

## 요청 하나가 지나가는 순서

사용자가 `강남역 맛집?` 태스크에서 질문을 보낸다고 가정합니다.

1. DynamoDB에서 그 태스크의 payload ID `7f27437d-f48b-43cd-860e-b603cc3abc22`를 읽습니다.
2. ECS가 사용자 ID로 헤더 값 `6d904ff8-c668-5ff0-9aea-fe82506fcf39`를 계산합니다.
3. `invoke_agent_runtime`이 나갑니다.
   - 헤더: `runtimeSessionId=6d904ff8-c668-5ff0-9aea-fe82506fcf39`
   - payload: `"runtime_session_id": "7f27437d-f48b-43cd-860e-b603cc3abc22"`
4. AgentCore가 헤더 값으로 `/mnt/workspace`를 `users/6d904ff8-.../`에 붙입니다.
5. 런타임은 헤더와 identity token의 `wsid`가 같은지 확인합니다.
6. 런타임은 payload의 태스크 UUID를 checkpoint 세션과 `thread_id`로 씁니다.
7. 모델은 그 태스크의 이전 대화만 읽고, 파일은 사용자 공용 `/mnt/workspace`에서 다룹니다.
8. 같은 사용자가 이어서 `서울 날씨는?`을 열면 헤더와 마운트는 그대로이고, payload ID만 `ed70bcdc-...`로 바뀝니다.

```text
사용자 kyopark2014@gmail.com
 ├─ 헤더 runtimeSessionId = 6d904ff8-...     ← 모든 태스크 공통
 │    └─ /mnt/workspace → users/6d904ff8-.../
 │
 ├─ 태스크 "강남역 맛집?"
 │    payload runtime_session_id = 7f27437d-...
 │    thread_id / checkpoint = 7f27437d-...
 │
 └─ 태스크 "서울 날씨는?"
      payload runtime_session_id = ed70bcdc-...
      thread_id / checkpoint = ed70bcdc-...
```

## 이름만 보고 판단하면 안 되는 지점

| 코드에 보이는 이름 | 실제 값 |
|---|---|
| invoke 인자 `runtimeSessionId` | 사용자 `workspace_session_id` |
| 마운트 prefix `{runtimeSessionId}` | 위와 같은 사용자 ID |
| payload 필드 `runtime_session_id` | 태스크 UUID |
| DB/UI 필드 `task.runtime_session_id` | 태스크 UUID |
| `chat._runtime_session_id()` | 헤더, 즉 사용자 ID |
| `chat._checkpoint_session_id()` | payload로 받은 태스크 UUID |
| `langgraph_agent._workspace_session_id()` | 헤더, 즉 사용자 ID |
| 로그 `agentcore_client`의 `runtime_session_id:` | 태스크 UUID |
| 환경변수 `RUNTIME_SESSION_ID` | 태스크 UUID |

README 앞부분의 예전 예시 `runtimeSessionId=runtime_session_id`는 현재 invoke 코드와 다릅니다. 실제 동작은 `application/agentcore_client.py`의 아래 두 줄이 기준입니다.

```python
runtimeSessionId=self._workspace_session_id(user_id),
payload=payload,  # 안에 "runtime_session_id": <태스크 UUID>
```
