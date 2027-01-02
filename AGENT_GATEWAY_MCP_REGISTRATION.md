# agent-gateway MCP 등록 완료

## 등록 정보

agent-gateway MCP가 Claude Code 프로젝트에 등록되었습니다.

### 📋 등록된 MCP 설정

| 항목 | 값 |
|------|-----|
| **이름** | `agent-gateway` / `websearch` |
| **타입** | `streamable_http` |
| **URL** | `https://bedrock-agentcore.us-west-2.amazonaws.com/agent-gateway` |
| **인증** | AWS SigV4 (`bedrock-agentcore` service, `us-west-2` region) |
| **상태** | ✅ 활성화 |

### 📁 설정 파일

#### 1. `.claude/mcp.json` - MCP 서버 정의
```json
{
  "mcpServers": {
    "agent-gateway": {
      "type": "streamable_http",
      "url": "https://bedrock-agentcore.us-west-2.amazonaws.com/agent-gateway",
      "auth_type": "aws_sigv4",
      "auth_region": "us-west-2",
      "auth_service": "bedrock-agentcore",
      "description": "AgentCore Web Search Gateway - AWS IAM authenticated MCP for web search"
    },
    "websearch": {
      "type": "streamable_http",
      "url": "${AGENTCORE_WEBSEARCH_GATEWAY_URL}",
      "auth_type": "aws_sigv4",
      "auth_region": "us-west-2",
      "auth_service": "bedrock-agentcore",
      "description": "Web Search via AgentCore Gateway (URL resolved at runtime)"
    }
  }
}
```

#### 2. `.claude/launch.json` - 런타임 설정
```json
{
  "version": "0.0.1",
  "configurations": [
    {
      "name": "agent-gateway-mcp",
      "description": "AgentCore Web Search Gateway MCP Server",
      "type": "mcp",
      "transport": "streamable_http",
      "url": "https://bedrock-agentcore.us-west-2.amazonaws.com/agent-gateway",
      "auth": {
        "type": "aws_sigv4",
        "region": "us-west-2",
        "service": "bedrock-agentcore"
      },
      "enabled": true
    }
  ]
}
```

## 🔐 인증 요구사항

### AWS IAM 권한
실행 환경의 AWS credential이 다음 권한을 가져야 합니다:

```json
{
  "Version": "2012-10-17",
  "Statement": [
    {
      "Effect": "Allow",
      "Action": [
        "bedrock-agentcore:InvokeGateway",
        "bedrock-agentcore:InvokeWebSearch"
      ],
      "Resource": "*"
    }
  ]
}
```

### 환경 설정
- **AWS Credential 소스** (자동 감지 순서):
  1. 환경 변수: `AWS_ACCESS_KEY_ID`, `AWS_SECRET_ACCESS_KEY`, `AWS_SESSION_TOKEN`
  2. `~/.aws/credentials` 파일
  3. EC2/ECS/Lambda IAM Role
  4. `AWS_PROFILE` 프로파일

## 🔗 관련 파일

| 파일 | 설명 |
|------|------|
| [websearch.md](./websearch.md) | agent-gateway MCP 상세 구현 가이드 |
| [installer.md](./installer.md) | AWS 인프라 배포 순서 |
| [runtime_agent/langgraph/mcp_config.py](./runtime_agent/langgraph/mcp_config.py) | Gateway URL 조회 로직 |
| [runtime_agent/langgraph/agentcore_sigv4_auth.py](./runtime_agent/langgraph/agentcore_sigv4_auth.py) | SigV4 인증 구현 |

## ✅ 사용 방법

### 1. Claude Code에서 agent-gateway 사용
- 프로젝트 `.claude/mcp.json`에서 `agent-gateway` MCP가 활성화됨
- MCP 도구로 웹 검색 기능 사용 가능

### 2. LangGraph Agent에서 사용
```python
# runtime_agent/langgraph/mcp_config.py에서 자동으로 로드
mcp_config = load_config("websearch")

# langgraph_agent.py에서 SigV4 인증 연결
server_params = load_multiple_mcp_server_parameters(mcp_config)

# MCPAdapter로 웹 검색 도구 등록
async with MCPAdapter({"mcpServers": server_params}):
    tools = await adapter.list_tools()
```

### 3. Streamlit UI에서 사용
```bash
streamlit run application/app.py
# → Sidebar MCP Config → websearch 체크
# → Agent/Agent (Chat) 모드에서 웹 검색 쿼리 입력
```

## 🚀 다음 단계

1. **Gateway 배포 확인**
   ```bash
   cd agentic-work
   python3 installer.py
   ```

2. **AWS 권한 확인**
   ```bash
   aws sts get-caller-identity
   # → Account 번호 확인
   # → IAM 사용자/역할이 bedrock-agentcore 권한 보유 확인
   ```

3. **MCP 연결 테스트**
   - Claude Code Streamlit UI에서 Agent 모드 실행
   - "최신 AI 뉴스를 검색해 주세요" 같은 쿼리로 테스트

## 📌 주의사항

- **Gateway URL**: 환경마다 다를 수 있으므로 `mcp_config.py`의 `get_agentcore_gateway_mcp_url()` 함수로 런타임에 조회
- **SigV4 서명**: httpx2 클라이언트가 자동으로 모든 요청에 서명 추가
- **Region 고정**: agent-gateway는 `us-west-2`에만 배포됨
- **공유 Gateway**: 같은 AWS 계정의 다른 프로젝트와 Gateway 공유 가능 (이름 기반)

## 📚 참고 자료

- [AWS Bedrock AgentCore Gateway 발표](https://aws.amazon.com/ko/blogs/aws/announcing-web-search-on-amazon-bedrock-agentcore-ground-your-ai-agents-in-current-accurate-web-knowledge/)
- [MCP 프로토콜 문서](https://modelcontextprotocol.io/)
- [LangChain MCP 통합](https://docs.langchain.com/oss/python/langchain/mcp)
