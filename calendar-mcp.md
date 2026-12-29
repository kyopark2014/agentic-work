# Google Calendar MCP

MCP 이름은 `gcalendar`입니다(Gmail은 `gmail`, Drive는 `gdrive`). 기존 이름 `calendar`/`drive`는 별칭으로 계속 인식하지만, UI 목록은 새 이름만 표시하므로 저장된 task는 다시 체크해야 합니다.

agentic-work는 Google의 원격 Calendar MCP(`https://calendarmcp.googleapis.com/mcp/v1`)를 Streamable HTTP로 연결합니다. 구조는 [Gmail MCP](./gmail-mcp.md), [Google Drive MCP](./google-drive-mcp.md)와 같습니다. 서버가 Google OAuth(인가 코드 + PKCE)로 refresh token을 받아 보관하고, 갱신된 access token을 AgentCore Runtime invoke payload로 전달하면 Runtime이 요청마다 Bearer로 주입합니다. Gmail·Calendar·Drive는 **Google 연결 하나**를 공유합니다. 자세한 내용은 [Google 통합 연결](./gmail-mcp.md#google-통합-연결)을 참고하세요.

공식 문서: [Configure the Calendar MCP server](https://developers.google.com/workspace/calendar/api/guides/configure-mcp-server)

## 설계 결정

| 항목 | 결정 | 이유 |
|------|------|------|
| 연결 방식 | Google 공식 원격 Calendar MCP | 서버를 직접 운영하지 않고 Gmail/Drive와 같은 토큰 전달 구조를 재사용 |
| 접근 범위 | **로그인한 본인의 캘린더만** | 연결 시 토큰의 Google 계정 email이 로그인 id와 같아야 저장됨(다르면 거절) |
| 쓰기 정책 | 일정 생성·수정·응답은 **사용자 확인 없이 허용**, **삭제만 화면 승인 후 실행** | 요청에 따른 정책. 시스템 프롬프트에서 별도 확인 단계를 요구하지 않음 |
| 토큰 갱신 | 서버 OAuth + refresh token 자동 갱신 | 만료 10분 전부터 갱신. 서버가 secret을 못 읽으면 브라우저 토큰(약 1시간)으로 전환 |
| 코드 구조 | 인증은 Gmail·Drive와 통합, Runtime 쪽은 서비스별 유지 | 동의와 토큰 저장은 한 곳에서 처리 |

## 사전 준비 (Google Cloud)

1. API 활성화 (둘 다 필요)
   - Google Calendar API (`calendar-json.googleapis.com`)
   - Calendar MCP API (`calendarmcp.googleapis.com`)
   - **API가 꺼져 있으면** `tools/list`가 HTTP 403(정상 도구 목록 본문 포함)으로 응답하고, Runtime은 `Failed to load MCP server 'gcalendar'`로 서버를 통째로 제외합니다. Gmail에서 같은 일이 있었으니 배포 전에 먼저 켜세요.
2. OAuth 동의 화면 > 데이터 액세스에 스코프 추가
   - `https://www.googleapis.com/auth/calendar.calendarlist.readonly`
   - `https://www.googleapis.com/auth/calendar.events.freebusy`
   - `https://www.googleapis.com/auth/calendar.events.readonly`
   - `https://www.googleapis.com/auth/calendar.events`
3. Publishing status가 **Testing**이면 **Test users**에 계정 등록 (Testing 상태의 refresh token은 7일 뒤 만료)
4. OAuth 클라이언트(`google_client_id`)
   - **Use this client for an AI-powered agent** 체크 (Gmail/Drive 때 했다면 그대로 사용)
   - **승인된 리디렉션 URI**에 아래 추가 (서버 OAuth 콜백)

```
https://cowork.my-agentic-ai.click/api/session/google-gmail/callback     # 통합 연결용 (Gmail과 동일)
http://localhost:8501/api/session/google-gmail/callback     # 로컬 테스트용(선택)
```

## 사용 방법

1. 웹 UI 로그인 후 Sidebar → **MCP** → `gcalendar` 체크
2. 처음이면 Gmail·Calendar·Drive 통합 동의 팝업이 뜹니다. 이미 Google을 연결했다면 생략됩니다. MCP 드로어의 **Google 연결**로도 가능합니다.
3. 팝업에서 **로그인한 계정과 같은 Google 계정**을 선택해야 합니다. 다르면 "로그인한 계정과 같은 Google 계정으로 연결하세요."로 거절됩니다.
4. 채팅에서 일정 조회·생성 등을 요청합니다. 설정 변경 후에는 **새 task**를 권장합니다.

`gcalendar`가 선택돼 있는데 연결이 없거나 만료됐고 서버 갱신도 불가능하면, 메시지를 보내지 않고 MCP 드로어를 열어 "Google 연결" 버튼을 강조합니다. 입력한 글은 유지됩니다.

예시 요청:

- "이번 주 내 일정 알려줘"
- "내일 오후 3시에 팀 회의를 1시간으로 잡아줘"
- "금요일 점심 약속 삭제해줘" (승인 카드가 뜹니다)
- "kim@example.com 과 다음 주 비는 시간 찾아줘"

## 동작 흐름

```
UI "Google 연결"
  → GET  /api/session/google-gmail/authorize   (세 서비스 스코프 요청, state·PKCE 저장, access_type=offline, prompt=consent)
  → 팝업: Google 동의 → GET /api/session/google-gmail/callback?code&state
       ├─ 코드 교환 (client_secret 은 서버만 보유)
       ├─ id_token 의 email == 로그인 user_id ? 저장 : 거절
       └─ access_token + refresh_token 저장 (DynamoDB oauth-tokens, provider google_workspace)
  → chat invoke
  → runtime_mode: get_access_token() (만료 10분 전이면 refresh token 으로 갱신)
  → AgentCore payload.google_calendar_access_token
  → Runtime chat.update → create_agent
  → MCPAdapter → https://calendarmcp.googleapis.com/mcp/v1
     Authorization: Bearer <access_token>   (GoogleCalendarBearerAuth, 요청마다 주입)
```

로그인만으로는 Calendar가 붙지 않습니다. **MCP에서 `gcalendar`를 켜고** OAuth 연결이 있어야 도구가 등록됩니다. 토큰이 없으면 Runtime이 `ggcalendar MCP skipped`로 건너뜁니다.

## 구현된 변경 파일

| 파일 | 역할 |
|------|------|
| `application/google_calendar_auth.py` (신규) | Calendar 프로바이더 설정(스코프, 선택 이름)과 공개 함수 |
| `application/google_oauth.py` | 서버 OAuth 공용 모듈(인가 코드+PKCE, refresh, 본인 계정 검증) |
| `application/api/routes_auth.py` | `GET/POST/DELETE /api/session/google-calendar`, `/authorize`, `/callback`, 본인 계정 검증 |
| `application/api/routes_config.py` | config 응답에 `google_calendar_connected/fresh/scopes/refreshable` |
| `application/runtime_mode.py`, `agentcore_client.py` | 토큰 조회 후 payload에 `google_calendar_access_token` 전달, 로그 마스킹 |
| `application/mcp.list`, `runtime_agent/langgraph/mcp.list` | `gcalendar` 등록 |
| `runtime_agent/langgraph/agent.py`, `chat.py` | 토큰 수신(`GOOGLE_CALENDAR_ACCESS_TOKEN`), 토큰 없으면 제외, 에이전트 캐시에 인증 상태 반영, 시스템 프롬프트 |
| `runtime_agent/langgraph/mcp_config.py`, `langgraph_agent.py` | `gcalendar` MCP 정의, `google_calendar_bearer` 인증 연결 |
| `runtime_agent/langgraph/google_calendar_bearer_auth.py` (신규) | 요청마다 Bearer 주입 |
| `application/web/src/googleAuth.ts` | 서버 OAuth 우선, 실패 시 GSI 토큰 |
| `application/web/src/{api,types}.ts`, `App.tsx`, `components/Sidebar.tsx` | 연결 UI, 전송 전 연결 확인 |
| `application/test_calendar_identity.py` (신규) | 본인 계정만 연결, 스코프/선택, 공유 토큰 |

## 도구

| 분류 | 도구 |
|------|------|
| 조회 | `list_calendars`, `list_events`, `search_events`, `get_event` |
| 일정 변경 | `create_event`, `update_event`, `delete_event`(승인 필요), `respond_to_event` |
| 일정 조율 | `suggest_time` |

도구별 요구 스코프는 공식 문서에 명시되어 있지 않습니다.

**엔드포인트: `/mcp/v1`.** 일부 도구는 실행 전에 사용자 확인(MCP elicitation)을 요청합니다. `MCPAdapter`는 이를 LangGraph `interrupt()`로 바꾸는데, 이전에는 이를 이어받는 코드가 없어서 일정 수락이 빈 응답("답변을 찾지 못하였습니다.")으로 끝났습니다. 지금은 아래처럼 처리합니다.

| 요청 도구 | 처리 |
|-----------|------|
| `delete_event` | 실행을 멈추고 **화면에 승인 카드**를 표시합니다. **승인**하면 삭제하고, **취소**하면 삭제하지 않고 마칩니다. |
| 그 외(`respond_to_event` 등) | Runtime이 자동 승인합니다("확인 없이 허용" 정책). |

흐름: Runtime이 interrupt 체크포인트를 저장하고 `{"elicitation": …}` 이벤트를 보냅니다 → ECS가 SSE `elicitation` 이벤트로 전달하고 메시지에 저장합니다(새로고침해도 카드가 남음) → 사용자가 버튼을 누르면 `POST /api/tasks/{id}/chat`에 `elicitation_response: {action}`을 보내 같은 세션에서 `Command(resume=…)`로 재개합니다. 코드: `runtime_agent/langgraph/elicitation_flow.py`, `agent.py`, `application/web/src/components/ElicitationCard.tsx`.

참고: `/mcp/v1self`는 elicitation이 없지만 `delete_event`가 제공되지 않습니다(8개 도구).

## 쓰기 정책과 주의

- 사용자가 요청하면 **확인 없이 바로** 일정을 만들고, 수정하고, 초대에 응답합니다(`chat.py` 시스템 프롬프트에 명시). 삭제는 승인 카드를 거칩니다.
- 날짜·시간·시간대가 불명확하면 추측하지 않고 먼저 질문합니다.
- **수정은 되돌리기 어렵습니다.** 오동작이 걱정되면 시스템 프롬프트의 calendar 안내(`chat.py`의 `Google Calendar 작업은 …` 블록)에 "수정은 확인 후 실행"을 추가하세요.
- **프롬프트 인젝션**: 일정 제목·설명·초대 메일에는 외부인이 쓴 문구가 들어올 수 있습니다. 그 안의 지시문을 따르지 않도록 프롬프트에 명시했지만, 쓰기가 모두 허용된 상태라 위험이 큽니다. 공식 문서도 Model Armor 같은 선별을 권장합니다.
- 초대(참석자 지정)는 상대에게 메일이 나갑니다. 잘못 만든 일정을 지워도 이미 간 초대는 회수되지 않을 수 있습니다.

## 문제 해결

| 증상 | 원인 | 조치 |
|------|------|------|
| `calendarmcp.googleapis.com` 403 / `Failed to load MCP server 'gcalendar'` | Calendar MCP API 미활성화(본문에 `has not been used in project … or it is disabled`) | 콘솔에서 두 API 활성화. 같은 microVM은 실패한 빌드를 60초 뒤부터 다시 시도 |
| 연결 팝업 `redirect_uri_mismatch` | OAuth 클라이언트에 콜백 URI 미등록 | 위 "사전 준비"의 URI 등록 |
| "로그인한 계정과 같은 Google 계정으로…" | 팝업에서 다른 계정 선택 | 로그인한 계정으로 다시 연결 |
| 도구 호출이 401로 실패 | refresh token 없이 연결한 토큰이 1시간 뒤 만료 | Google 다시 연결(서버 OAuth) |
| `invalid_grant`로 갱신 실패 | 권한 철회 / Testing 7일 만료 | Google 다시 연결 |
| UI는 연결됨인데 Calendar 도구 없음 | Runtime MCP 로드 실패 | CloudWatch `Failed to load MCP server 'gcalendar'` 확인 후 새 task |

로그 예:

```
WARNING gcalendar MCP skipped: google_calendar_access_token missing
WARNING calendar MCP selected but no Calendar token for alice@example.com
HTTP Request: POST https://calendarmcp.googleapis.com/mcp/v1 "HTTP/1.1 403 Forbidden"
```

## 제한

- 서버 OAuth로 연결한 경우에만 자동 갱신됩니다. refresh token이 없는 연결은 약 1시간 뒤 만료됩니다.
- Runtime 쪽 토큰 변수와 Bearer 클래스는 서비스마다 따로 있습니다. 새 Google MCP를 통합 연결에 넣으려면 `google_oauth.py`의 `SERVICE_SCOPES`/`SHARED_SCOPES`와 `googleAuth.ts`에 추가하세요. 기존 사용자는 새 서비스에 대해 한 번 더 동의해야 합니다.
- 도구 이름과 스코프는 공식 문서와 `tools/list` 응답을 기준으로 했습니다. 실제 연결 후 동작은 아직 확인하지 않았습니다.

## 테스트

```bash
python3 -m pytest application/test_calendar_identity.py application/test_google_oauth.py -q
(cd application/web && npx tsc --noEmit -p .)
```

실제 연결 확인은 배포 후 UI에서 `gcalendar`를 켜고 연결 → 새 task에서 "이번 주 내 일정 알려줘"로 검증합니다.
