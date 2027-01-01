# My AI Agent

여기에서는 Codex형 Web UI(FastAPI + React)를 Amazon ECS에 배포하고, Agent는 AgentCore Runtime을 활용해 배포합니다. 

## 주요 구현 

### 전체 Architecture

전체적인 Architecture는 아래와 같습니다. 여기서는 MCP/SKILL를 지원하는 LangGraph agent를 [AgentCore](https://docs.aws.amazon.com/bedrock-agentcore/latest/devguide/what-is-bedrock-agentcore.html)를 이용해 배포하고, Amazon ECS에 배포된 Web UI 애플리케이션에서 활용합니다. AWS 인프라는 루트 [installer.py](./installer.py)로 배포하고, LangGraph agent 이미지는 [Dockerfile](./runtime_agent/langgraph/Dockerfile)로 빌드한 뒤 [installer.py](./runtime_agent/langgraph/installer.py)로 AgentCore Runtime에 배포합니다. Web UI는 루트 [Dockerfile](./Dockerfile)로 ECS에 배포하며, Agent 추론은 AgentCore에서 수행합니다. 애플리케이션에서 AgentCore의 runtime을 호출할 때에는 [bedrock-agentcore](https://boto3.amazonaws.com/v1/documentation/api/latest/reference/services/bedrock-agentcore.html)의 [invoke_agent_runtime](https://boto3.amazonaws.com/v1/documentation/api/latest/reference/services/bedrock-agentcore/client/invoke_agent_runtime.html)을 이용합니다. 이때에 각 agent를 생성할 때에 확인할 수 있는 [agentRuntimeArn](https://docs.aws.amazon.com/bedrock-agentcore-control/latest/APIReference/API_Agent.html)을 이용합니다. Agent는 [MCP](https://modelcontextprotocol.io/introduction)을 이용해 RAG, AWS Document, Tavily와 같은 검색 서비스를 활용할 수 있습니다. 여기에서는 RAG를 위하여 Lambda를 이용합니다. 데이터 저장소의 관리는 Knowledge base를 사용하고, 벡터 스토어로는 OpenSearch를 이용합니다. Agent에 필요한 S3, CloudFront, OpenSearch, Lambda등의 배포를 위해서는 AWS CDK를 이용합니다.


<img width="1000" alt="image" src="https://github.com/user-attachments/assets/44c5d9a5-8f4f-49a6-b0e4-a48faa7ae0c9" />


AgentCore의 runtime은 배포를 위해 Docker를 이용합니다. 현재(2025.7) 기준으로 arm64와 1GB 이하의 docker image를 지원합니다.
 
### Operation Architecture

Web UI(`application/server.py`, `application/web/`)에서 MCP·Skill·모델을 선택하면 `application/agentcore_client.py`가 AgentCore Runtime(`invoke_agent_runtime`)으로 요청을 보냅니다. New task마다 별도 `runtimeSessionId`로 checkpoint가 격리됩니다. Runtime은 `runtime_agent/langgraph/agent.py`의 `BedrockAgentCoreApp` 엔트리포인트에서 LangGraph 워크플로우를 실행하고, 선택된 MCP는 `runtime_agent/langgraph/mcp_config.py`에 따라 **동일 컨테이너 내 stdio 서브프로세스**로 기동됩니다. Skill은 `runtime_agent/langgraph/skills/`의 `SKILL.md`와 `get_skill_instructions` 도구로 제공되며, MCP와는 별도 체계입니다.

```mermaid
flowchart TB
  subgraph UI["Streamlit app.py"]
    MODE["Mode: Agent or Agent Chat"]
    SEL["Select MCP Skill Model"]
  end

  subgraph Client["agentcore_client.py"]
    RA[run_agent]
  end

  subgraph Runtime["AgentCore runtime_agent/langgraph"]
    AG["agent.py BedrockAgentCoreApp"]
    CHAT["chat.py AsyncSqliteSaver restore/persist"]
    LGA["langgraph_agent.py StateGraph astream"]
  end

  subgraph BuiltIn["Built in tools"]
    LGB["execute_code bash read_file write_file upload_file_to_s3 get_current_time"]
  end

  subgraph Skills["Skills skill.py skills"]
    SKM[SkillManager]
    SKT[get_skill_instructions]
    SKD["docx pptx xlsx pdf skill_creator and more"]
  end

  subgraph MCPConfig["MCP config mcp_config.py"]
    LSC[load_selected_config]
  end

  subgraph MCPLocal["MCP servers stdio subprocess same container"]
    TV["tavily web search"]
    AD["aws documentation uvx"]
    TI["trade info stock trend"]
    WF["web_fetch npx"]
  end

  subgraph MCPClient["langchain.mcp"]
    LGM[MCPAdapter]
  end

  subgraph LLM["Amazon Bedrock runtime"]
    BR[Bedrock Runtime]
  end

  subgraph Storage["Artifacts and S3"]
    ART[artifacts]
    S3[(S3)]
  end

  MODE --> RA
  SEL --> RA

  RA --> AG
  AG --> CHAT
  CHAT --> LGA
  LGA --> BR
  LGA --> LGB
  LGA --> LGM
  LGA --> SKT

  SKT --> SKM
  SKM --> SKD

  AG --> LSC
  LSC --> MCPLocal
  LGM --> MCPLocal

  LGB --> ART
  LGB --> S3
```

| 모드 | 모듈 | 설명 |
|------|------|------|
| **Agent (Chat)** | `application/server.py` → `agentcore_client.run_agent` | 태스크별 `runtimeSessionId`로 대화 이력(checkpoint) 유지 |
| LangGraph Runtime | `runtime_agent/langgraph/agent.py` | LangGraph StateGraph + `langchain.mcp.MCPAdapter` + 내장 도구 |
| Skill | `runtime_agent/langgraph/skill.py` · `runtime_agent/langgraph/skills/` | `SKILL.md` 기반 지침. UI `application/skills.list`에서 선택 후 `get_skill_instructions`로 로드 |
| MCP (로컬 stdio) | `runtime_agent/langgraph/mcp_server_*.py` | Agent 컨테이너 안에서 subprocess로 기동 (`runtime_agent/langgraph/mcp_config.py`가 command/args 정의) |
| Web UI | 루트 `Dockerfile` → ECS | FastAPI + React SPA. Agent 추론은 AgentCore에서 수행 |

UI에서 MCP는 `application/mcp.list` 기준으로 선택하고, Skill은 `application/skills.list`에서 선택합니다. UI는 `agentcore_client.run_agent`로 AgentCore Runtime에 직접 요청합니다.

### 네트워크 설정

`langgraph-runtime`은 **ECS(Streamlit UI)** 와 **AgentCore Runtime(LangGraph 서버)** 가 모두 **private subnet** 에 배포됩니다. 이 환경에서는 인터넷으로 직접 나가지 않으므로, AWS API 호출은 **VPC Interface/Gateway Endpoint** 로, 외부 MCP·npm·cross-region 트래픽은 **NAT Gateway** 로 egress 를 열어야 합니다.

[installer.py](./installer.py) 가 신규 VPC 생성뿐 아니라 **기존 VPC 재사용 시**에도 아래 리소스를 자동으로 맞춥니다.

#### 구성 요약

```text
[사용자] → CloudFront → ALB (public subnet)
                              ↓
                    ECS App (private subnet)
                              ↓ bedrock-agentcore VPC Endpoint
                    AgentCore Runtime (private subnet, VPC mode)
                              ↓
              MCP: websearch (us-west-2 Gateway) / web_fetch (npm)
                              ↓ NAT Gateway (public subnet 경유, web_fetch 등)
                         Internet
```

| 구성 요소 | Subnet | 인터넷 egress |
|-----------|--------|----------------|
| ALB | Public | IGW |
| ECS Fargate | Private | VPC Endpoint + NAT |
| AgentCore Runtime | Private | VPC Endpoint + NAT |

#### VPC Interface Endpoint (us-west-2)

Private subnet 워크로드가 **같은 리전(us-west-2)** AWS API 에 도달할 때 사용합니다. `ensure_private_subnet_vpc_endpoints()` 가 생성·재사용합니다.

| AWS 서비스 | Endpoint 서비스 이름 | 용도 |
|------------|----------------------|------|
| Amazon ECR API | `com.amazonaws.us-west-2.ecr.api` | ECS/Runtime 이미지 pull 메타데이터 |
| Amazon ECR DKR | `com.amazonaws.us-west-2.ecr.dkr` | 컨테이너 이미지 레이어 pull |
| CloudWatch Logs | `com.amazonaws.us-west-2.logs` | ECS·Runtime 로그 전송 |
| Secrets Manager | `com.amazonaws.us-west-2.secretsmanager` | Runtime cold start 시 Tavily API 키 로드 ([runtime_agent/langgraph/utils.py](./runtime_agent/langgraph/utils.py)) |
| Bedrock AgentCore | `com.amazonaws.us-west-2.bedrock-agentcore` | ECS → `invoke_agent_runtime` |
| Bedrock AgentCore Control | `com.amazonaws.us-west-2.bedrock-agentcore-control` | Runtime ARN 검증, gateway 조회 |
| Amazon Bedrock Runtime | `com.amazonaws.us-west-2.bedrock-runtime` | LangGraph 모델 호출 (별도 생성) |
| Amazon S3 | `com.amazonaws.us-west-2.s3` (Gateway) | ECR 레이어·아티팩트·스토리지 |

Endpoint 는 private subnet 에 배치되며, ECS security group 과 Agent Runtime security group 모두 ingress(443) 를 허용해야 합니다.

#### NAT Gateway 와 private route table

아래 트래픽은 **VPC Endpoint 만으로는 처리할 수 없습니다.** Public subnet 에 **NAT Gateway** 를 두고, private subnet 전용 route table 에 `0.0.0.0/0 → NAT` 를 연결합니다 (`ensure_private_subnet_nat_routing()`).

| 트래픽 | 이유 |
|--------|------|
| **Websearch MCP** | Gateway 는 **us-west-2** (`gateway.bedrock-agentcore.us-west-2.amazonaws.com`). `bedrock-agentcore` VPC Endpoint 로 동일 리전 호출 가능. Endpoint 미구성·DNS 미해결 시 NAT 필요 |
| **Websearch gateway URL 조회** | [runtime_agent/langgraph/mcp_config.py](./runtime_agent/langgraph/mcp_config.py) 가 `bedrock-agentcore-control` **us-west-2** API 호출 (`list_gateways` / `get_gateway`) — VPC Endpoint 로 가능 |
| **Web_fetch MCP** | `npx -y mcp-server-fetch-typescript` 가 **npm registry** (`registry.npmjs.org`) 접속 필요 |
| **외부 URL fetch** | web_fetch·일반 HTTP 도구가 public 인터넷 대상에 접근 |

Websearch gateway 는 installer 가 `AGENTCORE_GATEWAY_REGION = "us-west-2"` 에 `agent-gateway` 이름으로 생성합니다 (`gw-websearch` 와는 별개).

#### Websearch / Web_fetch 동작 경로

**Websearch** ([runtime_agent/langgraph/mcp_config.py](./runtime_agent/langgraph/mcp_config.py) → `websearch`):

1. (선택) `bedrock-agentcore-control` us-west-2 에서 gateway URL 조회  
2. `https://agent-gateway-*.gateway.bedrock-agentcore.us-west-2.amazonaws.com/mcp` 로 MCP streamable HTTP 연결 (SigV4)

**Web_fetch** (`mcp_config.py` → `web_fetch`):

1. `npx` 로 `mcp-server-fetch-typescript` 패키지 다운로드 (인터넷)  
2. 런타임 중 대상 URL HTTP fetch (인터넷)

채팅 UI 기본 MCP 가 `['websearch', 'web_fetch']` 이므로, **NAT 없이** 배포하면 MCP 초기화 단계에서 요청이 멈춘 것처럼 보일 수 있습니다. MCP 없이 동작 확인 시 payload 에 `mcp_servers: []` 를 사용할 수 있습니다.

#### installer 자동 설정

루트 [installer.py](./installer.py) 실행 시 네트워크 관련 단계:

1. **VPC** — public/private subnet, security group  
2. **NAT Gateway** — public subnet 에 생성, private subnet → `private-rt-{project}` 연결  
3. **VPC Endpoint** — 위 표의 Interface/Gateway Endpoint  
4. **Agent Runtime** — `networkMode: PUBLIC`으로 배포합니다. `s3BucketMount`는 VPC가 필요하지 않습니다.  

기존 VPC 를 재사용해도 private subnet 이 이미 있으면 NAT·route table 연결을 **다시 검증·보완**합니다.

#### 증상별 점검

| 증상 | CloudWatch 로그 힌트 | 확인 사항 |
|------|----------------------|-----------|
| UI 는 열리나 채팅 무응답 | ECS: `agentcore_client` 이후 로그 없음 | `bedrock-agentcore`, `bedrock-agentcore-control` Endpoint |
| Runtime cold start 120초 초과 | Runtime: `utils.py` 까지만 반복 | `secretsmanager` Endpoint |
| MCP 로드 후 멈춤 | Runtime: `mcp_servers: ['websearch', 'web_fetch']` 이후 정지 | **NAT Gateway**, private route `0.0.0.0/0 → NAT` |
| Websearch 만 실패 | gateway us-west-2 관련 timeout | VPC Endpoint / NAT + IAM(InvokeGateway) |

로그 그룹:

- ECS UI: `/ecs/app-for-langgraph-runtime`  
- Agent Runtime: `/aws/bedrock-agentcore/runtimes/runtime_langgraph-*-DEFAULT`

#### 비용 참고

- **VPC Interface Endpoint**: 시간당·데이터 처리 요금  
- **NAT Gateway**: 시간당 요금 + NAT 처리 데이터 요금 (websearch/web_fetch 사용 시 발생)

운영 환경에서 MCP 를 쓰지 않는다면 NAT 없이 VPC Endpoint 만으로도 기본 채팅(`mcp_servers: []`)은 가능합니다. Websearch·Web_fetch 를 쓰려면 NAT 구성을 권장합니다.

### AgentCore 소개

- AgentCore Runtime: AI agent와 tool을 배포하고 트래픽에 따라 자동으로 확장(Scaling)이 가능한 serverless runtime입니다. LangGraph, CrewAI, Strands Agents를 포함한 다양한 오픈소스 프레임워크을 지원합니다. 빠른 cold start, 세션 격리, 내장된 신원 확인(built-in identity), multimodal payload를 지원합니다. 이를 통해 안전하고 빠른 출시가 가능합니다.
- AgentCore Memory: Agent가 편리하게 short term, long term 메모리를 관리할 수 있습니다.
- AgentCore Code Interpreter: 분리된 sandbox 환경에서 안전하게 코드를 실행할 수 있습니다.
- AgentCore Broswer: 브라우저를 이용해 빠르고 안전하게 웹크롤링과 같은 작업을 수행할 수 있습니다.
- AgentCore Gateway: API, Lambda를 비롯한 서비스들을 쉽게 Tool로 활용할 수 있습니다.
- AgentCore Observability: 상용 환경에서 개발자가 agent의 동작을 trace, debug, monitor 할 수 있습니다.



## Agent 구현

AgentCore는 SSE 방식의 stream을 제공합니다. 

### LangGraph Agent

아래는 LangGraph로 구현한 ReAct agent입니다. 

```python
def buildChatAgentWithHistory(tools):
    tool_node = ToolNode(tools)

    workflow = StateGraph(State)

    workflow.add_node("agent", call_model)
    workflow.add_node("action", tool_node)
    workflow.add_edge(START, "agent")
    workflow.add_conditional_edges(
        "agent",
        should_continue,
        {
            "continue": "action",
            "end": END,
        },
    )
    workflow.add_edge("action", "agent")

    return workflow.compile(
        checkpointer=chat.checkpointer
    )
```


[runtime_agent/langgraph/agent.py](./runtime_agent/langgraph/agent.py)와 같이 stream 방식으로 처리하면 agent가 좀 더 동적으로 동작하게 할 수 있습니다. 아래와 같이 MCP 서버의 정보로 json 파일을 만든 후에 `langchain.mcp.MCPAdapter`로 client를 설정하고 나서 agent를 생성합니다. 이후 stream을 이용해 출력할때 json 형태의 결과값을 stream으로 전달합니다. 

```python
from bedrock_agentcore.runtime import BedrockAgentCoreApp
from langchain.mcp import MCPAdapter
app = BedrockAgentCoreApp()

@app.entrypoint
async def agent_langgraph(payload):
    mcp_json = mcp_config.load_selected_config(mcp_servers)
    server_params = load_multiple_mcp_server_parameters(mcp_json)
    tools = []
    for server_name, params in server_params.items():
        async with MCPAdapter({"mcpServers": {server_name: params}}) as adapter:
            tools.extend(await adapter.list_tools())

    app = buildChatAgentWithHistory(tools)
    config = {
        "recursion_limit": 50,
        "configurable": {"thread_id": user_id},
        "tools": tools
    }    
    inputs = {
        "messages": [HumanMessage(content=query)]
    }
            
    value = None
    async for output in app.astream(inputs, config):
        for key, value in output.items():
            logger.info(f"--> key: {key}, value: {value}")

            if "messages" in value:
                for message in value["messages"]:
                    if isinstance(message, AIMessage):
                        yield({'data': message.content})
                        tool_calls = message.tool_calls
                        if tool_calls:
                            for tool_call in tool_calls:
                                tool_name = tool_call["name"]
                                tool_content = tool_call["args"]
                                toolUseId = tool_call["id"]
                                yield({'tool': tool_name, 'input': tool_content, 'toolUseId': toolUseId})
                    elif isinstance(message, ToolMessage):
                        toolResult = message.content
                        toolUseId = message.tool_call_id
                        yield({'toolResult': toolResult, 'toolUseId': toolUseId})
```

### Client

AgentCore로 agent_runtime_arn을 이용해 request에 대한 응답을 얻습니다. 이때 content-type이 "text/event-stream"인 경우에 prefix인 "data:"를 제거한 후에 json parser를 이용해 얻어진 값을 목적에 맞게 활용합니다.

```python
agent_core_client = boto3.client('bedrock-agentcore', region_name=bedrock_region)
response = agent_core_client.invoke_agent_runtime(
    agentRuntimeArn=agent_runtime_arn,
    runtimeSessionId=runtime_session_id,
    payload=payload,
    qualifier="DEFAULT" # DEFAULT or LATEST
)

result = current = ""
processed_data = set()  # Prevent duplicate data

# stream response
if "text/event-stream" in response.get("contentType", ""):
    for line in response["response"].iter_lines(chunk_size=10):
        line = line.decode("utf-8")        
        if line.startswith('data: '):
            data = line[6:].strip()  # Remove "data:" prefix and whitespace
            if data:  # Only process non-empty data
                # Check for duplicate data
                if data in processed_data:
                    continue
                processed_data.add(data)
                
                data_json = json.loads(data)
                if 'data' in data_json:
                    text = data_json['data']
                    logger.info(f"[data] {text}")
                    current += text
                    containers['result'].markdown(current)
                elif 'result' in data_json:
                    result = data_json['result']
                elif 'tool' in data_json:
                    tool = data_json['tool']
                    input = data_json['input']
                    toolUseId = data_json['toolUseId']
                    if toolUseId not in tool_info_list: # new tool info
                        tool_info_list[toolUseId] = index                                        
                        add_notification(containers, f"Tool: {tool}, Input: {input}")
                    else: # overwrite tool info
                        containers['notification'][tool_info_list[toolUseId]].info(f"Tool: {tool}, Input: {input}")                    
                elif 'toolResult' in data_json:
                    toolResult = data_json['toolResult']
                    toolUseId = data_json['toolUseId']
                    if toolUseId not in tool_result_list:  # new tool result
                        tool_result_list[toolUseId] = index
                        add_notification(containers, f"Tool Result: {toolResult}")
                    else: # overwrite tool result
                        containers['notification'][tool_result_list[toolUseId]].info(f"Tool Result: {toolResult}")
```



## 프로젝트 구조

프로젝트는 **Web UI(`application/`)** 와 **LangGraph Agent Runtime(`runtime_agent/langgraph/`)** 으로 나뉩니다. 루트 [installer.py](./installer.py)는 ECS·VPC·Knowledge Base를 배포하고, [runtime_agent/langgraph/installer.py](./runtime_agent/langgraph/installer.py)는 AgentCore Runtime·ECR·IAM을 배포합니다. UI는 ECS에서 사용자 입력·MCP/Skill·모델 선택과 스트리밍 결과 표시만 담당하고, LLM 추론·MCP·Skill 실행·대화 checkpoint 저장은 AgentCore Runtime 컨테이너에서 수행합니다.

```text
Web UI (ECS)                            AgentCore Runtime
application/server.py                   runtime_agent/langgraph/agent.py
application/web/ (React)                        │
        │                                         ▼
        ▼                                 langgraph_agent.py
application/agentcore_client.py  ──SSE──▶  chat.py · skill.py · mcp_config.py
  invoke_agent_runtime
```

### `application/` — Web UI (ECS)

루트 [Dockerfile](./Dockerfile)로 빌드되어 ECS에 배포됩니다. FastAPI + React SPA이며, AgentCore Runtime을 `invoke_agent_runtime`으로 호출합니다.

```text
application/
├── server.py               # FastAPI 진입점, SPA 정적 파일 서빙
├── task_store.py           # 태스크·메시지·로그인 DynamoDB 저장
├── api/                    # REST + SSE API
├── web/                    # React + Vite 프론트엔드
├── agentcore_client.py     # AgentCore Runtime 호출 (invoke_agent_runtime, SSE 파싱)
├── chat.py                 # UI 측 모델 선택 상태
├── info.py                 # Bedrock/OpenAI 모델 ID·리전·Mantle API 매핑
├── utils.py                # config.json 로드, 공통 유틸
├── notification_queue.py   # SSE 스트리밍 알림 큐
├── bedrock_data_retention.py
├── mcp.list
├── skills.list
└── config.json
```

| 파일 | 역할 |
|------|------|
| `server.py` | FastAPI 앱, `/api/*` REST·SSE, React SPA 서빙 |
| `task_store.py` | New task별 `runtime_session_id`·UI 메시지 영속 |
| `agentcore_client.py` | payload를 Runtime으로 전송, SSE 스트림 처리. 태스크별 `runtime_session_id` 지원 |
| `web/` | 사이드바(New task, Skill, MCP, Model) + 채팅 UI |

## App UI

Web UI는 **FastAPI 백엔드 + React SPA**로 구성됩니다. Streamlit을 대체한 레이아웃이며, ECS(또는 로컬 `8501`)에서 `application/server.py`가 API와 빌드된 정적 파일(`application/web/dist/`)을 함께 제공합니다.

### 기술 스택

| 구분 | 기술 | 용도 |
|------|------|------|
| **백엔드** | FastAPI, uvicorn | REST API, SSE 스트리밍, SPA 정적 파일 서빙 |
| **백엔드** | DynamoDB (`task_store.py`) | User별 task·메시지·`runtime_session_id` 영속 |
| **백엔드** | `agentcore_client.py` | AgentCore Runtime `invoke_agent_runtime` 호출 |
| **프론트엔드** | React 19, TypeScript | SPA UI |
| **프론트엔드** | Vite 6 | 개발 서버·프로덕션 빌드 |
| **프론트엔드** | react-markdown, remark-gfm | Assistant 응답 Markdown 렌더링 |
| **프론트엔드** | CSS (`agent.css`) | 다크 테마 Agent 레이아웃 |
| **인증** | HttpOnly Cookie (`agent_user_id`) + **HMAC-SHA256 서명** | 서버만 아는 키로 서명한 세션 토큰. 평문 `user_id` 쿠키는 거부 |

### 화면 구조

```text
┌─────────────────────────────────────────────────────────────┐
│ UserIdModal (최초 진입 · 쿠키 없음)                          │
│   User ID 입력 → /api/session POST                           │
└─────────────────────────────────────────────────────────────┘
                              │
                              ▼
┌──────────────┬──────────────────────────────────────────────┐
│ Sidebar      │ Main Panel                                   │
│              │                                              │
│ • Brand      │ ChatThread                                   │
│   (project   │   • task 제목 헤더                           │
│    Name)     │   • MessageBubble (user / assistant)         │
│ • New task   │   • ToolCallCard (tool / tool_result)        │
│ • Task list  │   • streaming indicator                      │
│ • Skill (N)  │                                              │
│ • MCP (N)    │ ChatInput                                    │
│ • Model      │   • 메시지 입력 · 전송                       │
│ • Guardrail  │                                              │
└──────────────┴──────────────────────────────────────────────┘
        │
        └── ConfigDrawer (Skill / MCP 다중 선택)
```

| 영역 | 컴포넌트 | 설명 |
|------|----------|------|
| 인증 | `UserIdModal` | User ID 입력 후 쿠키 세션 생성 |
| 사이드바 | `Sidebar`, `TaskListItem` | 태스크 목록, New task, 핀·이름 변경·삭제 |
| 설정 | `ConfigDrawer` | Skill·MCP 체크박스 선택 (태스크별) |
| 채팅 | `ChatThread`, `MessageBubble`, `ChatInput` | 대화 스레드, Markdown·도구 이벤트, 입력 |
| 스트리밍 | `useChatStream` | SSE 이벤트(`token`, `tool`, `tool_result`, `done`) 처리 |

사이드바 상단 **Brand**와 브라우저 탭 제목은 `config.json`의 `projectName`을 사용합니다. 하이픈(`-`)은 공백으로 바꾸고 첫 글자만 대문자로 표시합니다. (예: `agentic-work` → `Agentic work`)

### 프론트엔드 디렉터리 (`application/web/`)

```text
application/web/
├── index.html
├── package.json
├── vite.config.ts
├── src/
│   ├── main.tsx              # React 진입점
│   ├── App.tsx               # 세션·태스크·채팅 상태 관리
│   ├── api.ts                # /api/* fetch·SSE 클라이언트
│   ├── types.ts              # Task, Message, AppConfig 타입
│   ├── formatBrandTitle.ts   # projectName → Brand/탭 제목
│   ├── hooks/
│   │   └── useChatStream.ts  # 채팅 SSE 스트림 훅
│   ├── components/
│   │   ├── UserIdModal.tsx
│   │   ├── Sidebar.tsx
│   │   ├── TaskListItem.tsx
│   │   ├── ConfigDrawer.tsx
│   │   ├── ChatThread.tsx
│   │   ├── MessageBubble.tsx
│   │   ├── ChatInput.tsx
│   │   └── ToolCallCard.tsx
│   └── styles/
│       └── agent.css
└── dist/                     # npm run build 결과 (server.py가 서빙)
```

### Markdown 렌더링

Assistant 메시지는 plain text가 아니라 **Markdown으로 렌더링**됩니다. 별도 파서를 직접 구현하지 않고, `react-markdown` + GFM 플러그인 + CSS 조합을 사용합니다.

| 구분 | 내용 |
|------|------|
| 컴포넌트 | [`MessageBubble.tsx`](./application/web/src/components/MessageBubble.tsx)의 `MarkdownText` |
| 라이브러리 | `react-markdown` — MD → React 컴포넌트 |
| GFM 확장 | `remark-gfm` — 테이블, 체크리스트, 취소선, 자동 링크 등 |
| 스타일 | [`agent.css`](./application/web/src/styles/agent.css)의 `.message-bubble` |

```tsx
function MarkdownText({ content }: { content: string }) {
  return <ReactMarkdown remarkPlugins={[remarkGfm]}>{content}</ReactMarkdown>;
}
```

- **user** 메시지: plain text 그대로 표시
- **assistant** 메시지: `MarkdownText`로 렌더 (`role === "assistant"`일 때만)

`.message-bubble` 하위에서 렌더된 HTML 태그를 꾸밉니다.

| 선택자 | 역할 |
|--------|------|
| `p` | 단락 간격 |
| `pre` | 코드 블록 배경·가로 스크롤 |
| `table` / `th` / `td` | 테이블 테두리·줄바꿈 |
| `code` | 모노스페이스 폰트 |
| `img` | `max-width: 100%` |

### REST / SSE API

| Method | Path | 설명 |
|--------|------|------|
| `GET` | `/api/health` | 헬스체크 |
| `GET`/`POST` | `/api/session` | 세션 조회·생성. 쿠키는 HMAC 서명 토큰 (`v1.<payload>.<sig>`) |
| `DELETE` | `/api/session` | 세션 쿠키 삭제 (로그아웃) |
| `GET` | `/api/config` | 로그인 전: projectName·Google client id·local auth bypass만. 인증 후: Skill·MCP·Model 목록 및 기본값 |
| `GET`/`POST` | `/api/tasks` | 태스크 목록·생성 |
| `GET`/`PATCH`/`DELETE` | `/api/tasks/{id}` | 태스크 조회·수정·삭제 |
| `GET` | `/api/tasks/{id}/messages` | 태스크 메시지 목록 |
| `POST` | `/api/tasks/{id}/chat` | 채팅 SSE 스트림 (`data: {...}`) |

`/docs`, `/redoc`, `/openapi.json`은 기본 비활성입니다(운영 ECS). 로컬에서만 `ENABLE_API_DOCS=1`([run_local.sh](./run_local.sh) 기본값)로 Swagger를 켤 수 있습니다.

채팅 요청은 `agentcore_client.run_agent` → AgentCore Runtime으로 전달되며, 태스크마다 고유한 `runtime_session_id`로 checkpoint가 격리됩니다.

### 세션 쿠키 (HMAC)

`agent_user_id` 쿠키에는 이메일을 평문으로 넣지 않습니다. 로그인 성공 시 서버가 HMAC-SHA256으로 서명한 토큰을 발급하고, `require_user_id` / `GET /api/session`은 서명·만료를 검증한 뒤에만 `user_id`를 신뢰합니다.

| 항목 | 내용 |
|------|------|
| 쿠키 이름 | `agent_user_id` (HttpOnly, SameSite=Lax, Secure on HTTPS) |
| 토큰 형식 | `v1.<base64url(json)>.<base64url(hmac)>` — payload: `{uid, exp}` |
| 서명 키 | Secrets Manager `{project_name}/session-signing-key` → ECS **secrets** `SESSION_SIGNING_KEY` (ARN 주입, task def 평문 없음) |
| 로컬 개발 | env 미설정 시 Secrets Manager 조회 후, 없으면 `application/data/.session_signing_key` 자동 생성 |
| 유효기간 | 기본 **30일** (`SESSION_MAX_AGE_SECONDS`로 조정 가능) |
| 레거시 | 평문 email 쿠키는 **거부** (재로그인 필요) |

구현: [application/session_cookie.py](./application/session_cookie.py), [application/api/routes_auth.py](./application/api/routes_auth.py).  
installer는 `get_or_create_session_signing_key()`로 키를 만들고 ECS task definition의 `secrets.valueFrom`으로 주입합니다 (`environment` 평문·`APP_CONFIG_JSON`에는 넣지 않음). 삭제 시 `uninstaller.delete_session_signing_key_secret()`.

LLM Gateway fallback 키(`llm_gateway_key`)도 동일하게 Secrets Manager `{project_name}/llm-gateway-key` → ECS secrets `LLM_GATEWAY_KEY`로 주입하며, `APP_CONFIG_JSON`에서는 제외합니다. CloudFront 서명 개인키(`CLOUDFRONT_SIGNING_PRIVATE_KEY`)는 `{project}/cloudfront-signing-key` JSON의 `private_key_pem` 필드를 ARN 키 참조로 주입합니다.

### Local 빌드

로컬에서 `application/`(Web UI + FastAPI)을 수정한 뒤 빌드·실행하는 방법입니다. 프로덕션과 동일하게 **빌드된 React 정적 파일**(`application/web/dist/`)을 `application/server.py`가 함께 서빙합니다.

#### 사전 준비

- **Python 3** (시스템 또는 사용자 로컬 환경)
- **Node.js 18+** 및 `npm` (프론트엔드 빌드)
- AgentCore Runtime 호출을 위한 **AWS 자격 증명** (`aws configure` 또는 환경 변수). 상세는 [Local에서 실행하기](#local에서-실행하기) 참조.

```text
# 저장소 루트에서
pip install -r requirements.txt
```

#### 1) 프론트엔드 빌드 (UI 수정 후)

`application/web/src/` 등 React·CSS를 변경했다면 **반드시** 다시 빌드합니다. 빌드 결과는 `application/web/dist/`에 생성되며, `server.py`가 이 경로를 읽습니다.

```text
cd application/web
npm install          # 최초 1회 또는 package.json 변경 시
npm run build        # tsc + vite build → dist/
cd ../..
```

빌드만 다시 하고 서버는 그대로 두는 경우에도, 브라우저에서 **강력 새로고침**(캐시 무시)을 하거나 시크릿 창으로 확인하는 것이 좋습니다.

#### 2) 백엔드 실행

로컬 개발 시 Web UI 백엔드는 **Docker 없이 uvicorn**으로 실행하고, Agent 추론은 **항상 AgentCore Runtime**(`invoke_agent_runtime`)을 사용합니다. `run_agent_in_docker` / `localhost:8080` 로컬 Docker agent 경로는 사용하지 않습니다.

`routes_chat.py`, `agentcore_client.py` 등 Python 코드를 수정했다면 서버를 **재시작**해야 반영됩니다.

```text
# 저장소 루트에서
uvicorn application.server:app --host 0.0.0.0 --port 8501
```

브라우저에서 [http://localhost:8501](http://localhost:8501) 로 접속합니다. 최초 진입 시 User ID를 입력하면 HttpOnly 쿠키로 세션이 유지됩니다.

| 확인 항목 | URL / 방법 |
|-----------|------------|
| 헬스체크 | `GET http://localhost:8501/api/health` |
| UI 미빌드 시 | `Frontend not built` — 위 1) 단계 실행 후 서버 재시작 |
| 태스크·메시지 DB | DynamoDB `{projectName}-tasks` / `-messages` / `-login-events` (로컬은 DynamoDB Local) |

#### 3) (선택) 프론트엔드만 핫 리로드

UI만 빠르게 볼 때는 Vite 개발 서버를 쓸 수 있습니다. `/api`는 `vite.config.ts`에서 `8501`로 프록시되므로 **백엔드는 별도 터미널에서 실행**해야 합니다.

```text
# 터미널 1 — API
uvicorn application.server:app --host 0.0.0.0 --port 8501

# 터미널 2 — UI (소스 수정 시 자동 반영)
cd application/web
npm run dev
```

개발 서버 주소: [http://localhost:5173](http://localhost:5173)

#### 수정 범위별 체크리스트

| 수정 위치 | 필요 작업 |
|-----------|-----------|
| `application/web/src/**` | `npm run build` (또는 `npm run dev`) |
| `application/api/**`, `application/*.py` | `uvicorn` **재시작** |
| `application/web/dist/`만 배포·확인 | 빌드 후 서버 재시작 불필요(정적 파일만 갱신 시 재시작 권장) |
| `runtime_agent/langgraph/**` (에이전트 로직) | Docker 이미지 재빌드 + AgentCore Runtime 재배포 ([LangGraph Agent](#runtime_agentlanggraph--langgraph-agent-agentcore-runtime) 참조). Web UI만으로는 반영되지 않음 |

#### 한 번에 빌드 후 실행 (요약)

```text
cd application/web && npm install && npm run build
cd ../..
uvicorn application.server:app --host 0.0.0.0 --port 8501
```

브라우저: `http://localhost:8501` (프론트엔드 + API 동일 포트). Agent 추론은 AgentCore Runtime을 사용합니다.

### SSE timeout Error

배포 환경(CloudFront → ALB → ECS)에서 **도구 실행이 길어질 때** assistant 응답이 화면에 나타나지 않는 현상입니다. 로컬(`uvicorn` 직접 실행)에서는 CloudFront/ALB가 없어 동일 질의가 정상 동작할 수 있습니다.

#### 증상

- 사용자 메시지만 보이고 assistant 응답·이미지가 비어 있음
- ECS·AgentCore Runtime 로그에는 `final_output`, 도구 호출(`websearch`, `execute_code` 등)이 **정상**으로 기록됨
- 긴 질의(웹 검색 + 코드 실행 + S3 업로드 등)에서 재현되기 쉬움

#### 원인

| 구간 | 기본값 | 문제 |
|------|--------|------|
| CloudFront ALB origin **Origin Read Timeout** | 30초 | 도구 실행 중 SSE `data:` 이벤트가 30초 이상 없으면 CloudFront가 origin 연결을 끊음 |
| ALB **idle timeout** | 60초 | 긴 스트림에서 ALB가 유휴 연결을 먼저 종료할 수 있음 |
| App **AGENT_STREAM_TIMEOUT** | 1200초 | SSE 소비 루프가 이 시간을 넘기면 `Agent timeout`으로 종료. 이전 300초에서는 긴 docx/코드 수정 루프가 잘림 |
| 프론트엔드 | `done` 이벤트 대기 | 스트림이 조기 종료되면 optimistic UI만 남고 assistant 메시지가 확정되지 않음 |

백엔드(`agentcore_client.py`)까지는 응답이 도달하지만, **CloudFront → 브라우저** 구간에서 SSE가 끊기는 것이 핵심입니다.

#### 적용한 조치 (즉시·단기)

**즉시 — 인프라 (`installer.py`, 기존 배포 재실행 시 자동 반영)**

- CloudFront ALB origin `OriginReadTimeout`: **30 → 120초**
- ALB `idle_timeout.timeout_seconds`: **60 → 120초**

**단기 — 애플리케이션**

- `application/api/routes_chat.py`: 도구 실행 대기 중 **15초마다 SSE heartbeat** (`: keepalive\n\n`) 전송
- `application/services/chat_stream_service.py`: `AGENT_STREAM_TIMEOUT_SECONDS=1200`. 타임아웃/클라이언트 끊김 후에도 agent worker 완료 시 **late persist**로 assistant 메시지를 DB에 저장(새로고침 시 노출)
- `application/web/src/hooks/useChatStream.ts`: `done` 없이 스트림이 종료되면 **에러 메시지** 표시

#### 배포·확인

```bash
# 인프라 타임아웃 갱신 (기존 CloudFront/ALB 재사용 시에도 timeout 업데이트)
python installer.py

# Web UI + API (heartbeat·프론트 에러 처리)
cd application/web && npm install && npm run build
cd ../..
# ECS 이미지 재빌드·배포 후 서비스 재시작
```

확인: CloudFront URL에서 도구가 많은 질의(예: *강남역 맛집 정보를 사진과 함께*) 후 assistant 응답·`done` 이벤트 수신.

### Task store (DynamoDB)

Web UI의 **태스크·메시지·로그인 이력**은 DynamoDB에 저장합니다. 이전에는 ECS task마다 per-user SQLite working copy를 두고 S3 Files로 파일 통째로 sync했기 때문에, 여러 컴퓨터(=서로 다른 ECS task)에서 로그인하면 오래된 복사본이 최신 파일을 덮어써 task 정보가 과거로 돌아가는 문제가 있었습니다. 이제 모든 쓰기가 필드 단위 단일 item 연산이라 이런 덮어쓰기가 발생하지 않습니다.

| 테이블 | PK / SK | 용도 |
|--------|---------|------|
| `{projectName}-tasks` | `user_id` / `task_id` | task 메타데이터, `message_count` 카운터. Google 로그인 허용 목록은 `APP#allowlist` / `META#ids` |
| `{projectName}-messages` | `task_id` / `message_id` (+ LSI `task_id-created_at-index`) | 메시지 (시간순 조회는 LSI, strongly consistent) |
| `{projectName}-login-events` | `user_id` / `sk` (`logged_at#id`) | 대시보드용 로그인 이력 |

`projectName`은 `application/config.json`(기본 `agentic-work`)을 따르며, `TASKS_TABLE` / `MESSAGES_TABLE` / `LOGIN_EVENTS_TABLE` 환경 변수로 개별 이름을 덮어쓸 수 있습니다.

관련 코드:

| 파일 | 역할 |
|------|------|
| `application/task_store.py` | DynamoDB 구현 (공개 함수 시그니처는 SQLite 시절과 동일) |
| `installer.py` | `create_task_store_tables()` + ECS task role 정책, 단독 실행: `python installer.py --task-store-only` |
| `migrate_sqlite_to_dynamodb.py` | 기존 SQLite DB → DynamoDB 이관 (idempotent, 최신 `updated_at` 우선 병합) |
| `application/graph_jobs.py` | graph 파이프라인 실행 시 DynamoDB에서 임시 SQLite로 export (`task_store.export_user_sqlite`) |

메시지 한 건은 LSI 사본을 포함해 DynamoDB 400KB 제한을 받으므로 payload를 약 180KB로 제한합니다. 초과 시 `tool_events`를 줄이고, 그래도 크면 `content`를 잘라 저장합니다.

로컬 개발: `./run_local.sh`가 DynamoDB Local(Docker, `application/data/dynamodb`에 영속화)을 띄우고 `DYNAMODB_ENDPOINT_URL`을 설정합니다. 테이블은 앱 시작 시 자동 생성됩니다. 실제 AWS 테이블을 쓰려면 `DYNAMODB_ENDPOINT_URL` 없이 실행합니다(테이블은 installer가 생성).

#### 기존 SQLite 데이터 이관

```bash
# 1) 테이블/IAM 생성 (신규 배포는 python installer.py 가 자동 수행)
python installer.py --task-store-only

# 2) 사전 확인 (쓰기 없음)
python migrate_sqlite_to_dynamodb.py --source application/data --source /path/to/session_storage --dry-run

# 3) 이관. S3 버전닝이 켜져 있으면 과거로 덮어써진 복사본까지 병합해 복구할 수 있습니다.
python migrate_sqlite_to_dynamodb.py --source application/data \
  --s3-bucket <bucket> --s3-prefix app-data/ --s3-include-versions
```

컷오버 순서: 테이블 생성 → 이관 → 새 이미지 배포 → (이전 컨테이너가 쓴 델타가 있으면) 이관 재실행. 이관 후 SQLite 파일은 롤백용으로 보관하세요.

### `runtime_agent/langgraph/` — LangGraph Agent (AgentCore Runtime)

[runtime_agent/langgraph/Dockerfile](./runtime_agent/langgraph/Dockerfile)로 arm64 이미지를 빌드하고, [runtime_agent/langgraph/installer.py](./runtime_agent/langgraph/installer.py)로 AgentCore Runtime·IAM·ECR을 배포합니다.

```text
runtime_agent/langgraph/
├── agent.py                # BedrockAgentCoreApp 엔트리포인트, payload 파싱·스트리밍 응답
├── langgraph_agent.py      # LangGraph StateGraph, LLM 호출, 도구 바인딩
├── chat.py                 # LLM 빌드(Bedrock/Mantle), MCP 클라이언트, AsyncSqliteSaver checkpoint (working + persist)
├── info.py                 # Runtime 모델 ID·리전·mantle_api 매핑 (application/info.py와 동일)
├── skill.py                # SkillManager, get_skill_instructions 도구
├── memory_tool.py          # 내장 @tool recall_memory (Memory 토글이 켜져 있을 때만 등록)
├── mcp_memory.py           # recall_memory 구현: AgentCore Memory retrieve/list/get, namespace 소유 검사
├── agentcore_memory.py     # memory_id·actor_id 해석, strategy, event 저장
├── mcp_config.py           # 선택된 MCP → stdio subprocess / Gateway URL 매핑
├── mcp_server_trade_info.py
├── trade_info.py           # trade info 데이터 로더
├── agentcore_sigv4_auth.py # AgentCore Gateway MCP용 SigV4 httpx Auth
├── bedrock_data_retention.py  # Mantle bearer token, data retention opt-in
├── utils.py                # config 로드, Tavily API key(Secrets Manager) 등
├── installer.py            # AgentCore Runtime·IAM·ECR 배포
├── uninstaller.py          # Runtime·IAM·ECR 삭제
├── test_runtime_remote.py  # Runtime 원격 invoke 테스트
├── mcp.list                # 지원 MCP 목록
├── skills.list             # 지원 Skill 목록
├── mcp.env                 # MCP 환경 변수 예시
├── Dockerfile              # AgentCore Runtime 컨테이너 이미지
├── config.json             # Knowledge Base ID, region, projectName 등
└── skills/                 # Skill 정의 (아래 참조)
    ├── docx/
    ├── pdf/
    ├── pptx/
    ├── xlsx/
    ├── skill-creator/
    ├── subway/             # skills.list의 seoul-subway
    └── korea-weather/
```

| 구분 | 모듈 | 설명 |
|------|------|------|
| **엔트리포인트** | `agent.py` | AgentCore 요청 수신 → `chat.update`로 모델·user_id 반영 → `langgraph_agent` 실행 |
| **추론·메모리** | `langgraph_agent.py`, `chat.py` | StateGraph agent/tool 루프, Bedrock·Mantle LLM, working `/tmp` + persistent `/mnt/workspace/checkpoints/` checkpoint |
| **MCP** | `mcp_config.py`, `mcp_server_*.py` | UI에서 선택된 MCP를 stdio subprocess 또는 AgentCore Gateway로 기동 |
| **Memory** | `memory_tool.py`, `mcp_memory.py`, `agentcore_memory.py` | 에이전트 프로세스 안의 `recall_memory` 도구(MCP 아님). 토글이 켜져 있을 때만 등록 |
| **Skill** | `skill.py`, `skills/` | `SKILL.md` 기반 지침. `get_skill_instructions` 도구로 로드 |
| **인증·모델** | `agentcore_sigv4_auth.py`, `bedrock_data_retention.py`, `info.py` | Gateway SigV4, Mantle bearer token, 모델 프로필 |
| **설정·배포** | `utils.py`, `installer.py`, `config.json` | AWS 리소스 연동, Secrets Manager, Runtime/IAM 배포 |

**MCP 목록 (`mcp.list`)**: aws-document, trade info, websearch, web_fetch, tavily, notion, …  
(`memory`는 더 이상 MCP가 아닙니다. Settings의 Memory 토글이 켜져 있을 때 등록되는 내장 도구입니다. 아래 [Memory](#memory) 참고)

**Skill 목록 (`skills.list`)**: docx, pdf, pptx, xlsx, skill-creator, seoul-subway, korea-weather, my-schedule, myslide, qa-adviser, …  
(vault는 로컬 skill이 아니라 **use-vault MCP + Skills over MCP** — `skills-over-mcp.md` 참고)

> OpenAI GPT 5.4/5.5는 Bedrock Mantle Responses API(`mantle_api: "responses"`)를 사용합니다. Runtime IAM 정책(`installer.py`의 `BedrockMantleAccess`)에 모델이 호출하는 Mantle 리전(예: `us-east-2`)이 포함되어야 합니다.

### Skill 구조 (`runtime_agent/langgraph/skills/`)

각 Skill은 `SKILL.md` 파일이 핵심이며, 필요에 따라 `scripts/`, `references/`, `assets/` 등의 보조 폴더를 포함할 수 있습니다. `application/skills.list`의 이름과 `runtime_agent/langgraph/skills/` 하위 디렉터리가 대응합니다. (`seoul-subway` → `subway/`)

```text
skills/
├── docx/
│   ├── SKILL.md          # YAML 프론트매터 + 상세 지침
│   └── scripts/          # 문서 처리 스크립트
├── pptx/
│   └── SKILL.md
├── xlsx/
│   └── SKILL.md
├── pdf/
│   └── SKILL.md
├── skill-creator/
│   └── SKILL.md
├── subway/               # seoul-subway
│   └── SKILL.md
├── my-schedule/
│   ├── SKILL.md
│   └── scripts/
│       ├── manage_schedule.py
│       └── lib_schedule.py
└── korea-weather/
    ├── SKILL.md
    └── scripts/
        ├── get_weather.py
        └── recall_home_location.py
```

## Runtime Agent

LangGraph agent는 [runtime_agent/langgraph/](./runtime_agent/langgraph/)에 구현되어 있으며, AgentCore Runtime 컨테이너에서 `agent.py`의 `BedrockAgentCoreApp` 엔트리포인트로 실행됩니다.

### IAM 인증

LangGraph agent에 대한 이미지를 [runtime_agent/langgraph/Dockerfile](./runtime_agent/langgraph/Dockerfile)을 이용해 빌드후 ECR에 배포합니다. 또한, Agent Runtime 배포 시 IAM 인증을 사용합니다. [create_agent_runtime](https://boto3.amazonaws.com/v1/documentation/api/latest/reference/services/bedrock-agentcore-control/client/create_agent_runtime.html)에서 authorizerConfiguration을 포함하지 않은 경우에 IAM으로 인증하게 됩니다. Runtime 생성시 client는 bedrock-agentcore-control을 사용하고 Agent 이미지에 대한 ECR 경로를 가지고 있어야 합니다. 

Agent에서 외부 AgentCore endpoint로 요청을 보낼때에는 아래와 같이 IAM 인증을 수행하기 위하여 request에 X-Amz-Security-Token을 포함합니다. 이를 위해 httpx의 event hook을 이용해 아래와 같이 구현할 수 있습니다. 상세코드는 [runtime_agent/langgraph/agent.py](./runtime_agent/langgraph/agent.py)을 참조합니다.

```python
original_init = httpx.AsyncClient.__init__
def patched_init(self, *args, **kwargs):
    # Add SigV4 signing event hook if needed
    async def sign_request(request: httpx.Request) -> None:
        """Sign the request with AWS SigV4 including the body"""
        # Only sign requests to bedrock-agentcore
        if "bedrock-agentcore" not in str(request.url):
            return
        
        # Get credentials
        boto_session = boto3.Session()
        credentials = boto_session.get_credentials().get_frozen_credentials()
        
        # Parse URL
        parsed_url = urlparse(str(request.url))
        host = parsed_url.netloc
        
        # Generate timestamp
        timestamp = datetime.now(timezone.utc).strftime('%Y%m%dT%H%M%SZ')
        
        # Read request body if available
        body = None
        if request.content:
            if isinstance(request.content, bytes):
                body = request.content
            else:
                try:
                    body = await request.aread()
                    if hasattr(request, '_content'):
                        request._content = body
                except Exception:
                    pass
        
        # Create AWS request headers
        aws_headers = {
            'host': host,
            'x-amz-date': timestamp,
            'Content-Type': request.headers.get('Content-Type', 'application/json'),
            'Accept': request.headers.get('Accept', 'application/json, text/event-stream')
        }
        
        if body:
            aws_headers['Content-Length'] = str(len(body))
        
        # Create AWS request for signing
        aws_request = AWSRequest(
            method=request.method,
            url=str(request.url),
            headers=aws_headers,
            data=body
        )
        
        # Sign the request
        region = utils.load_config().get("region", "us-west-2")
        auth = BotocoreSigV4Auth(credentials, "bedrock-agentcore", region)
        auth.add_auth(aws_request)
        
        # Update request headers
        request.headers['X-Amz-Date'] = timestamp
        request.headers['Authorization'] = aws_request.headers['Authorization']
        
        if credentials.token:
            request.headers['X-Amz-Security-Token'] = credentials.token
    
    # Add event_hooks to kwargs if not already present
    if 'event_hooks' not in kwargs:
        kwargs['event_hooks'] = {'request': [], 'response': []}
    elif not isinstance(kwargs['event_hooks'], dict):
        kwargs['event_hooks'] = {'request': [], 'response': []}
    
    if 'request' not in kwargs['event_hooks']:
        kwargs['event_hooks']['request'] = []
    
    # Add the sign_request hook
    kwargs['event_hooks']['request'].append(sign_request)

    # Call original init with modified kwargs
    original_init(self, *args, **kwargs)
```

Streamlit에서 입력하면 AgentCore endpoint로 전달되는데 이때에 아래와 같이 BedrockAgentCoreApp의 entrypoint로 받아서 실행합니다.

```python
import httpx
from bedrock_agentcore.runtime import BedrockAgentCoreApp
from langchain.mcp import MCPAdapter

app = BedrockAgentCoreApp()

@app.entrypoint
async def agent_langgraph(payload):
    httpx.AsyncClient.__init__ = patched_init
    
    tools = []
    for server_name, params in server_params.items():
        async with MCPAdapter({"mcpServers": {server_name: params}}) as adapter:
            tools.extend(await adapter.list_tools())
    
    app = langgraph_agent.buildChatAgentWithHistory(tools)
    config = {
        "recursion_limit": 50,
        "configurable": {"thread_id": user_id},
        "tools": tools,
        "system_prompt": None
    }
    
    inputs = {"messages": [HumanMessage(content=query)]}
            
    value = final_output = None
    async for output in app.astream(inputs, config):
        for key, value in output.items():
            logger.info(f"--> key: {key}, value: {value}")

            if key == "messages" or key == "agent":
                if isinstance(value, dict) and "messages" in value:
                    final_output = value
                elif isinstance(value, list):
                    final_output = {"messages": value, "image_url": []}
                else:
                    final_output = {"messages": [value], "image_url": []}
```


## 세션별 파일 격리

AgentCore Runtime의 `/mnt/workspace`는 이전에 S3 Files(NFS)로 버킷 루트 전체를 마운트했기 때문에, 에이전트가 실행한 코드가 `/mnt/workspace`를 직접 열면 다른 사용자의 파일이 보이는 문제가 있었습니다. 사용자 구분은 `{user}/...` 폴더와 애플리케이션 코드(`file_ref_guard.py`)에만 의존했습니다. 이를 AgentCore Runtime **platform V2**의 `s3BucketMount`로 바꿔, 세션마다 자기 prefix만 마운트하도록 했습니다.

### 동작 방식

| 구분 | 이전 (S3 Files) | 현재 (`s3BucketMount`) |
|------|----------------|------------------------|
| 마운트 대상 | 버킷 루트 전체 (NFS access point) | `users/{runtimeSessionId}/` 만 |
| Runtime platform | V1 + VPC 모드 | **V2** + PUBLIC 모드 |
| 필요한 인프라 | file system, mount target, access point, sync role, NFS 2049 보안 그룹 | 없음 (AgentCore가 Mountpoint for Amazon S3 실행) |
| 격리 경계 | 애플리케이션 코드 | AgentCore 마운트 + IAM 조건 |

```mermaid
flowchart LR
    A["사용자 A<br/>session = HMAC(A)"] -->|"mount /mnt/workspace"| PA["s3://bucket/users/&lt;sid-A&gt;/A/..."]
    B["사용자 B<br/>session = HMAC(B)"] -->|"mount /mnt/workspace"| PB["s3://bucket/users/&lt;sid-B&gt;/B/..."]
    PA --- S3[(S3 Bucket)]
    PB --- S3
```

Runtime 생성 시 설정은 다음과 같습니다([runtime_agent/langgraph/installer.py](./runtime_agent/langgraph/installer.py)).

```python
filesystemConfigurations=[{
    "s3BucketMount": {
        "bucket": "<project bucket>",
        "prefix": "users/{runtimeSessionId}/",
        "mountPath": "/mnt/workspace",
    }
}]
platformVersion="V2"
networkConfiguration={"networkMode": "PUBLIC"}
```

`{runtimeSessionId}`는 AgentCore가 invoke 시점의 세션 ID로 치환합니다. 세션 ID는 33~256자의 영숫자, `_`, `-`여야 하며, 아래의 사용자별 UUID(36자)가 이 조건을 만족합니다.

### 세션 ID 설계

이 프로젝트에서 AgentCore에 전달하는 세션 ID와 애플리케이션의 task 세션 ID는 분리되어 있습니다.

| ID | 값 | 용도 |
|----|----|------|
| AgentCore `runtimeSessionId` (헤더) | **사용자별 고정** HMAC-SHA256 → UUIDv5 | S3 마운트 prefix 결정 (`users/{sid}/`) |
| 애플리케이션 `runtime_session_id` (payload) | task마다 `uuid4()` | LangGraph checkpoint, thread_id, 취소 플래그 |

- `workspace_session_id(user_id)`([application/agentcore_runtime.py](./application/agentcore_runtime.py))는 서버 비밀키로 HMAC을 계산하므로, user_id를 알아도 세션 ID를 계산할 수 없습니다.
- 대화 이력은 task별 `runtime_session_id`로 계속 분리되므로, 같은 사용자의 task끼리 대화가 섞이지 않습니다.
- 서명된 identity token에 `wsid` claim을 추가했습니다. Runtime은 HTTP 세션 헤더가 이 값과 같은지 검증합니다([runtime_identity.py](./runtime_agent/langgraph/runtime_identity.py)).

### 객체 키 규칙

ECS에서 Runtime이 읽어야 하는 파일을 S3 API로 올릴 때는 `session_object_key()`([application/utils.py](./application/utils.py))를 거쳐 `users/{sid}/{user}/...` 형태로 저장합니다. 대상은 `upload/`, `skills/`, `llm-wiki/`, `documents/`입니다. Conversation Map 산출물 `{user}/graph/`는 세션 prefix로 올리지 않습니다. Runtime에서는 `/mnt/workspace/{user}/upload/x`가 `users/{sid}/{user}/upload/x` 객체에 대응합니다([chat.py](./runtime_agent/langgraph/chat.py)).

CloudFront로 공개되는 `{user}/artifacts/`, `images/`, `docs/`는 이전과 같이 버킷 루트에 둡니다.

ECS의 `/mnt/app-data`(S3 Files)는 Runtime과 다른 경로이므로, 마운트를 공유하던 동기화는 더 이상 동작하지 않습니다. 이 때문에 `_on_shared_s3files_mount()`는 항상 False를 반환하고 S3 API 미러를 수행합니다.

### IAM 이중 방어

Runtime 실행 역할은 세션 컨텍스트 키 `aws:AgentCoreRuntimeSourceSid`(호출 중인 세션 ID)로 접근 범위를 제한합니다. 마운트 설정이 잘못되어도 다른 세션의 prefix는 IAM에서 거부됩니다.

```json
{
  "Sid": "SessionMountList",
  "Effect": "Allow",
  "Action": "s3:ListBucket",
  "Resource": "arn:aws:s3:::<bucket>",
  "Condition": {"StringLike": {"s3:prefix": [
    "users/${aws:AgentCoreRuntimeSourceSid}/*",
    "users/${aws:AgentCoreRuntimeSourceSid}"
  ]}}
},
{
  "Sid": "SessionMountObjects",
  "Effect": "Allow",
  "Action": ["s3:GetObject", "s3:PutObject", "s3:AbortMultipartUpload", "s3:DeleteObject"],
  "Resource": "arn:aws:s3:::<bucket>/users/${aws:AgentCoreRuntimeSourceSid}/*"
}
```

### 제약과 주의사항

- Mountpoint for Amazon S3 기반이므로 append, in-place 수정, rename, symlink는 지원하지 않습니다. 새 파일 순차 쓰기, 전체 교체, 삭제만 가능합니다.
- 같은 사용자의 여러 task는 같은 세션(microVM)과 같은 마운트를 공유합니다. 격리 경계는 사용자 단위입니다.
- 기존 runtime을 `update_agent_runtime`으로 V2로 바꿀 수 있는지, 그리고 기존 `{user}/...` 데이터를 `users/{sid}/{user}/...`로 옮기는 작업은 아직 검증하지 않았습니다.
- [installer.py](./installer.py)는 Runtime용 S3 Files를 더 이상 만들지 않습니다. 기존 환경의 S3 Files 리소스 정리는 [uninstaller.py](./uninstaller.py)가 기존 방식대로 처리합니다. 이전 방식은 [s3files.md](./s3files.md)에 남아 있습니다.

## Session Storage

AgentCore Runtime에서 대화 context를 유지하기 위해 LangGraph **AsyncSqliteSaver**가 태스크(`runtime_session_id`)별 SQLite 파일에 대화 이력을 저장합니다. 이력은 **로컬 `/tmp`의 working DB**에서 읽고 쓰며, 요청이 끝날 때마다 **S3 버킷의 `checkpoints/`에 정리한 사본을 올립니다.** microVM이 새로 뜬 뒤(cold start)에는 `/tmp`에 DB가 없으므로 S3에서 복원합니다. 공유 파일시스템(S3 Files, NFS)과 managed `sessionStorage`는 checkpoint에 쓰지 않습니다.

`/mnt/workspace`는 checkpoint와 별개로, 에이전트가 만드는 파일(업로드, skills, graph 등)을 위한 **세션별 S3 마운트**입니다. ([세션별 파일 격리](#세션별-파일-격리) 참조)

### 저장 구조 (working `/tmp` + S3)

[runtime_agent/langgraph/chat.py](./runtime_agent/langgraph/chat.py)의 `ensure_checkpointer()`가 AsyncSqliteSaver를 초기화하고, `buildChatAgentWithHistory()`가 이를 checkpointer로 사용합니다. 저장·복원은 [runtime_agent/langgraph/checkpoint_s3.py](./runtime_agent/langgraph/checkpoint_s3.py)가 맡습니다.

| 구분 | 경로 | 역할 |
|------|------|------|
| **Working (런타임)** | `/tmp/langgraph-checkpoints/{runtime_session_id}/langgraph_checkpoints.sqlite` | invoke 처리 중 LangGraph가 읽고 쓰는 DB. microVM이 살아 있는 동안은 항상 이 파일이 최신입니다. |
| **Persistent (영속)** | `s3://{bucket}/checkpoints/{user 해시}/{runtime_session_id}/langgraph_checkpoints.sqlite` | cold start 후 복원용. 요청 종료 시 정리한 사본을 올립니다. |
| **Legacy (session_id 없음)** | 로컬 `LEGACY_CHECKPOINT_DB` | `runtime_session_id`가 전달되지 않을 때만 사용합니다. |

동작 순서는 다음과 같습니다.

1. 요청이 오면 `/tmp`에 working DB가 있는지 봅니다. **있으면 그대로 씁니다.** (S3 사본보다 항상 최신)
2. 없으면(cold start) S3 객체를 내려받아 `/tmp`에 복원합니다. S3에도 없으면 새 DB를 만듭니다.
3. 요청이 끝나면 WAL을 flush하고, 오래된 checkpoint를 정리한 사본을 S3에 올립니다.

S3 사본은 `(thread_id, checkpoint_ns)`마다 **가장 최근 checkpoint만** 남깁니다. 앱이 과거 checkpoint로 되돌아가지 않기 때문에, 이력이 쌓여 파일이 수백 MB로 커지는 것을 막습니다. 업로드는 SSE-S3(`AES256`)로 암호화하고, 512 MB를 넘으면 올리지 않습니다.

S3 키에는 사용자 ID의 SHA-256 해시(앞 32자)가 들어갑니다. 사용자가 확인되지 않으면(`agent`, `default`, 빈 값) 키를 만들지 않으므로, **세션 ID만으로는 다른 사용자의 checkpoint를 가리킬 수 없습니다.**

| 구분 | Strands (참고) | LangGraph (본 프로젝트) |
|------|----------------|-------------------------|
| 저장소 | `FileSessionManager(storage_dir="/mnt/workspace")` | AsyncSqliteSaver (working `/tmp/...` + S3 `checkpoints/...`) |
| 세션 키 | `session_id` | `config["configurable"]["thread_id"]` = 태스크 `runtime_session_id` |

```python
# chat.py — 요약
def get_checkpoint_db_path() -> str:
    # 런타임 working DB (로컬 디스크)
    return f"/tmp/langgraph-checkpoints/{session_id}/langgraph_checkpoints.sqlite"

def _restore_from_session_storage(working_db: str) -> None:
    # working DB가 있으면 그대로 사용. 없을 때만 S3에서 내려받는다.
    if _checkpoint_db_ready(working_db):
        return
    checkpoint_s3.restore(session_id, working_db, bucket=..., user_id=user_id)

async def persist_checkpoint_to_session_storage() -> None:
    # WAL flush 후 정리한 사본을 S3에 업로드 (실패해도 예외를 던지지 않음)
    await conn.execute("PRAGMA wal_checkpoint(TRUNCATE)")
    await asyncio.to_thread(checkpoint_s3.upload, session_id, working_db, ...)
```

[runtime_agent/langgraph/agent.py](./runtime_agent/langgraph/agent.py)는 요청 시작 시 payload의 `runtime_session_id`로 세션을 바인딩하고, `finally`에서 영속화합니다.

```python
# agent.py — 요청 처리
chat.set_checkpoint_session_id(runtime_session_id)
app, config = await chat.create_agent(..., runtime_session_id=runtime_session_id)
try:
    async for stream in app.astream(inputs, config, stream_mode="messages"):
        ...
finally:
    await chat.persist_checkpoint_to_session_storage()
```

`buildChatAgentWithHistory()`는 compile 시 checkpointer를 전달합니다.

```python
return workflow.compile(checkpointer=chat.checkpointer)
```

#### Runtime IAM

checkpoint 업로드·복원은 마운트가 아니라 S3 API로 하므로, Runtime 실행 역할([runtime_agent/langgraph/installer.py](./runtime_agent/langgraph/installer.py))에 `checkpoints/*`에 대한 `s3:GetObject`/`s3:PutObject`만 허용합니다. `s3:ListBucket`은 주지 않아서 한 세션이 다른 세션의 checkpoint 목록을 볼 수 없습니다. (이 때문에 없는 키는 404가 아니라 403으로 응답되며, 복원 코드는 둘을 같은 "저장된 checkpoint 없음"으로 처리합니다.)

### 클라이언트 runtimeSessionId

Web UI 클라이언트([application/task_store.py](./application/task_store.py))는 **태스크 생성 시 `runtime_session_id`(UUID)** 를 발급하고, [application/agentcore_client.py](./application/agentcore_client.py)가 payload의 `runtime_session_id`로 전달합니다. (AgentCore 헤더의 `runtimeSessionId`는 사용자별 값이며, checkpoint 키와는 별개입니다. [세션 ID 설계](#세션-id-설계) 참조)

```python
# task_store.py — create_task()
runtime_session_id = str(uuid.uuid4())
```

```mermaid
sequenceDiagram
    participant UI as Web UI
    participant Client as agentcore_client
    participant AC as AgentCore Runtime
    participant LG as LangGraph

    UI->>Client: task.runtime_session_id, user_id
    Client->>AC: invoke(payload.runtime_session_id=task.runtime_session_id)
    AC->>LG: set_checkpoint_session_id + ensure_checkpointer
    LG->>LG: /tmp working DB 확인 (없으면 S3 checkpoints/에서 복원)
    AC->>LG: astream(..., thread_id=runtime_session_id)
    LG->>LG: AsyncSqliteSaver (working DB)
    AC->>LG: persist_checkpoint_to_session_storage
    LG->>LG: 정리한 사본을 S3 checkpoints/{user 해시}/{id}/ 에 업로드
    Client->>AC: 다음 턴 (동일 runtime_session_id)
    LG->>LG: thread_id로 이전 checkpoint 로드
```

### 환경 변수

| 변수 | 기본값 | 설명 |
|------|--------|------|
| `SESSION_STORAGE_DIR` | `/mnt/workspace` (마운트 시) | 사용자별 작업 디렉터리 루트 (`{user}/artifacts`, `skills` 등). checkpoint 위치와는 무관합니다. |

로컬에서 마운트 없이 실행할 때는 `/mnt/workspace`가 없으면 `runtime_agent/langgraph/.session_storage`를 사용합니다. working DB는 항상 `/tmp/langgraph-checkpoints/{session_id}/`에 생성됩니다.

### 주의사항

- **배포 후에도 유지됩니다.** checkpoint가 S3에 있으므로 Runtime version을 업데이트해도 복원됩니다. (managed `sessionStorage`는 version 업데이트와 14일 idle 시 초기화되어 이 용도에 맞지 않습니다.)
- **태스크별 격리**: Web UI 태스크마다 `runtime_session_id`(UUID)가 다르므로 checkpoint도 `checkpoints/{user 해시}/{runtime_session_id}/` 아래로 분리됩니다.
- **요청마다 agent 재생성**: `agent.py`는 매 요청 `create_agent()`를 호출하지만, `ensure_checkpointer()`가 working DB를 열고 `thread_id`가 같으면 history를 복원합니다.
- **요청 종료 시 persist 필수**: `persist_checkpoint_to_session_storage()`가 호출되어야 cold start 후 S3에서 복원됩니다. `agent.py`의 `finally` 블록에서 자동 호출합니다. 업로드가 실패해도 응답은 막지 않지만, 그 요청의 이력은 cold start 후 사라질 수 있습니다.
- **SQLite lock 없음**: working DB가 로컬 디스크라 NFS lock 문제가 없습니다. `busy_timeout`과 재시도는 그대로 두었고, DB를 열지 못하면 `MemorySaver`로 폴백합니다.
- **의존성**: [runtime_agent/langgraph/Dockerfile](./runtime_agent/langgraph/Dockerfile)에 `langgraph-checkpoint-sqlite`, `aiosqlite`가 포함되어 있습니다.

### 세션 관리

AgentCore Runtime에서 대화 history를 유지하려면 **태스크별 `runtime_session_id`**, LangGraph **checkpointer**(working `/tmp` + S3 사본)가 함께 동작해야 합니다. 상세 구현은 위 [Session Storage](#session-storage) 절을 참조합니다. 대화 이력은 `/mnt/workspace`가 아니라 S3 API로 저장하므로, 마운트 설정과는 독립입니다.

#### 세션 ID 두 가지

| ID | 값 | 용도 |
|----|----|------|
| AgentCore `runtimeSessionId` (헤더) | 사용자별 고정 HMAC UUID | microVM 세션, `/mnt/workspace` 마운트 prefix |
| 애플리케이션 `runtime_session_id` (payload) | 태스크마다 `uuid4()` | LangGraph `thread_id`, checkpoint 키, 취소 플래그 |

같은 사용자의 태스크는 같은 microVM 세션을 공유하지만, checkpoint는 태스크 ID별로 따로 저장되어 대화가 섞이지 않습니다.

#### maxLifetime · idleRuntimeSessionTimeout (lifecycle)

[Lifecycle settings](https://docs.aws.amazon.com/bedrock-agentcore/latest/devguide/runtime-lifecycle-settings.html)의 **8시간**은 checkpoint **데이터 보관 기간이 아닙니다.** microVM **인스턴스 최대 수명**입니다.

| 설정 | 기본값 | 의미 |
|------|--------|------|
| `idleRuntimeSessionTimeout` | 900초 (**15분**) | idle 상태가 이 시간 지속되면 해당 session의 microVM 종료 |
| `maxLifetime` | 28,800초 (**8시간**) | microVM이 한 번 생성된 뒤 살아 있을 수 있는 **최대 시간** (리셋 불가) |

- idle timeout 또는 maxLifetime에 도달하면 microVM이 종료되어 `/tmp`의 working DB가 사라집니다. 같은 태스크로 다시 invoke하면 **S3의 checkpoint에서 복원**합니다.
- idle timer는 **같은 session에 invoke할 때마다 리셋**됩니다.

#### runtime_session_id (클라이언트)

[application/task_store.py](./application/task_store.py)가 태스크별 `runtime_session_id`를 발급합니다. 복원은 **같은 태스크에서 invoke마다 동일한 `runtime_session_id`**가 payload로 전달될 때만 동작합니다.

- 태스크마다 `runtime_session_id`가 UUID로 격리됨 (`task_store.py`)

#### 배포·운영 체크리스트

1. 태스크별 `runtime_session_id`가 payload 전 구간에서 동일한지 확인
2. Runtime 실행 역할에 `checkpoints/*`의 `s3:GetObject`/`s3:PutObject`가 있는지 확인
3. Runtime version을 업데이트해도 checkpoint는 S3에 남아 있으므로 복원됩니다.
4. CloudWatch(`/aws/bedrock-agentcore/runtimes/...`)에서 checkpointer 로그 확인
   - `Restored checkpoint for session ... from s3://...` — cold start 후 S3 → `/tmp` 복원
   - `No stored checkpoint for session ...` — S3에 사본이 없음 (첫 요청이거나 업로드 실패)
   - `SQLite checkpointer opened (existing)` / `initialized` — DB 존재 여부
   - `Checkpoint uploaded: s3://...` — 요청 종료 시 업로드 성공

#### 참고 문서

- [File system configurations for AgentCore Runtime](https://docs.aws.amazon.com/bedrock-agentcore/latest/devguide/runtime-filesystem-configurations.html)
- [Configure lifecycle settings](https://docs.aws.amazon.com/bedrock-agentcore/latest/devguide/runtime-lifecycle-settings.html)


### Context Window Management

긴 대화·거대 도구 결과(문서 fetch 등)를 처리하기 위하여 [runtime_agent/langgraph/langgraph_agent.py](./runtime_agent/langgraph/langgraph_agent.py)는 **두 계층**으로 컨텍스트를 관리합니다. 도구 출력 크기를 제한하고, 토큰이 임계치 이상이면 Codex처럼 compaction을 수행합니다. checkpointer·UI의 전체 대화는 유지하고, **모델에 넣는 입력만** 줄입니다.

```text
call_model 파이프라인
  sanitize (Bedrock용)
    → Tool Result Cap          # Codex: ~10k tok, head+tail
    → thinking sanitize
    → Codex Compaction         # 토큰 90% 임계치 + handoff 요약
    → system + messages → LLM
```

| 계층 | 역할 | 기준 |
|------|------|------|
| **Tool Result Cap** | 개별 도구 출력 크기 억제 | **~10k tokens**, head+tail middle truncate, **LLM 요약 없음** |
| **Conversation Compaction** | 대화가 길어질 때 오래된 구간을 handoff 요약으로 접기 | tokens (window의 90%), Codex local 스타일 |

#### Tool Result Cap (Codex local)

Compaction만으로는 **한 턴 안의 거대 `ToolMessage`**(예: `web_fetch`의 `get_raw_text`, MCP 조회 JSON)를 막지 못합니다. OpenAI Codex와 같이 **토큰 예산 + 가운데 truncate(head+tail)** 로 자릅니다. **LLM으로 도구 결과를 요약하지 않습니다.**

참고: [Codex truncate.rs](https://github.com/openai/codex/blob/main/codex-rs/utils/string/src/truncate.rs), 기본 `tool_output_token_limit` ≈ 10,000 tokens.

**기본값**

| 항목 | 상수 | 값 |
|------|------|-----|
| 도구 결과 1개 | `TOOL_RESULT_MAX_TOKENS` | **10,000** tokens |
| 토큰 추정 | `approx_tokens_from_text` | UTF-8 bytes / 4 |
| 자르기 | `truncate_middle_with_token_budget` | head 50% + tail 50%, 가운데 삭제 |
| 턴 합산 budget | (없음) | Codex와 같이 **결과마다 독립** cap |

**초과 시 형태**

```text
Warning: truncated tool output (original token count: N)
<head>…M tokens truncated…<tail>
```

마커/`Warning` 헤더는 retained text 예산 바깥에 붙습니다(Codex와 동일).

**삽입 위치**

1. **`_action_node`** — `ToolNode.ainvoke` 직후, state/checkpointer에 넣기 **전** (`_cap_tool_node_result`)
2. **`call_model`** — Bedrock용 메시지 정규화 후 `cap_tool_messages` 재적용 (옛 체크포인트 방어)

UI/SSE의 `truncate_for_stream`(약 8k)과 **별개**입니다. `tool_call_id`는 유지됩니다.

```python
# runtime_agent/langgraph/langgraph_agent.py
TOOL_RESULT_MAX_TOKENS = 10_000

def truncate_middle_with_token_budget(content, *, max_tokens=10_000) -> str: ...
def cap_tool_messages(messages, *, per_result_max_tokens=10_000) -> list: ...
def _cap_tool_node_result(result) -> dict: ...
```

단위 테스트: [runtime_agent/langgraph/test_tool_result_cap.py](./runtime_agent/langgraph/test_tool_result_cap.py)  
(head+tail 보존, 결과별 독립 cap, 요약 헬퍼 부재, 뒤 턴 본문 보존)

#### Conversation Compaction (Codex local)

OpenAI Codex **로컬** compaction을 LangGraph/`call_model`에 맞게 이식했습니다. 대화가 모델 context window의 **약 90%**에 이르면 오래된 구간을 handoff 요약으로 접고, 최근 사용자 발화와 **현재 턴**만 자세히 남깁니다.

참고 모델: [Codex Book — Compaction](https://xjli1972.github.io/the-codex-book-public/ch08-compaction.html), [codex compact.rs](https://github.com/openai/codex/blob/main/codex-rs/core/src/compact.rs)

**기본값**

| 항목 | 상수 | 값 |
|------|------|-----|
| 트리거 | `COMPACTION_TRIGGER_FRACTION` | context window의 **90%** |
| Hard cap | `COMPACTION_HARD_FRACTION` | **95%** (초과 시 retain user 예산 축소) |
| 최근 user 유지 | `COMPACTION_RETAIN_USER_TOKENS` | **20,000** tokens (newest-first) |
| 토큰 추정 | `approx_tokens_from_text` | UTF-8 bytes / 4 (Codex `APPROX_BYTES_PER_TOKEN`) |
| 요약 목표 | `COMPACTION_SUMMARY_TARGET_CHARS` | **8,000** chars |
| 기본 window | `COMPACTION_DEFAULT_CONTEXT_WINDOW` | **200,000** |

`get_model_context_window(model_id, model_type)`가 모델별로 window를 고릅니다. 예: Claude 1M급 ID → 1,000,000, OpenAI/GPT → 272,000, Nova/Ergo → 300,000, 그 외 → 200,000.

**State 필드** (모델 입력용 메타; UI 메시지 삭제 아님)

| 필드 | 의미 |
|------|------|
| `conversation_summary` | 지금까지 접힌 구간의 handoff 요약 텍스트 |
| `conversation_summary_through` | `messages`에서 이미 요약에 포함된 선두 인덱스 (증분 요약용) |

**모델 입력 레이아웃 (compaction 후)**

1. `[conversation summary]` — Codex식 checkpoint (Progress/Decisions, Constraints, Next steps, Critical data)
2. 최근 **HumanMessage**들 — ≤20k tokens, newest-first. 오래된 assistant/tool 본문은 verbatim으로 두지 않고 요약에 흡수
3. **마지막 HumanMessage → 끝까지** (`current_turn_tail`) — 해당 턴의 `AIMessage` / `ToolMessage` 쌍을 **그대로** 유지

3번은 Codex 원본(최근 user만 유지)과 다른 **필수 적응**입니다. Bedrock/LangGraph는 미해결 `tool_calls`↔`ToolMessage` 쌍이 필요하므로, 방금 받은 `aws-context` 등 현재 턴 도구 결과를 요약만으로 대체하면 API 오류나 “본문을 못 봤다” 응답이 납니다.

**동작 단계**

1. `estimate_model_input_tokens` — 가능하면 최근 `AIMessage.usage_metadata`를 앵커로 쓰고, 그 이후 메시지만 bytes/4로 가산. 없으면 summary + uncovered tail을 bytes/4로 추정.
2. `tokens <= 90% * window` — 추가 compact 없이, 이미 요약이 있으면 `summary + retained users + tail` 뷰 유지.
3. 초과 시 — `conversation_summary_through`부터 **마지막 Human 직전**까지를 `summarize_conversation_segment`로 증분 요약.
4. `_retain_recent_user_messages` — 마지막 Human 이전의 실제 사용자 발화를 newest-first로 최대 20k tokens 복원.
5. `through`를 마지막 Human 인덱스로 갱신해 다음 호출에서 같은 구간을 재요약하지 않음.
6. 요약 실패 시 — 새 summary 없이 retained users + current-turn tail만 유지 (fallback).
7. 뷰가 95% hard cap을 넘으면 retain user 예산을 줄여 재구성.

```python
# runtime_agent/langgraph/langgraph_agent.py
COMPACTION_TRIGGER_FRACTION = 0.90
COMPACTION_HARD_FRACTION = 0.95
COMPACTION_RETAIN_USER_TOKENS = 20_000

def approx_tokens_from_text(text) -> int: ...
def get_model_context_window(model_id=None, model_type=None) -> int: ...
def estimate_model_input_tokens(messages, *, prior_summary="", prior_through=0) -> int: ...
def compact_messages_for_model(messages, *, prior_summary="", prior_through=0, context_window=...) -> tuple[list, str, int]: ...
def summarize_conversation_segment(messages, *, prior_summary="", target_chars=...) -> str | None: ...
```

단위 테스트: [runtime_agent/langgraph/test_conversation_compaction.py](./runtime_agent/langgraph/test_conversation_compaction.py)  
(트리거 미달 no-op, current-turn tool pair 보존, 증분 요약, fallback, retain user 예산, window 분기)

**Session Storage와의 관계**

- checkpointer(SQLite)에는 **전체 대화 이력**이 남습니다. Codex처럼 `replace_compacted_history`로 UI/롤아웃을 물리 교체하지 않습니다.
- compaction·cap은 LLM 컨텍스트 관리용이며, 화면 타임라인의 tool 결과 표시와는 별개입니다(SSE는 별도 truncate).

**CloudWatch 로그 키워드**

| 로그 | 의미 |
|------|------|
| `tool result truncated (codex middle):` | Tool Result Cap (head+tail) 적용 |
| `compacted conversation (codex-local):` | 대화 요약 성공 후 모델 뷰 재구성 |
| `compaction fallback without new summary (codex-local):` | 대화 요약 실패, users+tail만 유지 |

#### 두 계층의 관계 / 업계 대비

| 보호 | 무엇을 줄이는가 | 무엇을 못 막는가 |
|------|-----------------|------------------|
| Tool Result Cap (Codex middle) | **개별** tool 결과 크기 (~10k tok) | 오래된 대화 턴 자체 |
| Conversation Compaction | 오래된 **대화** (요약 + 최근 user) | 한 턴 안의 거대 tool 결과 |

**정상 구성 = Tool Result Cap + Codex Compaction.** 둘 다 `call_model` 경로에서 순서대로 동작합니다. 도구 결과에는 LLM 요약을 쓰지 않고, 대화가 길어질 때만 compaction 요약을 씁니다.

| | Codex (참고) | agentic-work (현재) |
|--|--------------|---------------------|
| 대화 압축 트리거 | window **90%** tokens | 동일 |
| 대화 압축 후 유지 | 최근 user ≤20k tok + summary | 동일 + **current-turn tail** (Bedrock용) |
| Tool 출력 | ~10k tok, **head+tail**, 요약 없음 | **동일** |
| History | compaction 시 세션 history 교체 가능 | checkpointer/UI **유지**, 모델 뷰만 압축 |

### Prompt Caching

LangGraph tool loop마다 반복되는 **system prompt + tool schema**에 [Amazon Bedrock prompt caching](https://docs.aws.amazon.com/bedrock/latest/userguide/prompt-caching.html)을 적용합니다.

- **Claude / Nova**: `cache_control` (1h TTL; Anthropic/Bedrock은 `5m` 또는 `1h`만 지원)
- **GPT 5.6+ (Mantle)**: `prompt_cache_breakpoint` explicit mode (30m TTL)
- **GPT 5.5 이하**: AWS implicit caching (자동, 코드 미적용)

상세 구현·측정·확인 방법은 **[prompt-caching.md](./prompt-caching.md)** 를 참고하세요.

```bash
cd runtime_agent/langgraph
python test_prompt_caching.py                                          # Claude
python test_prompt_caching.py --model-id openai.gpt-5.6-sol --region us-east-2  # GPT
```

### Tool Search

#### 왜 필요한가

선택한 MCP 서버의 tool 스키마(이름, description, 인자 JSON Schema)는 tool loop의 **모든 모델 호출**에 그대로 실립니다. 서버를 많이 선택할수록 호출 하나가 커지고, tool이 30~50개를 넘으면 모델이 올바른 tool을 고르는 정확도도 떨어집니다. Prompt Caching은 이 입력의 **비용**을 낮추지만(cache read 0.1배), context window 점유와 tool 선택 정확도는 개선하지 못합니다.

Tool Search는 자주 쓰는 tool(core)만 모델에 보이고 나머지는 필요할 때 `search_tools`로 불러오게 해서 이를 줄입니다. 규모는 코드에서 추정한 값이며, 내장 tool 약 2.5~3천 토큰에 서버를 많이 켜면 1.5만~2만 토큰 이상입니다. 서버를 적게 켠 요청에서는 이득이 작습니다. 추정 근거와 설계 검토는 **[tool-search.md](./tool-search.md)** 를 참고하세요.

Anthropic의 서버 측 Tool Search(`defer_loading`)는 Bedrock에서 InvokeModel API만 지원하고 GPT 계열에는 쓸 수 없어서, Converse 경로(Guardrail 사용 시)와 GPT를 함께 쓰는 이 프로젝트에는 모델과 무관한 **클라이언트 측**으로 구현했습니다.

#### 어떻게 동작하는가

실행과 노출을 분리합니다. `ToolNode`는 **전체 tool**을 그대로 갖고 있고, 모델에 `bind_tools`로 보여주는 목록만 줄입니다. 모델이 로드하지 않은 tool을 호출해도 실행은 되므로 안전합니다.

```mermaid
flowchart LR
    A[create_agent<br/>tool_search.apply] -->|core / 지연 분리<br/>카탈로그를 system prompt에 추가| B[call_model]
    B -->|core + 로드된 tool만 bind| C[LLM]
    C -->|search_tools 호출| D[ToolNode<br/>전체 tool 보유]
    D -->|LOADED_TOOLS: a, b| B
```

1. **분리**: `create_agent`가 tool을 모은 뒤 `tool_search.apply`로 core와 지연 tool을 나눕니다. 지연 tool은 `bind_tools`에서 빠지고, system prompt에 서버별 카탈로그(`## Tool Search`)가 들어갑니다.
2. **검색**: 모델이 `search_tools(server="use-vault")`로 서버 전체를 로드하거나 `search_tools(query="note append")`로 키워드 검색(tool 이름, 서버명, description, 인자명 기준 점수)을 합니다. 결과 첫 줄에 `LOADED_TOOLS: vault_read, vault_write`가 찍힙니다.
3. **로드**: 다음 `call_model`이 대화 이력의 이 줄을 읽어 해당 tool을 bind 목록에 더합니다. 별도 State가 없어 checkpointer와 그대로 호환되고, 모델 입력용 compaction이 일어나도 원본 이력에서 복원하므로 로드된 tool을 잊지 않습니다.
4. **캐시 안정성**: 한 번 로드한 tool은 목록 **뒤에 순서대로 누적**만 하고 빠지지 않습니다. 로드가 일어난 턴에만 prompt cache prefix가 바뀌고 이후 턴은 다시 캐시됩니다.

#### core 분류

| 구분 | tool |
|---|---|
| 항상 core | `execute_code`, `bash`, `write_file`, `read_file`, `grep`, `get_skill_instructions`, `get_current_time`, `recall_memory`, `tavily_web_search`, `search_documentation` |
| 항상 지연 | `recall_wiki`, `wiki_search`, `websearch`, `upload_file_to_s3`, `view_image`, web_fetch 4개 (`get_raw_text`, `get_rendered_html`, `get_markdown`, `get_markdown_summary`) |
| 서버 단위 | tool이 4개 이하인 서버는 전부 core, 5개 이상이면 위 표 외 tool은 지연. system prompt가 tool 이름을 나열하는 `gdrive`, `notion-remote`는 전부 core |
| 매핑 없는 tool | skill 등 서버 매핑이 없으면 안전하게 core |

`upload_file_to_s3`가 지연되면 카탈로그 힌트가 "결과 파일을 만들었다면 먼저 로드한 뒤 업로드해 Download URL(파일에 대한 presigned URL)을 제공하라"고 안내합니다.

#### 개선 효과

Bedrock 실호출로 측정한 값입니다(tool 58개 합성 구성, core 12 + 지연 46, `us.anthropic.claude-sonnet-5`). 실제 서버의 tool 설명은 더 길 수 있어 절대값은 달라질 수 있습니다.

| 항목 | 끔 | 켬 | 비고 |
|---|---|---|---|
| tool 정의 크기 | 38,496자 | 10,015자 | 약 74% 감소 |
| 호출당 입력 prefix | 약 17,000토큰 | 약 8,000토큰 | 약 9,000토큰(53%) 감소 |
| 입력 비용: 로드 없이 끝나는 대화 | 37,717 | 17,934 | 약 52% 절감 |
| 입력 비용: 두 번째 호출 전 3개 로드 | 37,717 | 34,581 | 약 8% 절감 |

상대 비용은 uncached 1.0배, 1h write 2.0배, read 0.1배 환산입니다. 이득은 서버를 많이 켠 요청에서 크고, 내장 tool만 있는 요청에서는 약 1천 토큰 안팎입니다. 긴 대화 후반에 처음 로드하면 이력 전체를 다시 write해서 비용이 더 들 수 있습니다(추정, 미측정). 정확도와 지연 시간은 측정하지 않았습니다. 자세한 내용은 [tool-search.md](./tool-search.md#7-개선-효과-켰을-때-vs-껐을-때)를 참고하세요.

#### 켜는 방법

**기본값은 켜짐**이지만, 지연 대상 tool이 임계치 미만이면 적용되지 않아 기존 동작과 완전히 같습니다. 서버를 적게 켠 요청은 영향을 받지 않고, 서버를 많이 켠 요청에서만 동작합니다. `TOOL_SEARCH_ENABLED=0`으로 끌 수 있습니다.

| 환경 변수 | 기본값 | 의미 |
|---|---|---|
| `TOOL_SEARCH_ENABLED` | `1` | `0`이면 끔 |
| `TOOL_SEARCH_MIN_DEFERRED` | `15` | 지연 tool이 이 값 이상일 때만 적용 |

켜기 전에도 `create_agent`가 `tool_search: total=… core=… deferred=… (core≈… chars, deferred≈… chars)` 로그로 tool 개수와 직렬화 크기를 남기므로, 이 값을 보고 임계치를 정할 수 있습니다.

```bash
cd runtime_agent/langgraph
python -m pytest test_tool_search.py -q
```

#### 알려진 한계

- `append_tool_guidance_to_prompt`의 위키/websearch 병렬 조회 지시는 아직 수정하지 않았습니다. 지연된 tool을 가리키는 문장이 남아 있어 카탈로그 힌트의 "먼저 로드하라"는 안내에 의존합니다.
- 서버 매핑은 `chat.py`의 `mcp_tool_servers`에 의존합니다.
- 캐시 영향은 Bedrock 실호출로 측정했습니다(`test_tool_search_caching.py`, tool 58개 합성 구성). tool 정의가 약 17,000에서 약 8,000 토큰으로 줄었고, **로드로 tool 목록이 바뀐 직후 한 번의 호출은 cache_read가 0**(전체 재write)이었으며 다음 호출부터 정상으로 돌아왔습니다. 초반에 로드하는 짧은 대화에서는 전체 bind보다 약 8% 쌌습니다. 긴 대화 후반에 처음 로드하는 경우는 측정하지 않았고 더 비쌀 수 있습니다. 자세한 표는 [tool-search.md](./tool-search.md)를 참고하세요.
- 실제 모델로 한 end-to-end 검증(실제 tool 설명, 실제 `search_tools` 호출 흐름)은 아직 하지 않았습니다. 단위 테스트(분류, 검색, 이력 복원, 순서 안정성)만 통과했습니다.

### Cold start

새 세션의 첫 요청은 AgentCore Runtime이 agent와 MCP 서버를 처음부터 구성하기 때문에 이후 요청보다 느립니다. 로컬 웹 서버에서 첫 요청을 보내고 Runtime의 CloudWatch 로그 타임스탬프로 구간을 나눠 병목을 찾았습니다. 전체 분석은 [coldstart_analysis.md](./coldstart_analysis.md)를 참고하세요.

**측정 (UTC 2026-12-23)**: 같은 task에서 첫 요청 21.0초, 두 번째 요청 3.5초. LLM 호출은 약 2.7초이고 나머지가 microVM 기동과 agent/MCP 구성이었습니다. 브라우저에서 보낸 실제 요청(MCP 4개 선택)은 런타임 수신부터 최종 응답까지 약 59초였고, 첫 LLM 호출 전까지(cold start)가 약 43초였습니다. 그중 `memory` stdio 서버 하나가 약 31초였습니다.

**배포 후 재측정 (UTC 2026-12-24, 런타임 v127)**: 새 사용자로 MCP 4개(`agent-gateway`, `use-vault`, `agentic-work-context`, `conversation-map`)를 선택해 보낸 첫 요청이 44초, 같은 task의 두 번째 요청이 12초였습니다. `memory` stdio 서버는 사라졌고 `recall_memory`가 내장 도구로 호출됐으며, gateway UI 읽기는 1번, 디렉터리 확인과 skill 탐색 로그는 각각 1번이었습니다. 이번 구성에서 MCP 초기화(약 18초)를 결정한 것은 선택한 `conversation-map` stdio 서버입니다. 로컬 인증 우회 세션이라 `use-vault`와 `agentic-work-context`는 `401`로 로드되지 않았고, 실제 브라우저 요청과 같은 조건이 아닙니다. 자세한 내용은 [개선2](./coldstart_analysis.md#개선2)를 참고하세요.

| 병목 | 원인 | 조치 |
|------|------|------|
| `memory` stdio MCP 서버 (약 31초) | 별도 파이썬 프로세스를 띄우고 `boto3`·`bedrock_agentcore`를 다시 import | 에이전트 프로세스 안의 `@tool`로 변경. Memory 토글이 켜져 있을 때만 등록 ([Memory](#memory)) |
| gateway의 MCP App UI 읽기 (약 5.6초) | 같은 `ui://…` 리소스를 도구마다 순차적으로 3번 읽음 | URI별로 한 번만 읽고, 서로 다른 URI는 `asyncio.gather`로 동시에 읽음 ([mcp_apps_host.py](./runtime_agent/langgraph/mcp_apps_host.py)) |
| 사용자 workspace 디렉터리 확인 (약 1.1초) | `/mnt/workspace`(S3 Files)에서 같은 디렉터리를 `langgraph_agent`와 `skill`이 각각 `makedirs` | 한 번 만든 경로는 프로세스 안에서 기억 ([utils.py](./runtime_agent/langgraph/utils.py) `_ensure_dir_once`) |
| skill 탐색 | `SkillManager` 생성자가 `SKILLS_DIR`를 스캔한 직후 같은 디렉터리를 한 번 더 스캔 | 중복 호출 제거 ([skill.py](./runtime_agent/langgraph/skill.py)) |

**구간별 시간 (첫 요청, MCP 4개)**

| 구간 | 소요 |
|------|------|
| 요청 수신 → agent 구성 시작 | 약 4초 (workspace 확인 포함) |
| 자격 증명·체크포인트 조회(S3, 새 세션은 404)·SQLite·내장 도구 | 약 6초 |
| MCP 서버 기동 | 원격 MCP는 4~6초, **stdio 서버는 31초**였음 |
| LLM 호출 | 도구 선택 약 3초, 최종 답변 약 8초 |

**알아둘 점**

- 체크포인트는 로컬 `/tmp`에 있으면 그것을 쓰고, 없을 때만 S3에서 받습니다. 새 microVM의 새 세션은 S3에도 없어 404가 나지만 오류가 아니며 약 0.2초입니다.
- 개선 효과는 v127 배포 후 1회씩만 재측정했습니다. 새 이미지로 처음 띄운 요청은 디스크·CPU 구간이 평소보다 느릴 수 있어(이전 배포에서 50.7초, 원인 미확인), 같은 이미지로 새 세션을 여러 번 재서 확인해야 합니다.
- `HOST_FETCHED_SERVERS`에 `agent-gateway`를 추가하면 gateway 경유 UI 읽기를 아예 건너뛸 수 있지만, 웹 호스트가 gateway 리소스를 읽는 경로가 없어서 현재는 적용하지 않았습니다.
- 남은 stdio MCP(`conversation-map`, `aws-document` 등)도 같은 기동 비용이 있습니다. `conversation-map`은 기본 선택이 아니고 자주 쓰지 않아 stdio를 유지합니다. 선택한 경우에만 비용이 들고, 이번 재측정에서는 약 18초였습니다(로컬 단독 기동은 0.38초라 microVM의 서브프로세스 기동 비용으로 보입니다).
- 새 세션의 S3 체크포인트 404 확인은 건너뛰지 않습니다. 런타임이 새 세션인지 알 수 없고, 잘못 건너뛰면 이전 대화를 덮어쓸 수 있는데 절약량은 약 1초 이하입니다.
- AgentCore Runtime ARN 조회(`list_agent_runtimes`)는 프로세스 안에서 캐시합니다([mcp_config.py](./runtime_agent/langgraph/mcp_config.py) `_RUNTIME_ARN_CACHE`). 배포된 런타임은 `config.json`에 URL이 있어 원래 조회하지 않으므로 효과는 설정에 URL이 없는 경우에 한정됩니다.

### Memory

[AgentCore Memory](https://docs.aws.amazon.com/bedrock-agentcore/latest/devguide/memory-getting-started.html)로 **단기(event) / 장기(strategy 추출 레코드)** 를 관리합니다. LangGraph **Session Storage(checkpointer)** 가 태스크별 대화 이력을 SQLite에 유지하는 것과 역할이 다릅니다. Memory는 슬라이딩 윈도우처럼 context에 항상 넣지 않고, Agent가 필요할 때 MCP로 조회해 씁니다.

| 구분 | Session Storage (checkpointer) | AgentCore Memory |
|------|-------------------------------|------------------|
| 목적 | 같은 `runtimeSessionId`의 대화 turn 유지 | 사용자 선호·장기 선호 저장/검색 |
| 저장소 | SQLite (`/mnt/workspace` 또는 `/tmp`) | Bedrock AgentCore Memory API |
| UI | 태스크(세션) 단위 | 사이드바 **Memory** 토글 (`memory_enabled`) |
| 조회 | checkpointer가 자동 복원 | 내장 도구 `recall_memory` (retrieve / list / get) |

#### 동작 흐름

1. 루트 [installer.py](./installer.py)가 Memory 실행 역할·Memory 리소스를 만들고 `memory_id` / `agentcore_memory_role`을 `application/config.json`·Runtime `config.json`에 기록합니다.
2. Web UI에서 태스크의 Memory를 켜면 `memory_enabled=true`가 AgentCore Runtime payload로 전달됩니다 ([application/agentcore_client.py](./application/agentcore_client.py)).
3. [runtime_agent/langgraph/chat.py](./runtime_agent/langgraph/chat.py)의 `create_agent()`는 Memory가 켜져 있을 때만 내장 도구 `recall_memory`를 등록하고, [agent.py](./runtime_agent/langgraph/agent.py)는 응답 후 `chat.save_to_memory(query, result)`로 event를 저장합니다.
4. Agent는 대화 중 `recall_memory` 도구로 namespace `/users/{actorId}/preferences` 등에서 의미 검색·목록·단건 조회를 합니다.

```mermaid
flowchart LR
  UI["Sidebar memory_enabled"] --> Client["agentcore_client.run_agent"]
  Client --> Runtime["agent.py"]
  Runtime -->|"memory_enabled일 때 내장 도구"| Recall["memory_tool.recall_memory"]
  Runtime -->|"응답 후"| Save["chat.save_to_memory"]
  Save --> STM["create_event USER/ASSISTANT"]
  STM --> LTM["customMemoryStrategy 추출"]
  Recall --> API["retrieve / list / get memory records"]
  LTM --> API
```

#### 배포 (installer)

[installer.py](./installer.py)의 `create_agentcore_memory_role()` / `create_agentcore_memory()`가 다음을 수행합니다.

- **IAM 역할** `role-agentcore-memory-for-{project}-{region}`  
  - Trust: `bedrock-agentcore.amazonaws.com` + `aws:SourceAccount` / `aws:SourceArn`  
    (`CreateMemory`는 이 Condition이 없으면 `valid trust policy` ValidationException)
  - Permission: `bedrock:InvokeModel` / `InvokeModelWithResponseStream` (strategy 추출용 모델 호출)
- **Memory** 이름: `projectName`의 `-` → `_` (예: `agentic_work`)  
  - 공용 strategy 3개: **UserPreference** / **Summary** / **Semantic** (`customMemoryStrategy` + 한국어 override 프롬프트)  
  - namespace 템플릿:  
    - Preference: `/users/{actorId}/preferences` (leaf path — `/facts`·`/sessions`와 prefix 충돌 방지)  
    - Summary: `/users/{actorId}/sessions/{sessionId}` (Summary는 `{sessionId}` 필수)  
    - Semantic: `/users/{actorId}/facts`  
  - `event_expiry_days=365`, `memory_execution_role_arn` = 위 역할
- 결과 키: `agentcore_memory_role`, `memory_id` → ECS Web UI와 Runtime 이미지 `config.json`에 복사

#### Short-term (대화 event)

응답이 끝나면 [chat.py](./runtime_agent/langgraph/chat.py) `save_to_memory()` → [agentcore_memory.py](./runtime_agent/langgraph/agentcore_memory.py) `save_conversation_to_memory()`가 USER/ASSISTANT 메시지를 `create_event`로 저장합니다. (내용 9,000자 초과 시 truncate)

```python
# runtime_agent/langgraph/agentcore_memory.py
memory_client.create_event(
    memory_id=memory_id,
    actor_id=actor_id,
    session_id=session_id,
    event_timestamp=event_timestamp,
    messages=[(query, "USER"), (result, "ASSISTANT")],
)
```

사용자별 `memory_id` / `actor_id` / `session_id` / `namespace`는 `load_memory_variables(user_id)`가 `user_{user_id}.json`·`config.json`에서 읽고, 없으면 기존 Memory 조회 또는 생성합니다. `actor_id`는 항상 애플리케이션 `user_id`입니다.

Short-term의 raw event는 `ListEvents` / `GetEvent`로 조회할 수 있습니다. 이 프로젝트의 Memory 도구(`recall_memory`)는 long-term **memory record** 조회에 초점을 둡니다.

#### Short-term → Long-term 변환

Short-term에 넣은 대화가 Long-term에서 **같은 원문으로 다시 읽히는 구조가 아닙니다.** Memory에 연결된 **strategy**가 event를 비동기로 가공해 **Memory Record**를 만들고, Agent는 그 레코드를 semantic search로 가져옵니다.

참고: [Memory types](https://docs.aws.amazon.com/bedrock-agentcore/latest/devguide/memory-types.html), [Memory strategies](https://docs.aws.amazon.com/bedrock-agentcore/latest/devguide/memory-strategies.html)

| | Short-term | Long-term |
|---|---|---|
| 무엇 | 원시 대화 **event** | 추출·통합된 **memory record** |
| 저장 | 앱이 `CreateEvent` 호출 | strategy가 백그라운드에서 생성 (앱이 직접 write하지 않음) |
| 조회 API | `ListEvents` / `GetEvent` | `RetrieveMemoryRecords` / `ListMemoryRecords` / `GetMemoryRecord` |
| 범위 | 주로 같은 `sessionId` | 세션을 넘어 `actorId`·namespace 단위로 유지 |
| 내용 | USER/ASSISTANT 원문 | 선호·사실·요약 등 **insight** |

```text
[대화 응답 후]
save_conversation_to_memory()
        │
        ▼
 CreateEvent  ──► Short-term (raw events)
        │
        │  (비동기, 백그라운드)
        ▼
 Memory Strategy (예: userPreferenceOverride)
   1) Extraction  — 프롬프트+모델로 선호/사실 추출
   2) Consolidation — 기존 long-term과 합치기(추가/갱신/스킵)
        │
        ▼
 Memory Record  ──► namespace (예: /users/{actorId}/preferences)
        │
        ▼
 recall_memory(retrieve) → RetrieveMemoryRecords (semantic search)
```

핵심:

1. **Short-term 저장이 트리거**입니다. `CreateEvent`로 event가 들어와야 strategy가 실행됩니다. strategy가 없으면 long-term record는 생기지 않습니다.
2. **Extraction / Consolidation은 라이브 응답과 분리된 비동기**입니다. event 직후 long-term에 바로 안 보일 수 있습니다.
3. Long-term에 남는 것은 전체 대화 스크립트 복사가 아니라, “선호 브랜드”, “커뮤니케이션 스타일” 같은 **구조화된 insight**입니다.
4. 조회는 short-term event ID로 직접 연결하는 것이 아니라, namespace에 대한 **의미 검색**(query와 가까운 record)입니다.

#### Long-term (strategy + namespace)

Memory 생성·초기화 시 **memory_id당 공용 strategy 3개**를 둡니다. 사용자마다 strategy를 복제하지 않고, `{actorId}` / `{sessionId}` 템플릿으로 격리합니다. 변수는 `CreateEvent`의 `actor_id`·`session_id`(sanitize된 user id)로 치환됩니다.

| Strategy | Override | Namespace 템플릿 | 용도 |
|----------|----------|------------------|------|
| **UserPreference** | `userPreferenceOverride` (extraction) | `/users/{actorId}/preferences` | 선호·프로필 |
| **Summary** | `summaryOverride` (consolidation만) | `/users/{actorId}/sessions/{sessionId}` | 세션 대화 요약 (`{sessionId}` API 필수) |
| **Semantic** | `semanticOverride` (extraction+consolidation) | `/users/{actorId}/facts` | 사실·지식 추출 |

```text
memory_id (예: agentic_work-…)
  ├── UserPreference  → /users/{actorId}/preferences
  ├── Summary         → /users/{actorId}/sessions/{sessionId}
  └── Semantic        → /users/{actorId}/facts
```

`memory_execution_role`이 strategy용 Bedrock 모델(`InvokeModel`)을 호출합니다. `initiate_memory()`는 빠진 strategy가 있으면 `create_strategy_if_not_exists(memory_id)`로 추가합니다. 추출 결과는 위 namespace에 쌓이고, 내장 도구 `recall_memory`의 `retrieve` / `list`가 strategy namespace를 포맷해 검색합니다.

Long-term 조회가 잘 되려면:

- Memory에 **공용 strategy 3종**이 있어야 함 (installer / `initiate_memory`)
- `memory_execution_role` trust·권한이 올바르고 추출 모델 호출이 가능해야 함
- Preference/Semantic은 추출할 만한 발화가 있어야 하고, Summary는 세션 대화가 쌓여야 함
- 추출은 **비동기**이므로 event 직후가 아니라 잠시 뒤 `retrieve` / `list`로 확인
- 검색 시 해석된 namespace가 strategy 템플릿과 일치해야 함

#### Limitation

- **Memory당 strategy 최대 6개**: AgentCore Memory는 하나의 `memory_id`에 붙일 수 있는 strategy 수가 **최대 6개**입니다. 한도를 넘기면 `UpdateMemory`가 `ServiceQuotaExceededException` (`Resource limit exceeded for memory strategies … Max allowed: 6`)으로 실패합니다.
- 이 한도는 **사용자 수**가 아니라 **strategy 종류**(UserPreference / Summary / Semantic / Episodic 등)에 대한 제한입니다. 사용자 격리는 strategy를 늘리는 게 아니라 namespace의 `{actorId}`로 합니다. 현재 기본 구성은 3개라 여유(최대 6)가 있습니다.
- 과거 구현처럼 actor마다 strategy를 만들면 6명에서 막히고, 신규 사용자는 short-term(`CreateEvent`)만 되고 long-term 추출·`recall_memory`가 비게 됩니다.
- **기존 Memory 마이그레이션**: actor 이름 strategy가 6개까지 채워진 경우, 미사용 strategy를 삭제한 뒤 Runtime을 재기동하면 `create_strategy_if_not_exists`가 `UserPreference` / `Summary` / `Semantic`을 추가합니다. 리터럴 `/users/<old_actor>`에 있던 과거 record는 그대로이며, 신규 추출부터 템플릿 경로로 쌓입니다.

#### 내장 도구 `recall_memory`

`recall_memory`는 MCP 서버가 아니라 에이전트 프로세스 안에서 실행되는 LangChain `@tool`입니다. 예전 stdio MCP 서버는 별도 파이썬 프로세스를 띄우고 `boto3`/`bedrock_agentcore`를 다시 import해서 cold start에 약 30초를 더했습니다.

| 파일 | 역할 |
|------|------|
| [memory_tool.py](./runtime_agent/langgraph/memory_tool.py) | `@tool recall_memory`. 사용자는 인자가 아니라 요청 컨텍스트에서 읽음 |
| [mcp_memory.py](./runtime_agent/langgraph/mcp_memory.py) | `retrieve` / `list` / `get` → Bedrock AgentCore Data Plane, namespace 소유 검사 |
| [chat.py](./runtime_agent/langgraph/chat.py) | `memory_enabled`일 때만 도구와 `MEMORY_RECALL_GUIDANCE` 등록, 에이전트 캐시 키에 포함 |

- **등록 조건**: Settings의 Memory 체크박스(`memory_enabled`)가 켜져 있을 때만 도구가 등록됩니다. 꺼져 있으면 조회도 저장도 하지 않습니다. 더 이상 MCP 목록에서 선택하는 항목이 아닙니다(`mcp.list`에서 제거, 이전에 저장된 `memory` 선택은 무시됨).
- **사용자 격리**: 도구 인자에 사용자 ID가 없고, 웹 계층이 인증해 서명 토큰으로 전달한 값(`identity_tool_interceptor.get_current_user_id()`)만 사용합니다. 값이 없거나 `default`이면 거절합니다(fail closed). 모델이 `user_id` 같은 인자를 넘겨도 스키마에 없어 무시됩니다.
- **memory_id**: 에이전트의 `config.json`(`memory_id`) 값을 그대로 씁니다. 프로젝트별 store 분리가 유지됩니다.
- 블로킹 boto3 호출은 `asyncio.to_thread`로 실행해 이벤트 루프를 막지 않습니다.

```python
# runtime_agent/langgraph/chat.py — create_agent()
tools = langgraph_agent.get_builtin_tools()
if memory_enabled:
    tools = tools + [memory_tool.recall_memory]

# runtime_agent/langgraph/agent.py — 응답 후
if chat.memory_enabled:
    chat.save_to_memory(query, result_text)
```

도구 action:

- **retrieve** — namespace들(기본 `/users/{actorId}/preferences` + strategy namespace)에 대한 semantic search (`RetrieveMemoryRecords`)
- **list** — 저장된 memory record 목록 (`ListMemoryRecords`)
- **get** — `memory_record_id`로 단건 조회 (`GetMemoryRecord`)

#### UI / API

- 사이드바 체크박스 → [Sidebar.tsx](./application/web/src/components/Sidebar.tsx) `memory_enabled`
- 태스크 DB 컬럼 → [task_store.py](./application/task_store.py)
- 채팅 SSE → [routes_chat.py](./application/api/routes_chat.py) → `run_agent(..., memory_enabled=...)`

로컬 테스트 시 Web UI를 8501로 띄운 뒤 Memory 토글을 켜고, 선호를 말한 다음(추출이 끝난 뒤) 이후 턴에서 Agent가 `recall_memory`로 불러오는지 확인하면 됩니다.

## RAG

예전 Web UI **Upload to RAG**와 Runtime MCP **kb-retriever**(`knowledge base`)는 제거했습니다. 문서 검색은 Documents 동기화와 AWS Context MCP를 사용합니다.

## Conversation Map

대화·코퍼스에서 엔티티·관계를 추출해 사용자별 지식 그래프를 만들고, Web UI의 Conversation Map 모달에서 탐색합니다. 파이프라인·용어 상세는 [graph/README.md](./graph/README.md)를 참고하세요.

### Graph Extraction

추출 결과(`graph.json`)는 HTML로 렌더되며, 그래프 화면 컨트롤에서 **시각화 패턴**을 고를 수 있습니다. 선택값은 사용자 `settings.json`의 `graph_pattern`에 저장되고, 재추출 없이 HTML만 다시 생성합니다.

**하이브리드 문서검색:** `application/config.json`의 `hybrid_graph_search`가 `"enable"`이면 Titan 임베딩 vector search로 시작 노드를 보강합니다(`graph/lib/embeddings.py`, `out/node_embeddings.json`). 그 외 값이면 lexical(label/본문)만 사용합니다.


| 패턴 | 메뉴 이름 | 파일 | 특징 |
|------|-----------|------|------|
| **pattern1** | Force Atlas | [pattern1_html.py](./graph/lib/pattern1_html.py) | `forceAtlas2Based` 레이아웃. 커뮤니티 색의 큰 노드·그림자, **컬러 곡선 엣지·화살표·관계 라벨**. 허브 중심 탐색에 적합. |
| **pattern2** | Neo4j Explore | [pattern2_html.py](./graph/lib/pattern2_html.py) | 어두운 캔버스, **작은 점 노드**, 얇은 회색 **곡선 엣지**, 허브만 라벨. Neo4j Explore/Bloom에 가까운 overview. |
| **pattern3** | Holistic View | [pattern3_html.py](./graph/lib/pattern3_html.py) | **어두운 배경**의 전체-fit overview. ellipse 노드에 라벨을 많이 표시하고, 회색 방향 엣지에 **관계명**을 항상 표시. |

공통 UI: 좌상단 **문서검색**(Enter로 쿼리, 검색창·결과가 하나의 카드), 좌하단 그룹 범례·`Browse all`(빈 캔버스 클릭으로 범례 토글), 우하단 패턴 전환·전체 보기·레이아웃 재정렬.

구현 디스패치: [patterns.py](./graph/lib/patterns.py) (`pattern1` \| `pattern2` \| `pattern3`).

## Wiki (LLM Wiki)

**Documents의 OCR markdown**을 Sync해 만드는 그래프입니다. 채팅 Conversation Map(`.session_storage/{user}/graph/`)과 완전히 분리됩니다. 오케스트레이터는 [sync_wiki.py](./llm-wiki/sync_wiki.py), 트리거는 Settings → Wiki → LLM Wiki → **Sync** ([`llm-wiki/wiki_jobs.py`](./llm-wiki/wiki_jobs.py))입니다. 자세한 설명은 [llm-wiki.md](./llm-wiki.md)를 보세요.

### Conversation Map과의 차이

| | **Conversation Map** | **LLM Wiki** |
|--|---------------------|----------|
| 원본 | Agent 대화 (`tasks.db`) | Documents OCR markdown (`documents/markdown/*.md`) |
| 루트 | `.session_storage/{user}/graph/` | `.session_storage/{user}/documents/llm-wiki/` |
| 산출 | `out/graph.html` · `graph.json` | `llm-wiki/graphify-out/app-graph.html` · `graph.json` |
| API | `GET /api/graph`, `POST /api/graph/query` | `GET /api/wiki/graph`, `POST /api/wiki/query` |
| 갱신 | Settings → **Conversation Map** → Sync | Settings → Wiki → LLM Wiki → **Sync** |
| 보기 | Settings → Conversation Map → **Graph** / 브랜드 클릭 | Settings → Wiki → LLM Wiki → **Graph** |
| Agent MCP | **`conversation-map`** → `recall_conversation_map` | **`wiki`** → `recall_wiki` |

시각화 패턴(Force Atlas / Neo4j Explore / Holistic View)과 문서검색 UI는 Conversation Map과 공통입니다. LLM Wiki 패턴은 `graphify-out/.wiki_graph_pattern`에 저장되며, 패턴 전환 시 **재추출 없이 HTML만** 다시 생성합니다.

### 폴더 위치

| 역할 | 경로 |
|------|------|
| 입력 (Documents) | `.session_storage/{user}/documents/markdown/*.md` — Settings → Documents에서 올리고 Sync(OCR)한 결과 |
| LLM Wiki 루트 | `.session_storage/{user}/documents/llm-wiki/` — LLM Wiki가 만드는 파일만 둡니다 |
| 산출물 | `{llm-wiki}/graphify-out/` |
| 앱용 HTML | `graphify-out/app-graph.html` → `GET /api/wiki/graph` |
| JSON | `graphify-out/graph.json` |

```text
application/.session_storage/{user}/documents/
├── docs/  markdown/  json/   # Documents (LLM Wiki는 markdown/만 읽음)
└── llm-wiki/
    └── graphify-out/
        ├── converted/        # 청크 staging markdown
        ├── graph.json
        ├── GRAPH_REPORT.md
        ├── app-graph.html    # 앱 Wiki Graph UI
        └── cache/            # SHA256 캐시 (변경된 파일만 재처리)
```

### 생성 과정

```text
documents/markdown/*.md  (없으면 "문서 없음"으로 종료)
  → detect (증분이면 detect_incremental)
  → 시맨틱 추출 (.md)
  → build + cluster
  → graphify-out/graph.json · GRAPH_REPORT.md
  → republish → app-graph.html
  → (agentic-work) Runtime용 S3 미러: {user}/documents/llm-wiki/
```

### 문서 추가

LLM Wiki에는 별도 입력 화면이 없습니다(예전 Configure·URL·Sources는 제거). **Settings → Documents**에 파일을 올리고 Documents Sync로 OCR markdown을 만든 뒤, **Wiki → LLM Wiki → Sync**을 실행하세요. 문서를 Documents에서 지웠다면 **Rebuild**로 그래프에서도 지웁니다.

### Wiki 검색

그래프 HTML 좌상단 `Search entities...`에서 Enter → 관련 노드 + **소스 본문 excerpt**. Wiki는 `POST /api/wiki/query`, Conversation Map은 `POST /api/graph/query`이며 둘 다 [graph_query.py](./application/graph_query.py)의 `query_user_graph()`를 사용합니다.

1. **시작 노드** — lexical(label/본문) ∪ 임베딩 hybrid(`hybrid_graph_search: "enable"`일 때 Titan embed)
2. **순회** — BFS(깊이 3) 또는 DFS(깊이 6), `budget`으로 truncate
3. **Excerpt** — PDF 등 binary는 `graphify-out/converted/{stem}*.md`를 우선 읽음

### Agent MCP (`wiki` → `llm-wiki`)

채팅에서 Wiki 코퍼스를 검색하려면 Settings → **MCP**에서 **`wiki`** 를 켭니다. AgentCore Runtime에 배포한 **`llm-wiki` MCP**([`MCP/llm-wiki/`](./MCP/llm-wiki))에 연결되는 정식 Runtime MCP입니다(상세: [llm-wiki.md](./llm-wiki.md)).

| MCP | 도구 | 대상 | 동일 HTTP API | 구현 |
|-----|------|------|---------------|------|
| **`wiki`** (`llm-wiki`) | `recall_wiki(question, actor_id, mode?, budget?)` | `{user}/documents/llm-wiki/graphify-out/graph.json` (S3 미러) | `POST /api/wiki/query` | `MCP/llm-wiki/` (Runtime) |
| **`conversation-map`** | `recall_conversation_map(...)` | `{user}/graph/out/graph.json` | `POST /api/graph/query` | `mcp_conversation_map.py` (stdio) |

- `mode`: `"bfs"`(기본) / `"dfs"`, `budget` 기본 2000, 성공 시 excerpt 최대 12개
- **`wiki`는 MCP에서 직접 선택**합니다. Sync로 `graph.json`이 있어야 검색됩니다
- Runtime MCP는 Sync 후 S3에 미러된 `{user}/documents/llm-wiki/`(그래프)와 `{user}/documents/markdown/`(발췌 원문)을 캐시로 pull해 읽습니다. 배포: `cd MCP/llm-wiki && python3 installer.py`

등록: `application/mcp.list` · `runtime_agent/langgraph/mcp.list` + `mcp_config.py` (`"wiki"`/`"llm-wiki"` → `get_llm_wiki_mcp_url`).

### API 요약

| API | 역할 |
|-----|------|
| `GET /api/wiki/status` | Sync 상태 |
| `POST /api/wiki/sync` | 백그라운드 Sync enqueue |
| `GET /api/wiki/graph` | Wiki Graph HTML |
| `POST /api/wiki/query` | Wiki 문서검색 |
| `PATCH /api/wiki/pattern` | 시각화 패턴 |

### Schedule

대화방에 **예약 작업(job)** 을 등록하고, [Amazon EventBridge Scheduler](https://docs.aws.amazon.com/scheduler/latest/UserGuide/what-is-scheduler.html)가 시각에 맞춰 실행합니다. 실행 결과는 해당 대화방에 일반 채팅 메시지처럼 저장되며, Settings의 **Schedule List**에서 조회·삭제할 수 있습니다.

#### 동작 흐름

```mermaid
flowchart LR
  U["사용자: 매일 8시 날씨 알려줘"] --> SK["my-schedule skill"]
  SK --> API["ECS POST /api/schedules"]
  API --> DDB[(DynamoDB job JSON)]
  API --> EBS["EventBridge Scheduler"]
  EBS -->|"cron/rate 시각"| L["Lambda job_id"]
  L --> DDB
  L --> RUN["ECS POST /api/internal/schedules/{id}/run"]
  RUN --> AG["AgentCore prompt 실행"]
  AG --> MSG["task_id 대화방 메시지 저장"]
```

1. Agent가 `my-schedule` skill로 예약을 생성합니다 (`TASK_ID` = 현재 대화방).
2. ECS가 DynamoDB에 job JSON을 저장하고 EventBridge Scheduler schedule을 등록합니다.
3. 시각이 되면 Scheduler → Lambda(`job_id`) → DynamoDB 조회 → ECS 내부 API.
4. ECS가 `[예약 실행] {prompt}` 로 agent를 돌리고 user/assistant 메시지를 저장합니다.
5. 사용자는 나중에 같은 대화방에서 결과를 확인합니다.

#### 구성 요소

| 구분 | 경로 | 역할 |
|------|------|------|
| Skill | [`runtime_agent/langgraph/skills/my-schedule/`](./runtime_agent/langgraph/skills/my-schedule/) | 예약 생성·조회·수정·삭제 CLI |
| Auth | [`application/schedule_auth.py`](./application/schedule_auth.py) | `ScheduleAgent` HMAC (AgentCore는 session-signing-key를 못 읽음) |
| Store | [`application/schedule_store.py`](./application/schedule_store.py) | DynamoDB CRUD / scan |
| Service | [`application/schedule_service.py`](./application/schedule_service.py) | Scheduler create/update/delete + 완료 job 정리 |
| Run | [`application/services/scheduled_job_service.py`](./application/services/scheduled_job_service.py) | prompt로 chat 경로 실행 |
| API | [`application/api/routes_schedules.py`](./application/api/routes_schedules.py) | REST + Lambda용 internal run |
| Lambda | [`lambda-schedule/lambda_function.py`](./lambda-schedule/lambda_function.py) | Scheduler 타겟 → ECS 호출 |
| UI | [`application/web/src/components/ScheduleListModal.tsx`](./application/web/src/components/ScheduleListModal.tsx) | Settings → Schedule List |
| Infra | [`installer.py`](./installer.py) `deploy_schedule_infrastructure` | DDB / Lambda / Scheduler group·role / secret |

#### Job JSON (DynamoDB)

테이블: `{project}-schedules` (PK `job_id`, GSI `user_id-created_at-index`, `task_id-created_at-index`).

```json
{
  "job_id": "uuid",
  "user_id": "user@example.com",
  "task_id": "대화방 id",
  "runtime_session_id": "AgentCore/checkpoint session",
  "prompt": "오늘 날씨와 미세먼지를 알려줘",
  "title": "아침 날씨",
  "schedule_expression": "cron(0 8 * * ? *)",
  "timezone": "Asia/Seoul",
  "enabled": true,
  "schedule_name": "agentic-work-job-...",
  "schedule_group": "schedule-group-agentic-work",
  "schedule_arn": "arn:aws:scheduler:...",
  "created_at": "...",
  "updated_at": "...",
  "last_run_at": "",
  "last_run_status": "",
  "last_error": ""
}
```

`task_id`는 대화방, `runtime_session_id`는 LangGraph checkpoint / AgentCore 세션입니다. 실행 시 앱은 live task의 `runtime_session_id`를 우선 사용합니다.

#### 인증 (`ScheduleAgent`)

AgentCore Runtime은 `session-signing-key` 읽기가 거부됩니다. vault와 같이 전용 시크릿 `{project}/schedule-agent-token`을 사용합니다.

```http
Authorization: ScheduleAgent v1.<payload_b64>.<sig_b64>
```

payload 예: `{"uid":"<user_id>","exp":<unix>}`.  
Skill·Lambda는 이 헤더로 ECS를 호출하고, 브라우저 Schedule List는 세션 쿠키로 `/api/schedules`에 접근합니다 ([`schedule_auth.require_schedule_user`](./application/schedule_auth.py)).

#### REST API

| Method | Path | 인증 | 설명 |
|--------|------|------|------|
| `POST` | `/api/schedules` | ScheduleAgent 또는 세션 | 예약 생성 (DDB + Scheduler) |
| `GET` | `/api/schedules` | 동일 | 목록 (`?task_id=` 선택) |
| `GET` | `/api/schedules/{job_id}` | 동일 | 단건 조회 |
| `PATCH` | `/api/schedules/{job_id}` | 동일 | prompt/cron/enabled 수정 |
| `DELETE` | `/api/schedules/{job_id}` | 동일 | Scheduler + DDB 삭제 |
| `POST` | `/api/internal/schedules/{job_id}/run` | ScheduleAgent only | Lambda 진입점 (202 async) |

생성 요청 본문 예:

```json
{
  "prompt": "오늘 날씨 알려줘",
  "schedule_expression": "cron(0 8 * * ? *)",
  "task_id": "<현재 대화방>",
  "runtime_session_id": "<optional>",
  "timezone": "Asia/Seoul",
  "title": "아침 날씨",
  "enabled": true
}
```

#### Skill (`my-schedule`)

`application/skills.list`와 `runtime_agent/langgraph/skills/my-schedule/`에 포함됩니다. Agent는 스크립트로만 조작합니다.

```bash
python skills/my-schedule/scripts/manage_schedule.py create \
  --prompt "오늘 날씨와 미세먼지를 알려줘" \
  --cron "cron(0 8 * * ? *)" \
  --timezone Asia/Seoul \
  --title "아침 날씨"

python skills/my-schedule/scripts/manage_schedule.py list --this-task
python skills/my-schedule/scripts/manage_schedule.py delete <job_id>
```

환경 변수: `TASK_ID`, `RUNTIME_SESSION_ID`, `USER_ID` / `CURRENT_USER_ID`, `SCHEDULE_AGENT_TOKEN`(또는 Secrets Manager), `APP_BASE_URL` / config `sharing_url`.

ECS → AgentCore payload에 `task_id`를 넣고, Runtime [`agent.py`](./runtime_agent/langgraph/agent.py)가 `TASK_ID` / `RUNTIME_SESSION_ID` env를 설정합니다.

#### EventBridge Scheduler 표현식

형식: `cron(분 시 일 월 요일 년도)` — 일과 요일 중 하나는 `?`.

| 요청 | schedule_expression | timezone |
|------|---------------------|----------|
| 매일 아침 8시 | `cron(0 8 * * ? *)` | `Asia/Seoul` |
| 평일 9시 | `cron(0 9 ? * MON-FRI *)` | `Asia/Seoul` |
| 1시간마다 | `rate(1 hours)` | `Asia/Seoul` |
| 일회성 (예: 2026-09-17 18:05) | `cron(5 18 17 9 ? 2026)` | `Asia/Seoul` |

Scheduler Target Input은 `{"job_id":"<uuid>"}` 입니다. Legacy EventBridge Rule이 아니라 **EventBridge Scheduler**를 사용합니다.

#### Lambda → ECS 실행

[`lambda-schedule/lambda_function.py`](./lambda-schedule/lambda_function.py):

```python
def handler(event, context):
    job_id = str(event.get("job_id") or "").strip()
    # DynamoDB에서 job 조회 (disabled면 skip)
    # ScheduleAgent HMAC으로 ECS 호출
    # POST {APP_BASE_URL}/api/internal/schedules/{job_id}/run
```

ECS [`scheduled_job_service`](./application/services/scheduled_job_service.py)는 기존 `ChatStreamService`로 agent를 돌리고, user 메시지에 `[예약 실행]` prefix를 붙인 뒤 assistant 응답을 `task_store`에 저장합니다.

#### Settings UI — Schedule List

Sidebar **Settings → Schedule List** ([`ScheduleListModal.tsx`](./application/web/src/components/ScheduleListModal.tsx), ob-note Shared List와 동일 패턴):

- 목록: title, cron/timezone, 활성 여부, 대화방 제목, 최근 실행
- **열기**: 예약을 등록한 `task_id` 대화방으로 전환
- **삭제**: 확인 다이얼로그 후 Scheduler + DDB 삭제 (`다시 묻지 않기` 지원)

API: `GET/DELETE /api/schedules` (세션 쿠키).

#### 앱 기동 시 완료 job 정리

[`server.py` lifespan](./application/server.py)에서 `schedule_service.cleanup_completed_schedules()`를 호출합니다.

- 일회성 cron/at의 실행 시각이 지났으면 삭제
- Scheduler에 스케줄이 없고 DDB만 남은 orphan도 삭제
- `rate(...)` / `cron(... *)` 반복 스케줄은 유지

판별 로직은 [`schedule_has_future_runs`](./application/schedule_service.py)에 있습니다.

#### 인프라 배포

루트 installer가 CloudFront 생성 후 `deploy_schedule_infrastructure()`로 다음을 만듭니다.

- Secrets Manager: `{project}/schedule-agent-token`
- DynamoDB: `{project}-schedules`
- Scheduler group: `schedule-group-{project}`
- Lambda: `lambda-schedule-for-{project}` (+ IAM)
- Scheduler invoke role + ECS task role의 DDB/Scheduler/PassRole 정책
- ECS env: `SCHEDULE_JOBS_TABLE`, `SCHEDULE_GROUP_NAME`, `SCHEDULE_LAMBDA_ARN`, `SCHEDULER_ROLE_ARN`, secret `SCHEDULE_AGENT_TOKEN`

기존 스택만 갱신할 때:

```bash
python3 installer.py --schedule-only
```

AgentCore가 토큰을 읽으려면 Runtime installer 정책에 `{project}/schedule-agent-token*` Allow가 필요합니다 ([`runtime_agent/langgraph/installer.py`](./runtime_agent/langgraph/installer.py)). Web 이미지에도 Schedule API·UI가 포함되어야 하므로 ECS 앱을 재배포하세요.

## 배포하기

아래와 같이 EC2를 이용해 배포 환경을 구성합니다.

1. AWS Console의 EC2에 접속해서 [Launch instance]를 선택합니다.

<img width="970" height="212" alt="image" src="https://github.com/user-attachments/assets/d6b0cb61-7de2-4436-9634-efc6700842d3" />

2. ECS/AgentCore 이미지는 `linux/arm64`로 빌드하므로, EC2 생성시 Architecture로 **Arm64**을 선택하고 나머지는 기본값으로 생성합니다.  

<img width="156" height="119" alt="image" src="https://github.com/user-attachments/assets/5a09e50d-e57b-46c7-9a3f-296a2f197ac8" />

3. 생성한 EC2를 선택하여 [Connect] - [EC2 Instance Connect]로 접속합니다. 이후 아래와 같이 git과 **Python 3.12**를 설치합니다.

Amazon Linux 2023의 기본 `python3`는 3.9입니다. AgentCore Web Search gateway(`targetConfiguration.mcp.connector`)는 **boto3 >= 1.43.32**가 필요하고, 이 버전은 **Python 3.10+**에서만 설치됩니다. 따라서 installer는 `python3.12` + venv로 실행하세요. `/usr/bin/python3` 심볼릭 링크는 바꾸지 마세요.

```bash
cat /etc/os-release

# Amazon Linux 2023
sudo dnf update -y
sudo dnf install -y git python3.12 python3.12-pip python3.12-devel

# Amazon Linux 2 (python3.12 패키지가 없으면 pyenv 등 별도 설치 필요)
# sudo yum install -y git python3 python3-pip
```

버전 확인:

```bash
python3.12 --version
python3 --version   # 시스템 Python(대개 3.9) — installer 실행에는 사용하지 않음
```

4. Docker를 설치하고 데몬을 기동합니다. `Cannot connect to the Docker daemon at unix:///var/run/docker.sock` 에러가 나면 데몬이 꺼져 있거나 권한 문제입니다.

```bash
# Amazon Linux 2023
sudo dnf install -y docker
# Amazon Linux 2
# sudo yum install -y docker

sudo systemctl start docker
sudo systemctl enable docker
sudo usermod -aG docker ec2-user
newgrp docker
docker info
```

5. Workshop의 경우에 아래 형태로 된 Credential을 복사하여 EC2 터미널에 입력합니다.

<img width="700" alt="credential" src="https://github.com/user-attachments/assets/261a24c4-8a02-46cb-892a-02fb4eec4551" />


6. 아래와 같이 git source를 가져옵니다.

```bash
git clone https://github.com/kyopark2014/agentic-work
cd agentic-work
```

7. Python 3.12 가상환경을 만들고 boto3를 설치한 뒤, [installer.py](./installer.py)로 배포합니다.

```bash
python3.12 -m venv .venv
source .venv/bin/activate
pip install boto3 cryptography

# boto3/botocore가 1.43.32 이상인지 확인
python -c "import boto3, botocore; print(boto3.__version__, botocore.__version__)"

python installer.py
```

이미지가 이미 ECR에 있으면 Docker 빌드를 건너뛸 수 있습니다.

```bash
python installer.py --skip-docker-build
```

8. 설치가 완료되면 CloudFront로 접속하여 동작을 확인합니다. Agent를 선택한 후에 적절한 MCP tool을 선택하여 원하는 작업을 수행합니다.

9. 인프라가 더이상 필요없을 때에는 루트 [uninstaller.py](./uninstaller.py)를 이용해 제거합니다. AgentCore Runtime, VPC, ECS, Knowledge Base, ECS app-data용 S3 Files와 함께 `application/config.json`도 정리됩니다.

```bash
source .venv/bin/activate
python uninstaller.py
```

**참고 (트러블슈팅)**

- `Unknown parameter in targetConfiguration.mcp: "connector"` → boto3가 오래됨. Python 3.12 venv에서 `pip install --upgrade 'boto3>=1.43.32'` 후 재실행.
- `additional instances of driver "docker" cannot be created` → installer가 기존 buildx builder를 재사용하거나 classic `docker build`로 fallback합니다. `git pull`로 최신 installer를 받으세요.
- `Cannot connect to the Docker daemon` → `sudo systemctl start docker` 후 `docker info`로 확인하세요.

### Knowledge Base 문서 동기화 하기 

문서 검색은 Documents / AWS Context 경로를 사용합니다. Web UI의 Upload to RAG와 kb-retriever MCP는 제거되었습니다.

Knowledge Base에서 문서를 활용하기 위해서는 S3에 문서 등록 및 동기화가 필요합니다. [S3 Console](https://us-west-2.console.aws.amazon.com/s3/home?region=us-west-2)에 접속하여 "storage-for-agentcore-xxxxxxxxxxxx-us-west-2"를 선택하고, 아래와 같이 docs폴더를 생성한 후에 파일을 업로드 합니다. 

<img width="400" alt="image" src="https://github.com/user-attachments/assets/482f635e-a38d-4525-b9a3-fb1c2a9089c8" />

이후 [Knowledge Bases Console](https://us-west-2.console.aws.amazon.com/bedrock/home?region=us-west-2#/knowledge-bases)에 접속하여, "agentcore"라는 Knowledge Base를 선택합니다. 이후 아래와 같이 [Sync]를 선택합니다.

<img width="1533" height="287" alt="noname" src="https://github.com/user-attachments/assets/2edd3b6b-dbce-4784-b640-139fa84cc223" />

### Local에서 실행하기

AWS 환경을 잘 활용하기 위해서는 [AWS CLI를 설치](https://docs.aws.amazon.com/ko_kr/cli/v1/userguide/cli-chap-install.html)하여야 합니다. EC2에서 배포하는 경우에는 별도로 설치가 필요하지 않습니다. Local에 설치시는 아래 명령어를 참조합니다.

```text
curl "https://awscli.amazonaws.com/awscli-exe-linux-x86_64.zip" -o "awscliv2.zip" 
unzip awscliv2.zip
sudo ./aws/install
```

AWS credential을 아래와 같이 AWS CLI를 이용해 등록합니다.

```text
aws configure
```

설치하다가 발생하는 각종 문제는 [Kiro-cli](https://aws.amazon.com/ko/blogs/korea/kiro-general-availability/)를 이용해 빠르게 수정합니다. 아래와 같이 설치할 수 있지만, Windows에서는 [Kiro 설치](https://kiro.dev/downloads/)에서 다운로드 설치합니다. 실행시는 셀에서 "kiro-cli"라고 입력합니다. 

```python
curl -fsSL https://cli.kiro.dev/install | bash
```

로컬 Python 환경에서 아래와 같이 필요한 패키지를 설치합니다.

```text
pip install -r requirements.txt
```

이후 아래와 같은 명령어로 Web UI를 실행합니다. UI 변경 후에는 [Local 빌드](#local-빌드)의 프론트엔드 빌드 단계를 먼저 실행해야 합니다.

```text
cd application/web && npm install && npm run build
cd ../..
uvicorn application.server:app --host 0.0.0.0 --port 8501
```



### 비동기 실행

에이전트가 즉시 응답하고 백그라운드에서 계속 처리할 수 있습니다. 클라이언트는 동기/비동기 구분 없이 동일한 API 사용가능하고, 세션을 재사용하여 컨텍스트 유지합니다.

```python
import threading
import time
from strands import Agent, tool
from bedrock_agentcore.runtime import BedrockAgentCoreApp

app = BedrockAgentCoreApp()

@tool
def start_background_task(duration: int = 5) -> str:
    """백그라운드에서 지정된 시간 동안 실행되는 태스크 시작"""

    # 비동기 태스크 등록
    task_id = app.add_async_task("background_processing", {"duration": duration})

    # 별도 스레드에서 백그라운드 작업 실행
    def background_work():
        time.sleep(duration)  # 실제 작업 수행
        app.complete_async_task(task_id)  

    threading.Thread(target=background_work, daemon=True).start()

    return f"백그라운드 태스크 시작됨 (ID: {task_id}), {duration}초 후 완료 예정"

agent = Agent(tools=[start_background_task])

@app.entrypoint
def main(payload):
    user_message = payload.get("prompt", "3초짜리 태스크를 시작해줘")
    return {"message": agent(user_message).message}

if __name__ == "__main__":
    app.run()
```

## Security

공개 진입점은 **CloudFront → ALB → ECS** 입니다. ALB는 public subnet의 `internet-facing` Load Balancer이지만, (1) Security Group에서 CloudFront IP만 허용하고, (2) 공유 비밀 헤더가 없으면 ALB가 요청을 거부합니다.

### ALB Security Group (CloudFront only)

[installer.py](./installer.py)의 `create_alb_security_group()`이 `alb-sg-for-{project_name}`을 생성·재사용할 때 HTTP(80) ingress를 AWS managed prefix list로 제한합니다.

| 항목 | 값 |
|------|-----|
| Prefix list 이름 | `com.amazonaws.global.cloudfront.origin-facing` |
| 허용 트래픽 | TCP 80 ← CloudFront origin-facing IP |
| 제거 대상 | TCP 80 ← `0.0.0.0/0` (공개 인터넷) |

관련 함수:

1. `get_cloudfront_origin_facing_prefix_list_id()` — 리전의 managed prefix list ID 조회  
2. `ensure_alb_security_group_cloudfront_ingress()` — prefix list 규칙 추가, 기존 `0.0.0.0/0` 규칙 제거  
3. `create_alb_security_group()` — 신규 생성과 기존 SG 재사용 시 위 규칙을 항상 맞춤  

이로써 ALB DNS로 CloudFront를 우회해 직접 접근하는 경로를 차단합니다. ECS Security Group(`ecs-sg-for-{project_name}`)은 계속 ALB SG에서만 8501을 허용합니다.

### CloudFront → ALB origin header

SG만으로는 공격자가 **자체 CloudFront**를 ALB DNS에 연결해 우회할 수 있으므로, 오리진 공유 비밀 헤더로 한 겹 더 막습니다.

| 항목 | 내용 |
|------|------|
| 헤더 이름 | `X-Custom-Header` |
| 헤더 값 | Secrets Manager `{project_name}/cloudfront-alb-origin-header` (최초 배포 시 랜덤 생성, 소스 하드코딩 없음) |
| CloudFront | ALB 오리진에 해당 헤더를 주입 (`create_cloudfront_distribution` / `_ensure_cloudfront_alb_origin_config`) |
| ALB listener | default action = **403 fixed-response**, 헤더 일치 시에만 target group으로 forward (`ensure_alb_listener_origin_protection`) |

삭제 시 `uninstaller.py`의 `delete_alb_origin_header_secret()`이 해당 시크릿을 제거합니다.

### CloudFront Signed Cookies (S3 `/artifacts` · `/docs` · `/images`)

`sharing_url`로 내려주는 파일 링크는 같은 CloudFront 도메인의 S3 오리진 path입니다. 이 path를 인터넷에 공개하지 않기 위해 **CloudFront Signed Cookies**를 사용합니다.

| 항목 | 내용 |
|------|------|
| 대상 behavior | `/artifacts/*`, `/docs/*`, `/images/*` — `TrustedKeyGroups` 필수 |
| 키 재료 | Secrets Manager `{project_name}/cloudfront-signing-key` (RSA) → CloudFront Public Key + Key Group |
| S3 bucket policy | OAI `s3:GetObject`는 `images/*`·`docs/*`·`artifacts/*`만 (bucket 전체 `/*` 아님) |
| ECS | `CLOUDFRONT_KEY_PAIR_ID`(environment) + `CLOUDFRONT_SIGNING_PRIVATE_KEY`(secrets ARN → JSON `private_key_pem`) |
| 쿠키 | 로그인·`GET /api/session` 시 `CloudFront-Policy` / `CloudFront-Signature` / `CloudFront-Key-Pair-Id` 발급 (로그아웃 시 삭제) |
| 사용자 경험 | 로그인 후 Web UI의 `sharing_url` 링크를 그대로 클릭하면 파일 열림. 쿠키 없으면 **403** |
| 구현 | [application/cloudfront_cookies.py](./application/cloudfront_cookies.py), [application/api/routes_auth.py](./application/api/routes_auth.py), installer `get_or_create_cloudfront_signing_material()` / `ensure_cloudfront_s3_signed_cookies()` |
| 삭제 | `uninstaller.delete_cloudfront_signing_key_secret()` |

기본 ALB behavior(앱 API·SPA)에는 TrustedKeyGroups를 걸지 않습니다. HMAC 세션 쿠키와 Signed Cookies는 역할이 다릅니다(앱 인증 vs S3 정적 파일 접근).

### ALB stickiness cookies

타겟 그룹 stickiness는 **application cookie**(`agent_user_id`)를 사용합니다.

| 항목 | 내용 |
|------|------|
| 이전 | `lb_cookie` → ALB가 `AWSALB` / `AWSALBCORS` 발급. Secure·HttpOnly를 **설정할 수 없음** ([AWS](https://repost.aws/knowledge-center/elb-secure-flag-alb-cookies)) |
| 현재 | `app_cookie` + 쿠키 이름 `agent_user_id` (앱이 HttpOnly·Secure(HTTPS)·SameSite=Lax로 발급) |
| Viewer HTTPS | CloudFront `ViewerProtocolPolicy=redirect-to-https` (브라우저↔CloudFront는 HTTPS) |
| CF→ALB | HTTP + origin custom header (ALB에서 TLS 종료하지 않음) |

installer 재실행 시 기존 타겟 그룹 attributes가 `app_cookie`로 갱신됩니다.

### Security response headers

브라우저 응답에 HSTS·CSP·`X-Frame-Options`·`X-Content-Type-Options`·`Referrer-Policy`를 넣습니다.

| 계층 | 내용 |
|------|------|
| 앱 / uvicorn | Web UI 컨테이너·로컬 실행에 `--no-server-header` — `Server: uvicorn` 미발급 |
| 앱 미들웨어 | [application/security_headers.py](./application/security_headers.py) — HSTS·CSP·frame/nosniff/referrer. CSP는 Google Sign-In 허용 |
| CloudFront | 프로젝트 custom ResponseHeadersPolicy(`{project}-security-headers`): 보안 헤더 + origin `Server`/`X-Powered-By` 제거. installer `get_or_create_cloudfront_response_headers_policy()` / `ensure_cloudfront_security_headers()` |

### HMAC session cookie

Web UI 세션은 평문 `user_id` 쿠키가 아니라 **HMAC 서명 토큰**입니다. 쿠키 값을 임의 이메일로 바꿔도 서명이 맞지 않아 401이 납니다.

| 항목 | 내용 |
|------|------|
| Secret | `{project_name}/session-signing-key` |
| ECS | secrets `SESSION_SIGNING_KEY` (ARN 주입, task def 평문 없음 / `APP_CONFIG_JSON` 비포함) |
| 모듈 | `application/session_cookie.py` + `routes_auth.require_user_id` |
| 삭제 | `uninstaller.delete_session_signing_key_secret()` |

배포 후 기존 평문 쿠키를 가진 사용자는 **다시 로그인**해야 합니다.

### IAM least privilege

권한은 다음 원칙으로 관리합니다.

1. **역할 분리** — 배포자(installer 실행 IAM)와 런타임(ECS / AgentCore / KB) 권한을 분리하고, 런타임만 앱이 실제로 호출하는 API로 한정합니다.
2. **최소 Action** — `bedrock:*`, `s3:*`, `ec2:*` 같은 서비스 와일드카드를 쓰지 않고, Invoke·Retrieve·Get/Put 등 필요한 Action만 허용합니다.
3. **Resource 스코프** — `Resource: "*"` 대신 프로젝트 S3 버킷, Knowledge Base, Runtime/Gateway ARN, AOSS `collection/*`, Tavily secret 등 **이 배포의 리소스**로 한정합니다.
4. **조건·Trust 축소** — Gateway·**AgentCore Runtime**은 `SourceAccount`/`SourceArn`, Runtime의 S3 마운트는 `aws:AgentCoreRuntimeSourceSid` 세션 조건, ECS Task trust는 `ecs-tasks.amazonaws.com`만 허용합니다. AgentCore Runtime trust는 **account root를 포함하지 않습니다**.
5. **죽은 권한 제거** — 미사용 역할(`create_agent_role`)과 CE/Lambda/Cognito 등 코드에서 쓰지 않는 정책을 제거합니다.

installer가 만드는 **런타임 역할** 요약:

| 역할 | 축소 요지 |
|------|-----------|
| ECS Task Role (`role-ecs-task-for-…`) | Bedrock Invoke/Mantle/KB ingest, AgentCore `InvokeAgentRuntime`을 **config 스캔 runtime ARN**으로 한정, 프로젝트 S3 버킷만 |
| Knowledge Base Role | `bedrock:InvokeModel`(+inference profile), 프로젝트 S3 Get/List, `aoss:APIAccessAll`을 `collection/*`로 한정 |
| AgentCore Runtime Role (`AmazonBedrockAgentCoreRuntimePolicyFor…`) | Trust: `bedrock-agentcore` + `SourceAccount`/`SourceArn`(프로젝트 runtime). 권한: 프로젝트 runtime ARN, 공유 Secret(`tavilyapikey*`·`notionapikey*`·`scrapecreatorsapikey*`·`monidapikey*`·`supadataapikey*`만 Allow; `litellmmapikey*`·signing/gateway key는 Deny), 프로젝트 S3는 `artifacts/`·`images/`·`docs/`·`checkpoints/`만 Allow하고 `agentcore-sessions/`(tasks.db·virtual_key.json)는 Deny, Gateway/workload-identity, ECR·로그. Checkpoint는 `checkpoints/*`의 S3 Get/Put으로 저장하고, `/mnt/workspace` 마운트는 `users/${aws:AgentCoreRuntimeSourceSid}/*`로 한정 |
| Websearch Gateway Role | `SourceAccount`/`SourceArn` 조건 유지 |
| 세션 마운트 정책 | `users/${aws:AgentCoreRuntimeSourceSid}/*`로 한정 |

### OpenSearch Serverless (AOSS)

Knowledge Base 벡터 스토어로 OpenSearch Serverless collection(`VECTORSEARCH`)을 사용합니다. 접근은 **네트워크 정책 · data access policy · IAM** 세 계층으로 제어하며, 계정 `root`를 data access principal에 넣지 않습니다.

#### 정책 구성 (`installer.py`)

| 정책 | 이름 예 | 내용 |
|------|---------|------|
| Encryption | `enc-{project}-{region}` | AWS owned key |
| Network | `net-{project}-{region}` | collection + **dashboard** 모두 `AllowFromPublic: true` (인증은 data access/IAM에 위임) |
| Data access | `data-{project}` | collection/index 권한을 **명시적 Principal**에만 부여 |

Data access에 들어가는 Principal (`_opensearch_data_access_principals`):

| Principal | 용도 |
|-----------|------|
| installer 실행 IAM | 인덱스 생성·배포. assume-role(SSO 포함)은 `iam:GetRole`로 **path 포함 full role ARN** 사용 |
| IAM Identity Center 콘솔 역할 (`AWSReservedSSO_*`) | 브라우저 OpenSearch Dashboards 로그인. CLI가 IAM user여도 콘솔 SSO가 동작하도록 자동 포함 |
| Knowledge Base role | Bedrock KB → AOSS 데이터 플레인 |
| EC2 role (선택) | 인자로 넘긴 경우만 |

관련 함수: `_get_installer_iam_arn()`, `_opensearch_identity_center_role_arns()`, `_ensure_opensearch_data_access_principals()`.

KB IAM 인라인 정책의 `aoss:APIAccessAll`은 `Resource: "*"`가 아니라 `arn:aws:aoss:{region}:{account}:collection/*`로 한정합니다.

#### Dashboards 접근

Dashboards URL 예:

`https://{collection-id}.{region}.aoss.amazonaws.com/_dashboards`

브라우저 접속이 되려면 아래가 **모두** 필요합니다.

1. Network policy에 dashboard `AllowFromPublic`(또는 VPC endpoint)
2. Data access Principal에 **콘솔에 로그인한 IAM/SSO role ARN** 포함
3. 해당 주체의 IAM에 `aoss:APIAccessAll` + `aoss:DashboardsAccessAll`

CLI access key(`arn:aws:iam::…:user/…`)와 콘솔 SSO(`arn:aws:sts::…:assumed-role/AWSReservedSSO_…/…`)는 서로 다른 principal입니다. data access에 user만 있고 SSO role이 없으면 Dashboards는 `unauthorized.html` / “You don’t have authorization to access dashboards”로 실패하고, API(SigV4)는 성공할 수 있습니다. installer는 Identity Center 역할을 자동으로 넣어 이 불일치를 막습니다.

콘솔 실제 ARN 확인 (CloudShell):

```bash
aws sts get-caller-identity
```

assume-role이면 data access에는 세션 ARN이 아니라 기본 role ARN(예: `arn:aws:iam::ACCOUNT:role/aws-reserved/sso.amazonaws.com/REGION/AWSReservedSSO_…`)을 넣습니다.

#### 하지 않는 것

- data access에 `arn:aws:iam::{account}:root` 재추가 (계정 내 임의 IAM이 Dashboards/데이터에 접근 가능)
- KB role에 `aoss:APIAccessAll`을 `Resource: "*"`로 복원
- 네트워크만 열어 두고 data access를 느슨하게 두는 구성

레거시 collection에 `root`가 남아 있으면 Dashboards는 열리지만 least privilege에 맞지 않습니다. 신규 배포는 `root` 없이 installer가 넣는 principal만 사용하세요.

## AWS Ops Agent와 연동

agentic-work의 LangGraph agent는 **A2A(Agent2Agent) 1.0**으로 [AWS Ops Agent](https://docs.aws.amazon.com/devopsagent/latest/userguide/)(구 AWS DevOps Agent)를 호출합니다. 채팅에서 리소스 상태나 로그를 묻거나 인시던트 조사를 맡길 수 있습니다. Agent Space 생성 코드와 A2A 단계별 설명은 **[aws-ops-agent.md](./aws-ops-agent.md)** 를 참고하세요.

```mermaid
flowchart LR
  U[사용자] --> W["Web UI (ECS)"]
  W -- invoke_agent_runtime --> A["LangGraph agent<br/>(AgentCore Runtime)"]
  A -- "@tool" --> T[ops_agent_tool.py]
  T -- "A2A 1.0 + SigV4" --> O["AWS Ops Agent<br/>(Agent Space)"]
  O --> R[AWS 리소스·로그]
```

아래와 같이 A2A를 이용해 Ops Agent에 시스템 확인과 같은 작업을 시킬수 있습니다.

<img width="844" height="583" alt="image" src="https://github.com/user-attachments/assets/806379fc-9aa1-452d-bb51-db8a806d13fb" />


### 제공하는 tool

[ops_agent_tool.py](./runtime_agent/langgraph/ops_agent_tool.py)의 tool 3개가 내장 tool로 추가됩니다. Web UI에서 따로 켤 필요는 없습니다.

| tool | 용도 | A2A 요청 |
|---|---|---|
| `ask_ops_agent` | 상태·로그·비용·아키텍처 질문에 바로 답변. `task_id`로 대화를 이어감. 최대 1200초 대기, 대기 중 60초마다 heartbeat | `POST /a2a/message:send` (`chat`) |
| `start_ops_investigation` | 장애의 근본 원인 조사를 시작하고 `task_id` 반환 (5~8분) | `POST /a2a/message:send` (`investigation`) |
| `get_ops_investigation` | 조사 상태와 결과 조회 | `GET /a2a/tasks/{task_id}` |

지연 대상 tool이 15개 이상이면 [Tool Search](#tool-search)에 따라 필요할 때 로드됩니다.

### 연동 방법

**1. Agent Space 준비**

Ops Agent의 Agent Space가 있어야 합니다. 없으면 [aws-ops-agent.md의 0단계](./aws-ops-agent.md#0단계-ops-agent-만들기)를 따라 만듭니다. Space ID는 다음 명령으로 확인합니다.

```bash
aws devops-agent list-agent-spaces --region us-east-1
```

**2. 설정 추가**

`runtime_agent/langgraph/config.json`에 추가합니다.

```json
"ops_agent_space_id": "<AGENT_SPACE_ID>",
"ops_agent_region": "us-east-1"
```

`ops_agent_space_id`가 없으면 tool과 IAM 권한이 추가되지 않습니다.

**3. 배포**

```bash
cd runtime_agent/langgraph
python3 installer.py
```

installer가 Runtime Role에 해당 Agent Space 하나로 제한된 `aidevops` 권한(`CallAwsOpsAgent`)을 추가하고, 이미지를 빌드해 AgentCore Runtime을 갱신합니다. 빌드 과정에서 로컬 Docker의 사용하지 않는 이미지·컨테이너·볼륨·빌드 캐시가 정리되므로 주의하세요. Web UI(ECS)는 다시 배포할 필요가 없습니다.

**4. 사용**

채팅에서 리소스 이름과 리전을 넣어 요청합니다.

```text
AWS Ops Agent에게 us-west-2의 service-for-agentic-work ECS가 정상인지 물어봐줘
us-west-2의 service-for-agentic-work가 14시부터 503을 반환해. 원인 조사를 시작해줘
아까 시작한 조사 결과 알려줘
```

### 인증

AgentCore Runtime의 IAM Role로 **SigV4** 서명(서비스 이름 `aidevops`)을 합니다. 별도 토큰을 저장하지 않습니다. 요청에는 `A2A-Version: 1.0`과 `X-Agent-Space-Id` 헤더가 들어갑니다.

### 주의사항

- agentic-work의 모든 사용자가 이 agent를 통해 **계정 전체의 상태와 로그**를 물을 수 있습니다. 사용자별 제한은 없습니다.
- 채팅과 조사는 Ops Agent가 일한 시간에 따라 과금됩니다.
- 조사가 `COMPLETED`여도 최종 결과가 없을 수 있으며, 이때 tool은 `result_available: false`를 반환합니다.
- 연결을 끊으려면 `ops_agent_space_id`를 지우고 다시 배포합니다.

## Guardrail

`installer.py`가 Amazon Bedrock Guardrail을 자동으로 생성·업데이트합니다. 사용자 입력에서 **성적 표현**과 **프롬프트 공격**(jailbreak, prompt injection)을 차단합니다.

### 설치 시 동작

`python installer.py` 실행 시 아래 순서로 Guardrail이 처리됩니다.

1. IAM 정책·역할 생성
2. **Bedrock Guardrail 생성/업데이트** (`create_bedrock_guardrail`)
3. Docker 이미지 빌드 및 ECR 푸시
4. AgentCore Runtime 생성/업데이트

동일 이름의 Guardrail이 이미 있으면 `update_guardrail`로 정책을 갱신하고, 없으면 `create_guardrail`로 새로 만듭니다.

### 콘텐츠 필터 정책

| 필터 | 입력 | 출력 | 동작 |
|------|------|------|------|
| `SEXUAL` | HIGH | HIGH | 성적 표현이 포함된 질문·응답 차단 |
| `PROMPT_ATTACK` | HIGH | NONE | jailbreak·프롬프트 인젝션 차단 (입력 전용) |

`PROMPT_ATTACK`은 입력에만 적용되므로 `outputStrength`는 AWS API 요구사항에 따라 `NONE`으로 설정합니다.

### 차단 메시지

- **입력 차단**: `요청이 안전 정책에 의해 차단되었습니다. 성적 표현 또는 프롬프트 공격이 감지되었습니다.`
- **출력 차단**: `응답이 안전 정책에 의해 차단되었습니다.`

### config.json 저장 항목

설치 완료 후 `config.json`에 아래 값이 저장됩니다.

| 키 | 설명 |
|----|------|
| `guardrail_id` | Guardrail ID |
| `guardrail_version` | Guardrail 버전 (`DRAFT`) |
| `guardrail_arn` | Guardrail ARN |
| `guardrail_name` | `guardrail-for-{projectName}` 형식의 이름 |

### IAM 권한

AgentCore Runtime 역할(`AmazonBedrockAgentCoreRuntimeRoleFor{projectName}`)에 아래 권한이 추가됩니다.

- `bedrock:GetGuardrail`
- `bedrock:ListGuardrails`
- `bedrock:ApplyGuardrail`

리소스 범위: `arn:aws:bedrock:{region}:{accountId}:guardrail/*`

### Guardrail 생성 예시

`installer.py` 내부에서 아래와 같이 Guardrail을 구성합니다.

```python
bedrock_client = boto3.client("bedrock", region_name=region)

response = bedrock_client.create_guardrail(
    name=f"guardrail-for-{project_name}",
    description="Content safety guardrail: blocks sexual content and prompt attacks.",
    contentPolicyConfig={
        "filtersConfig": [
            {
                "type": "SEXUAL",
                "inputStrength": "HIGH",
                "outputStrength": "HIGH",
                "inputAction": "BLOCK",
                "outputAction": "BLOCK",
                "inputModalities": ["TEXT"],
                "outputModalities": ["TEXT"],
            },
            {
                "type": "PROMPT_ATTACK",
                "inputStrength": "HIGH",
                "outputStrength": "NONE",
                "inputAction": "BLOCK",
                "outputAction": "NONE",
                "inputModalities": ["TEXT"],
            },
        ]
    },
    blockedInputMessaging="요청이 안전 정책에 의해 차단되었습니다. ...",
    blockedOutputsMessaging="응답이 안전 정책에 의해 차단되었습니다.",
)
```

### 추론 시 Guardrail 적용

Guardrail 리소스 생성만으로는 모델 호출 시 자동 적용되지 않습니다. Web UI 사이드바 Settings의 **Guardrail** 토글로 on/off를 제어하고, `guardrail_enabled` 값이 AgentCore payload로 Runtime에 전달됩니다.

모델 종류에 따라 적용 방식이 나뉩니다.

| 모델 | 적용 방식 | 설명 |
|------|-----------|------|
| Claude / Nova | `ChatBedrockConverse` + `guardrail_config` | 입력·출력 모두 Converse API Guardrail로 검사 |
| OpenAI 등 | `check_input_guardrail()` + `apply_guardrail` | 모델 호출 전 입력만 사전 검사 |

#### Claude / Nova: Converse API Guardrail

`get_chat()`에서 Guardrail이 활성화되고 모델 타입이 Claude 또는 Nova이면, 기존 `ChatBedrock` 대신 `ChatBedrockConverse`를 생성합니다. `_guardrail_config()`가 반환한 `guardrail_config`를 생성자에 넘겨 Converse API 호출 시 입력·출력 모두 Guardrail 검사가 적용됩니다.

```python
guardrail_cfg = _guardrail_config()
if guardrail_cfg and profile["model_type"] in ("claude", "nova"):
    boto3_bedrock = boto3.client(
        service_name="bedrock-runtime",
        region_name=bedrock_region,
        config=Config(
            retries={"max_attempts": 30},
            read_timeout=300,
        ),
    )
    converse_kwargs = {
        "model_id": modelId,
        "client": boto3_bedrock,
        "max_tokens": maxOutputTokens,
        "temperature": 0.1,
        "region_name": bedrock_region,
        "guardrail_config": guardrail_cfg,
    }
    if model_type == "claude":
        converse_kwargs["provider"] = "anthropic"
    converse_chat = ChatBedrockConverse(**converse_kwargs)
    converse_chat.streaming = False
    return converse_chat
```

`_guardrail_config()`는 `config.json`의 Guardrail ID·버전을 아래 형태로 조합합니다.

```python
guardrail_config = {
    "guardrailIdentifier": config["guardrail_id"],
    "guardrailVersion": config.get("guardrail_version", "DRAFT"),
    "trace": "enabled",
}
```

동작 요약:

1. `guardrail_enabled`가 `True`이고 `guardrail_id`가 `config.json`에 있을 때만 `guardrail_cfg`가 생성됩니다.
2. Claude 모델은 `provider="anthropic"`을 지정합니다.
3. `ChatBedrockConverse`에 `guardrail_config`를 전달하면 모델 추론 요청마다 입력·출력이 Guardrail로 검사됩니다.
4. Guardrail이 비활성화되었거나 Claude/Nova가 아니면 아래 `ChatBedrock` 경로로 폴백합니다.

#### OpenAI 등: 입력 사전 검사 (`apply_guardrail`)

`ChatBedrockConverse`를 쓰지 않는 모델(OpenAI 등)은 `agent.py`에서 에이전트 실행 전 `chat.check_input_guardrail()`을 호출합니다. 내부적으로 Bedrock Runtime의 `apply_guardrail` API로 사용자 질문을 검사하고, 차단되면 모델 호출 없이 안내 메시지를 반환합니다.

```python
client = boto3.client("bedrock-runtime", region_name=bedrock_region)
response = client.apply_guardrail(
    guardrailIdentifier=guardrail_cfg["guardrailIdentifier"],
    guardrailVersion=guardrail_cfg["guardrailVersion"],
    source="INPUT",
    content=[{"text": {"text": text}}],
)
if response.get("action") == "GUARDRAIL_INTERVENED":
    logger.info("Guardrail blocked user input")
    for output in response.get("outputs", []):
        text_output = output.get("text", {})
        if text_output.get("text"):
            return True, text_output["text"]
    return (
        True,
        "요청이 안전 정책에 의해 차단되었습니다. "
        "성적 표현 또는 프롬프트 공격이 감지되었습니다.",
    )
```

동작 요약:

1. `source="INPUT"`으로 사용자 질문만 검사합니다.
2. `action`이 `GUARDRAIL_INTERVENED`이면 Guardrail이 입력을 차단한 것입니다.
3. `outputs`에 Guardrail이 정의한 차단 메시지가 있으면 그대로 사용자에게 반환합니다.
4. 차단 메시지가 없으면 기본 한국어 안내 문구를 반환합니다.

`agent.py` 호출 흐름:

```python
if query and chat.guardrail_enabled and not chat.uses_converse_guardrail():
    blocked, blocked_message = chat.check_input_guardrail(query)
    if blocked:
        yield {"result": {"messages": [{"role": "assistant", "content": blocked_message}], "image_url": []}}
        return
```

Claude/Nova는 `uses_converse_guardrail()`이 `True`이므로 위 사전 검사는 건너뛰고, Converse API Guardrail이 입력·출력을 함께 처리합니다.

Guardrail 동작시 결과는 아래와 같습니다. 

<img width="718" height="215" alt="image" src="https://github.com/user-attachments/assets/b815edfb-9617-4799-8f27-39d45c408068" />

## Observability Setup

AgentCore Evaluations는 CloudWatch에 수집된 OpenTelemetry span을 읽어 품질을 점수화합니다. 따라서 **Observability(트레이스 수집)가 Evaluation의 전제 조건**입니다.

### 자동 설정 (installer)

[runtime_agent/langgraph/installer.py](./runtime_agent/langgraph/installer.py) 설치 시 `setup_agentcore_observability()` 단계에서 아래를 자동 구성합니다.

| 항목 | 모듈 | 설명 |
|------|------|------|
| CloudWatch Transaction Search | [observability.py](./runtime_agent/langgraph/observability.py) | `aws/spans` 로그 그룹, X-Ray trace destination |
| Runtime trace delivery | `observability.py` | AgentCore Runtime → CloudWatch TRACES 전달 |
| Telemetry evaluation | `observability.py` | CloudWatch Observability Admin 평가 시작 |

```bash
cd runtime_agent/langgraph
python3 installer.py
```

설치 후 `config.json`에 `agent_runtime_arn`이 저장되며, GenAI Observability 콘솔에서 trace·span을 확인할 수 있습니다.

### Runtime 컨테이너 계측

[runtime_agent/langgraph/Dockerfile](./runtime_agent/langgraph/Dockerfile)과 [agent.py](./runtime_agent/langgraph/agent.py)에 아래가 포함되어 있습니다.

| 구성 요소 | 역할 |
|-----------|------|
| `aws-opentelemetry-distro` | ADOT — CloudWatch로 span 전송 |
| `opentelemetry-instrumentation-langchain` | LangGraph/LangChain 호환 span 생성 (Evaluation 필수 scope) |
| `opentelemetry-instrument` (CMD) | uvicorn 프로세스 자동 계측 |
| `LangchainInstrumentor().instrument()` | `opentelemetry.instrumentation.langchain` scope로 trace 발행 |
| `OTEL_INSTRUMENTATION_GENAI_CAPTURE_MESSAGE_CONTENT=true` | LLM 입·출력 내용을 span에 포함 (평가에 필요) |
| `OTEL_RESOURCE_ATTRIBUTES=service.name=runtime_langgraph.DEFAULT` | Evaluation 데이터 소스의 service name |

Evaluation이 인식하는 span scope:

- `opentelemetry.instrumentation.langchain`
- `openinference.instrumentation.langchain`

ADOT만으로는 `starlette`, `httpx` span만 생성되므로 **LangChain instrumentation이 반드시 필요**합니다.

### 수동 확인

1. Agent를 1~2회 호출한 뒤 **2~5분** 대기 (span 수집 지연)
2. CloudWatch 로그 그룹 확인:
   - `/aws/bedrock-agentcore/runtimes/runtime_langgraph-<id>-DEFAULT`
   - `aws/spans` (Transaction Search)
3. [GenAI Observability 콘솔](https://docs.aws.amazon.com/bedrock-agentcore/latest/devguide/observability-configure.html)에서 trace 확인

> Transaction Search가 계정에서 한 번도 활성화되지 않았다면 span export가 최대 10~15분 지연될 수 있습니다.

## AgentCore Evaluations

[Amazon Bedrock AgentCore Evaluations](https://docs.aws.amazon.com/bedrock-agentcore/latest/devguide/evaluations.html)는 CloudWatch에 수집된 OpenTelemetry span을 LLM-as-a-Judge로 점수화합니다. LangGraph는 `opentelemetry-instrumentation-langchain`(또는 OpenInference)으로 계측해야 Evaluation이 인식하는 scope를 만듭니다.

전제 조건은 [Observability Setup](#observability-setup)입니다. installer가 Observability → Evaluations 순으로 설정합니다.

```bash
cd runtime_agent/langgraph
python3 installer.py
```

### 1. Online Evaluation 설정

Observability 다음 단계로 [evaluation.py](./runtime_agent/langgraph/evaluation.py)의 `setup_agentcore_evaluations()`가 실행됩니다.

| 항목 | 값 |
|------|-----|
| IAM 역할 | `AmazonBedrockAgentCoreEvaluationRoleFor{projectName}` |
| Config 이름 | `{projectName}_langgraph_online_eval` (예: `langgraph_runtime_langgraph_online_eval`) |
| Evaluator | `Builtin.Helpfulness`, `Builtin.GoalSuccessRate`, `Builtin.ToolSelectionAccuracy` |
| Sampling | 10% |
| `sessionTimeoutMinutes` | **5분** |
| Data source | log group `/aws/bedrock-agentcore/runtimes/<runtime-id>-DEFAULT`, service `runtime_langgraph.DEFAULT` |
| 결과 로그 | `/aws/bedrock-agentcore/evaluations/results/<config-id>` |

`config.json`에 저장되는 키: `evaluation_execution_role_arn`, `online_evaluation_config_name`, `evaluation_service_name`, `evaluation_log_group`, `evaluation_session_timeout_minutes`.

콘솔: **Amazon Bedrock AgentCore → Evaluation**.

#### `sessionTimeoutMinutes`

Online evaluation은 같은 `session.id`(대개 AgentCore `runtimeSessionId`)의 span을 모은 뒤, **마지막 활동 이후 N분 유휴**하면 세션이 끝난 것으로 보고 평가합니다.

- 기본(서비스): 15분 → 이 프로젝트는 **5분**으로 설정
- 태스크별 `runtimeSessionId`로 같은 대화 턴이 한 세션에 계속 쌓임
- timeout이 길면 세션 span이 [한도](https://docs.aws.amazon.com/bedrock-agentcore/latest/devguide/bedrock-agentcore-limits.html)(**1000 spans / 15 MB**)를 넘어 `ValidationException`이 납니다

에이전트 대화 세션을 끊는 설정이 아니라, **평가용 세션 경계를 나누는 타이머**입니다. 값은 `evaluation.py`의 `DEFAULT_SESSION_TIMEOUT_MINUTES`에서 바꾸며, installer 재실행 시 기존 config를 `update_online_evaluation_config`로 갱신합니다.

### 2. On-demand 평가 (개발·검증)

에이전트 호출 후 **특정 세션의 span을 직접 넣어** 즉시 평가합니다. Online evaluation과 달리 sampling/idle timeout을 기다리지 않습니다.

> Data-plane `Evaluate` API는 `sessionId`만 받는 API가 **아닙니다**. CloudWatch(`aws/spans`)에서 조회한 OTEL span JSON을 `evaluationInput.sessionSpans`로 전달해야 합니다 (세션당 **최대 1000 spans / 15 MB**).

**AgentCore CLI** (프로젝트/`agentcore` 환경에 따라 span 수집을 대행할 수 있음):

```bash
agentcore run eval \
  --runtime runtime_langgraph \
  --session-id "<runtimeSessionId>" \
  --evaluator Builtin.Helpfulness Builtin.GoalSuccessRate
```

**boto3** (span을 이미 수집한 경우):

```python
import boto3

client = boto3.client("bedrock-agentcore", region_name="us-west-2")
# session_spans: aws/spans에서 해당 session.id의 OTEL span 객체 리스트
response = client.evaluate(
    evaluatorId="Builtin.Helpfulness",
    evaluationInput={"sessionSpans": session_spans},
    # 선택: 특정 trace만 평가
    # evaluationTarget={"traceIds": ["<traceId>"]},
)
```

개발 중 품질 게이트·단일 세션 재현에 적합합니다. 장시간 Chat 세션은 span 한도를 넘기기 쉬우므로 **짧은 세션** 또는 `evaluationTarget.traceIds`로 범위를 줄여 호출하세요.

### 3. Online 평가 (운영 모니터링)

installer가 만든 online evaluation config가 `enableOnCreate=True`로 활성화되면, 샘플링된 운영 세션이 **자동으로** 평가됩니다. 결과는 `/aws/bedrock-agentcore/evaluations/results/<config-id>`에 JSON으로 저장됩니다.

콘솔: **Amazon Bedrock AgentCore → Evaluation**

운영 트래픽 모니터링용입니다. 이미 config가 있으면 installer/`evaluation.py`가 `update_online_evaluation_config`로 rule(sampling, `sessionTimeoutMinutes`)을 갱신합니다.

수동 생성 예:

```python
import boto3

client = boto3.client("bedrock-agentcore-control", region_name="us-west-2")
client.create_online_evaluation_config(
    onlineEvaluationConfigName="langgraph_runtime_langgraph_online_eval",
    rule={
        "samplingConfig": {"samplingPercentage": 10.0},
        "sessionConfig": {"sessionTimeoutMinutes": 5},
    },
    dataSourceConfig={
        "cloudWatchLogs": {
            "logGroupNames": [
                "/aws/bedrock-agentcore/runtimes/runtime_langgraph-<id>-DEFAULT"
            ],
            "serviceNames": ["runtime_langgraph.DEFAULT"],
        }
    },
    evaluators=[
        {"evaluatorId": "Builtin.Helpfulness"},
        {"evaluatorId": "Builtin.GoalSuccessRate"},
        {"evaluatorId": "Builtin.ToolSelectionAccuracy"},
    ],
    evaluationExecutionRoleArn=(
        "arn:aws:iam::<account>:role/"
        "AmazonBedrockAgentCoreEvaluationRoleFor<projectName>"
    ),
    enableOnCreate=True,
)
```

| 구분 | On-demand | Online |
|------|-----------|--------|
| 용도 | 개발·재현·CI | 운영 연속 모니터링 |
| 트리거 | API/CLI로 즉시 | sampling + session idle 후 자동 |
| 입력 | `sessionSpans` 직접 전달 | CloudWatch log group + service name |
| 이 프로젝트 | 수동 호출 | installer가 config 생성/갱신 |

### 4. Built-in Evaluator

| Evaluator | 레벨 | 용도 |
|-----------|------|------|
| `Builtin.Helpfulness` | Trace | 응답 유용성 |
| `Builtin.GoalSuccessRate` | Session | 목표 달성 |
| `Builtin.ToolSelectionAccuracy` | Tool call | 도구 선택 정확도 |
| `Builtin.Correctness` | Trace | 사실 정확성 (ground truth 필요) |
| `Builtin.InstructionFollowing` | Trace | 지시 준수 |
| `Builtin.TrajectoryExactOrderMatch` | Session | 도구 호출 순서 검증 |

### 5. 트러블슈팅

| 증상 | 원인 | 해결 |
|------|------|------|
| Dashboard/결과가 비어 있음 | 샘플링(10%) 미포함, 또는 session idle(5분) 전 | 여러 세션 호출 후 5분+ 대기, 결과 로그 그룹 확인 |
| `Session cannot be evaluated as the size of all spans... exceeds the maximum limit` | Chat 장시간 세션 + 메시지 content capture로 span이 1000개/15MB 초과 | `sessionTimeoutMinutes` 유지(5분), 짧은 세션으로 검증, 필요 시 content capture 축소 |
| `no spans with supported scope` | LangChain instrumentation 미적용 | Dockerfile / `LangchainInstrumentor` 확인 후 이미지 재배포 |
| span은 있으나 평가 없음 | Transaction Search 미활성 또는 수집 지연 | installer Observability 단계 재실행, 2~5분 대기 |
| 메시지 내용이 평가에 없음 | GenAI content capture 비활성 | `OTEL_INSTRUMENTATION_GENAI_CAPTURE_MESSAGE_CONTENT=true` |

### 6. 적용 순서

1. `python3 installer.py` — 이미지 배포 + Observability + Evaluations
2. Agent 호출 → `aws/spans`에서 LangChain scope span 확인
3. On-demand로 단일 세션 검증 (선택) → Online evaluation이 운영 트래픽 모니터링
4. 5분 유휴 후 Evaluation 콘솔 / `/aws/bedrock-agentcore/evaluations/results/...` 에서 점수 확인

## Dashboard

LangGraph AgentCore Runtime의 운영 상태·토큰 사용량·예상 비용을 CloudWatch 대시보드에서 확인할 수 있습니다. [runtime_agent/langgraph/installer.py](./runtime_agent/langgraph/installer.py) 설치 마지막 단계에서 대시보드가 자동 생성되며, 이름은 `{projectName}-monitoring` 형식입니다.

### 생성 방법

루트 인프라 배포 후 LangGraph Runtime installer를 실행하면 대시보드가 함께 생성됩니다.

```bash
cd runtime_agent/langgraph
python3 installer.py
```

설치가 완료되면 터미널에 CloudWatch 대시보드 URL이 출력됩니다. `config.json`의 `cloudwatch_dashboard_name`에도 대시보드 이름이 저장됩니다.

```
https://{region}.console.aws.amazon.com/cloudwatch/home?region={region}#dashboards/dashboard/{projectName}-monitoring
```

대시보드만 다시 만들려면 installer를 재실행하거나, `installer.py`의 `create_monitoring_dashboard()`를 호출합니다.

### 구성 요소

| 구분 | 메트릭 소스 | 주요 항목 |
|------|-------------|-----------|
| Runtime 운영 | `AWS/Bedrock-AgentCore` (AgentCore vended) | Invocations, Session Count, Latency, Errors, Throttles |
| 리소스 사용 | `AWS/Bedrock-AgentCore` | CPUUsed-vCPUHours, MemoryUsed-GBHours |
| 토큰·모델 비용 | `LangGraph/AgentCoreRuntime` (커스텀) | InputTokens, OutputTokens, TotalTokens, EstimatedModelCostUSD, LLMInvocations |

**커스텀 토큰 메트릭**은 [runtime_agent/langgraph/langgraph_agent.py](./runtime_agent/langgraph/langgraph_agent.py)의 `call_model`에서 LLM 응답의 `usage_metadata`를 읽어 [runtime_agent/langgraph/cloudwatch_metrics.py](./runtime_agent/langgraph/cloudwatch_metrics.py)가 CloudWatch에 발행합니다. 대시보드 정의와 비용 추정 로직도 동일 모듈에 있습니다.

### 대시보드 위젯

- **Runtime**: 호출 수, 세션 수, 지연 시간(p99), 시스템/사용자 오류, 스로틀
- **토큰**: Input/Output/Total Tokens, 모델별 Total Tokens, LLM 호출 수
- **리소스**: Runtime CPU(vCPU-Hours), Memory(GB-Hours)
- **예상 비용(USD)**: 모델 비용, Runtime CPU 비용, Runtime 메모리 비용, **총 예상 비용**(모델 + CPU + 메모리)
- **24시간 요약**: Total Tokens, Model Cost, Invocations, Total Cost

### 비용 추정 기준

대시보드의 비용은 **추정치**이며, 실제 청구액은 AWS 청구서를 기준으로 합니다.

| 항목 | 단가 (USD) |
|------|------------|
| Runtime CPU | $0.0895 / vCPU-hour |
| Runtime Memory | $0.00945 / GB-hour |
| 모델 토큰 | Bedrock on-demand 단가 (예: Claude Sonnet $3 / $15 per 1M input/output tokens) |

모델별 단가는 `cloudwatch_metrics.py`의 `MODEL_PRICING_PER_MILLION`에 정의되어 있으며, 등록되지 않은 모델은 기본값(입력 $3, 출력 $15 / 1M tokens)으로 추정합니다.

### IAM 및 주의사항

- AgentCore Runtime IAM 역할에 `cloudwatch:PutMetricData` 권한이 포함되어야 토큰 메트릭이 발행됩니다. installer가 `AmazonBedrockAgentCoreRuntimePolicyFor{projectName}` 정책을 갱신합니다.
- **토큰 메트릭**은 `cloudwatch_metrics.py`가 포함된 Docker 이미지를 배포한 뒤 LLM 호출부터 수집됩니다. 대시보드만 재생성한 경우에도 Runtime 이미지를 다시 빌드·배포해야 토큰 차트에 데이터가 표시됩니다.
- AgentCore vended 메트릭(`CPUUsed-vCPUHours`, `MemoryUsed-GBHours` 등)은 최대 **60분** 지연될 수 있습니다.
- GenAI Observability 콘솔에서 trace·span을 함께 보려면 [CloudWatch Transaction Search](https://docs.aws.amazon.com/bedrock-agentcore/latest/devguide/observability-configure.html)를 계정에서 한 번 활성화해야 합니다.

생성된 Dashboard는 아래와 같습니다.

<img width="1000" alt="image" src="https://github.com/user-attachments/assets/88390975-6131-4c6a-9f17-5f01bc3400f4" />


## 실행 결과

"https://openai.com/index/how-agents-are-transforming-work/ 를 정리해주세요."와 같이 입력하면 웹의 정보를 편리하게 활용할 수 있습니다.

<img width="800" alt="image" src="https://github.com/user-attachments/assets/9f13f8e7-a572-4b70-b166-fe2c99898c5e" />

"aws-document로 agent evalutation 에 대해 조사해줘."로 하면 아래와 같이 많은 tool을 이용해 필요한 정보를 조회합니다.

<img width="800" alt="image" src="https://github.com/user-attachments/assets/6c3a92c4-cd05-42b3-9e40-0122133f489e" />

수집된 정보를 정리하여 아래와 같이 제공합니다.

<img width="800" alt="image" src="https://github.com/user-attachments/assets/7069c737-f72d-4289-8c09-04e8aba806a1" />


## Google Drive 연결

Google의 원격 Drive MCP(`https://drivemcp.googleapis.com/mcp/v1`)를 Streamable HTTP로 연결합니다. 웹 UI에서 사용자별 Google OAuth access token을 받은 뒤, AgentCore Runtime invoke payload의 `google_drive_access_token`으로 전달합니다. 상세 메모는 [google-drive-mcp.md](./google-drive-mcp.md)를 참고하세요. Gmail·Calendar·Drive는 **Google 연결 하나**를 공유합니다. 자세한 내용은 [Google 통합 연결](./gmail-mcp.md#google-통합-연결)을 참고하세요. 한 번 동의하면 세 서비스를 모두 쓸 수 있습니다.

### 1. Google Cloud 사전 설정

1. **API 활성화** (둘 다 필요)
   - Google Drive API (`drive.googleapis.com`)
   - Google Drive MCP API (`drivemcp.googleapis.com`)
2. **OAuth consent screen**에 스코프 추가
   - `https://www.googleapis.com/auth/drive.readonly`
   - `https://www.googleapis.com/auth/drive.file`
3. Publishing status가 **Testing**이면 **Test users**에 사용할 Google 계정(예: 본인)을 등록합니다.  
   미등록 시 `403 access_denied` / “앱은 현재 테스트 중이며 개발자가 승인한 테스터만…” 오류가 납니다.
4. 기존 웹 앱 OAuth 클라이언트(`application/config.json`의 `google_client_id`)에서
   - **Use this client for an AI-powered agent** 체크
   - Authorized JavaScript origins에 앱 origin 등록 (예: `https://cowork.my-agentic-ai.click`, 로컬이면 `http://localhost:…`)
5. Developer Preview 가이드: [Configure the Drive MCP server](https://developers.google.com/workspace/drive/api/guides/configure-mcp-server)

### 2. 웹 UI에서 연결

1. 로그인 후 Sidebar → **MCP** → **`gdrive` 체크**
2. 상태가 “연결됨”이 아니면 **Google 연결** 클릭 → Google 권한 동의 완료  
   (`Popup window closed`가 나오면 팝업을 닫지 말고 동의를 끝까지 완료하세요.)
3. MCP 패널에 **「Drive MCP 연결됨」**이 보이는지 확인
4. 채팅에서 Drive 관련 요청 (예: “드라이브 최근 파일 목록 보여줘”)

토큰은 약 1시간 후 만료됩니다. 만료 시 **다시 연결**하거나, `gdrive`가 선택된 채팅 전송 시 브라우저가 silent refresh를 시도합니다.

### 3. 동작 흐름

```
Web UI (GSI token client + Drive scopes)
  → POST /api/session/google-drive  (앱에 토큰 저장)
  → chat invoke
  → runtime_mode: 사용자 토큰 조회
  → AgentCore payload.google_drive_access_token
  → Runtime chat.create_agent
  → MCPAdapter → https://drivemcp.googleapis.com/mcp/v1
     Authorization: Bearer <access_token>
```

로그인만으로는 Drive가 붙지 않습니다. **MCP에서 `gdrive`를 켜고** OAuth 연결이 있어야 Runtime 도구 목록에 `search_files`, `list_recent_files` 등이 등록됩니다.

### 4. 제공 도구

`search_files`, `list_recent_files`, `get_file_metadata`, `read_file_content`, `download_file_content`, `create_file`, `copy_file`, `get_file_permissions`

### 5. 주요 파일

| 파일 | 역할 |
|------|------|
| [application/google_drive_auth.py](./application/google_drive_auth.py) | 사용자별 토큰 저장/조회 |
| [application/api/routes_auth.py](./application/api/routes_auth.py) | `/api/session/google-drive` API |
| [application/runtime_mode.py](./application/runtime_mode.py) | invoke 시 토큰 주입 |
| [runtime_agent/langgraph/mcp_config.py](./runtime_agent/langgraph/mcp_config.py) | `gdrive` MCP 정의 |
| [runtime_agent/langgraph/google_drive_bearer_auth.py](./runtime_agent/langgraph/google_drive_bearer_auth.py) | 요청마다 Bearer 주입 |
| [application/web/src/googleAuth.ts](./application/web/src/googleAuth.ts) | Gmail·Calendar·Drive 공용 Google 연결 |

### 6. 문제 해결

| 증상 | 원인 | 조치 |
|------|------|------|
| `403 access_denied` (인증 절차 미완료 / 테스터만 가능) | OAuth consent가 Testing이고 계정이 테스터 아님 | GCP → OAuth 동의 화면 → Test users에 계정 추가 |
| UI는 “연결됨”인데 에이전트가 Drive 도구 없다고 함 | Runtime에서 Drive MCP 로드 실패, 또는 같은 session에 실패 결과가 캐시됨 | CloudWatch에서 `Failed to load MCP server 'drive'` 확인 후 **새 task**로 재시도 |
| `drivemcp.googleapis.com` → **403 Forbidden** | Drive MCP API 미활성화, 또는 OAuth 클라이언트에 AI agent 미설정, 스코프 부족 | API 활성화 + “Use this client for an AI-powered agent” + 스코프 확인 후 **다시 연결** |
| payload에 `gdrive` 없음 / `google_drive_access_token` 빈 문자열 | MCP에서 `gdrive` 미선택 또는 토큰 미연결 | Sidebar에서 `gdrive` 체크 + Google 연결 |
| `Popup window closed` | OAuth 팝업을 닫아 재인증 중단 | **다시 연결** 후 팝업에서 동의 완료 |

AgentCore Runtime 로그 예:

```
WARNING drive MCP skipped: google_drive_access_token missing
HTTP Request: POST https://drivemcp.googleapis.com/mcp/v1 "HTTP/1.1 403 Forbidden"
ERROR Failed to load MCP server 'drive': Server returned an error response
```


- **search_files, list_recent_files 같은 Google Drive MCP 도구가 연결되어 있지 않아요.** 라고 나오는 경우

[Drive MCP 서버 구성](https://developers.google.com/workspace/drive/api/guides/configure-mcp-server?hl=ko)에 따라서 데이터 액세스에 "직접 범위 추가"에 아래를 추가하세요.

```text
https://www.googleapis.com/auth/drive.readonly
https://www.googleapis.com/auth/drive.file
```

또한, API 및 서비스에서 "Google Drive API", "Google Drive MCP API"을 찾아서 사용설정합니다. 또, "AI 기반 에이전트에 이 클라이언트 사용" checkbox를 선택합니다.

## Gmail 연결

Google의 원격 Gmail MCP(`https://gmailmcp.googleapis.com/mcp/v1`)를 Drive와 같은 방식으로 연결합니다. 로그인한 Google 계정(본인 메일함)만 연결할 수 있고, 메일 검색·읽기·초안·답장·전달·발신 도구를 제공합니다. 발신은 사용자 확인 없이 바로 실행됩니다. 상세 내용은 [gmail-mcp.md](./gmail-mcp.md)를 참고하세요.

1. API 및 서비스에서 "Gmail API", "Gmail MCP API"를 사용설정하고, 데이터 액세스에 아래 범위를 추가합니다.

```text
https://www.googleapis.com/auth/gmail.readonly
https://www.googleapis.com/auth/gmail.compose
https://www.googleapis.com/auth/gmail.modify
```

2. OAuth 클라이언트에서 "AI 기반 에이전트에 이 클라이언트 사용"을 선택합니다 (Drive에서 이미 했다면 생략).
3. Sidebar → **MCP** → `gmail`을 체크하고 **Google 연결**에서 로그인한 계정으로 동의합니다. 이미 통합 연결을 했다면 생략됩니다.

### 7. 제한

- 서버 OAuth로 연결하면 refresh token으로 자동 갱신됩니다. 서버가 client secret을 읽지 못할 때만 GSI access token을 사용합니다.
- AgentCore Runtime은 앱 디스크의 토큰 파일을 읽지 않으므로, 매 invoke payload로 토큰을 전달합니다.
- OAuth 클라이언트에 AI agent 설정이 없으면 Google이 MCP 요청을 거절할 수 있습니다.
- Drive MCP 로드에 한 번 실패하면 동일 `runtimeSessionId`에서는 캐시된 도구 목록을 재사용할 수 있으므로, 설정 수정 후에는 **새 task**에서 확인하는 것이 안전합니다.


## Reference 

[Configure the Drive MCP server](https://developers.google.com/workspace/drive/api/guides/configure-mcp-server)

[Invoke streaming agents](https://docs.aws.amazon.com/bedrock-agentcore/latest/devguide/runtime-invoke-agent.html)

[Get started with the Amazon Bedrock AgentCore Runtime starter toolkit](https://docs.aws.amazon.com/bedrock-agentcore/latest/devguide/runtime-getting-started-toolkit.html)

[Amazon Bedrock AgentCore - Developer Guide](https://docs.aws.amazon.com/pdfs/bedrock-agentcore/latest/devguide/bedrock-agentcore-dg.pdf)

[BedrockAgentCoreControlPlaneFrontingLayer](https://boto3.amazonaws.com/v1/documentation/api/latest/reference/services/bedrock-agentcore-control.html)

[get_agent_runtime](https://boto3.amazonaws.com/v1/documentation/api/latest/reference/services/bedrock-agentcore-control/client/get_agent_runtime.html)

[Amazon Bedrock AgentCore Samples](https://github.com/awslabs/amazon-bedrock-agentcore-samples)

[Amazon Bedrock AgentCore](https://buttoned-gull-5fa.notion.site/Amazon-Bedrock-AgentCore-23708996fdd380c2a6e1ffaa2e08c000)

[Amazon Bedrock AgentCore RuntCode Interpreter](https://github.com/awslabs/amazon-bedrock-agentcore-samples/tree/main/01-tutorials/05-AgentCore-tools/01-Agent-Core-code-interpreter)

[Add observability to your Amazon Bedrock AgentCore resources](https://docs.aws.amazon.com/bedrock-agentcore/latest/devguide/observability-configure.html)

[AgentCore generated runtime observability data](https://docs.aws.amazon.com/bedrock-agentcore/latest/devguide/observability-runtime-metrics.html)

[Evaluate agent performance with Amazon Bedrock AgentCore Evaluations](https://docs.aws.amazon.com/bedrock-agentcore/latest/devguide/evaluations.html)

[Create online evaluation - Amazon Bedrock AgentCore](https://docs.aws.amazon.com/bedrock-agentcore/latest/devguide/create-online-evaluations.html)

[AgentCore Evaluations prerequisites](https://docs.aws.amazon.com/bedrock-agentcore/latest/devguide/evaluations-prerequisites.html)

[Hosting Strands Agents with Amazon Bedrock models in Amazon Bedrock AgentCore Runtime](https://github.com/awslabs/amazon-bedrock-agentcore-samples/blob/main/01-tutorials%2F06-AgentCore-observability%2F01-Agentcore-runtime-hosted%2Fruntime_with_strands_and_bedrock_models.ipynb)

[Agentic AI 펀드 매니저](https://github.com/ksgsslee/investment_advisor_strands)

[AWS re:Invent 2025 - Architecting scalable and secure agentic AI with Bedrock AgentCore (AIM431)](https://www.youtube.com/watch?v=wqmeZOT6mmc)


[Deploy Production-Ready Agents in 22 Minutes with AgentCore Runtime](https://www.youtube.com/watch?v=Q-tYIAuv9WI)

[AgentCore Workshop](https://atomoh.gitbook.io/aiops)

