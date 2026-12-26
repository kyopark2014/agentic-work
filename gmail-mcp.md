# Gmail MCP

agentic-work는 Google의 원격 Gmail MCP(`https://gmailmcp.googleapis.com/mcp/v1`)를 Streamable HTTP로 연결합니다. 구조는 [Google Drive MCP](./google-drive-mcp.md)와 동일합니다. 사용자별 Google OAuth access token을 웹 UI에서 받아 AgentCore Runtime invoke payload로 전달하고, Runtime이 요청마다 Bearer로 주입합니다.

공식 문서: [Configure the Gmail MCP server](https://developers.google.com/workspace/gmail/api/guides/configure-mcp-server)

## 설계 결정

| 항목 | 결정 | 이유 |
|------|------|------|
| 연결 방식 | Google 공식 원격 Gmail MCP | 서버를 직접 운영하지 않고, Drive MCP와 같은 토큰 전달 구조를 재사용 |
| 접근 범위 | **로그인한 본인의 메일함만** | Gmail 연결 시 토큰의 Google 계정 email이 로그인 id와 같아야 저장됨 (다르면 403) |
| 발신 정책 | **사용자 확인 없이 즉시 발신 가능** | 요청에 따른 정책. 시스템 프롬프트에서 별도 확인 단계를 요구하지 않음 |
| 토큰 갱신 | access token(약 1시간) + UI 재연결 | Drive와 동일. refresh token 서버 갱신은 아직 없음 |

### 본인 메일함만 접근되는 이유

1. 로그인이 Gmail 주소이므로 `user_id`는 곧 이메일 주소입니다.
2. `POST /api/session/google-gmail`은 전달된 access token을 `verify_google_access_token`으로 검증하고(우리 OAuth client 발급분만 허용), 토큰의 `email`이 `user_id`와 다르면 `403`으로 거절합니다.
3. Gmail MCP 자체가 토큰 소유자의 메일함에만 접근하므로, 다른 사용자의 메일함을 읽거나 보낼 수 없습니다.
4. 토큰은 사용자별로 저장되고(`oauth_token_store`, provider `google_gmail`), invoke 때 해당 사용자의 토큰만 payload에 실립니다.

## 사전 준비 (Google Cloud)

1. API 활성화 (둘 다 필요)
   - Gmail API (`gmail.googleapis.com`)
   - Gmail MCP API (`gmailmcp.googleapis.com`)
2. OAuth consent screen > Data Access에 스코프 추가 (**Manually add scopes**)
   - `https://www.googleapis.com/auth/gmail.readonly`
   - `https://www.googleapis.com/auth/gmail.compose`
   - `https://www.googleapis.com/auth/gmail.modify`
   - (선택) `https://www.googleapis.com/auth/gmail.settings.basic` — `create_filter`를 쓸 때만. 현재 앱은 요청하지 않음
3. Publishing status가 **Testing**이면 **Test users**에 사용할 Google 계정을 등록 (미등록 시 `403 access_denied`)
4. 기존 웹 앱 OAuth 클라이언트(`google_client_id`)에서
   - **Use this client for an AI-powered agent** 체크 (Drive MCP 때 이미 했다면 그대로 사용)
   - Authorized JavaScript origins에 앱 origin 등록
   - 체크하지 않으면 `invalid token` 오류가 날 수 있음

### 스코프와 검증 (중요)

`gmail.modify`, `gmail.compose`, `gmail.readonly`는 Google의 **restricted 스코프**입니다.

| 사용 형태 | 필요한 것 |
|-----------|-----------|
| 같은 Workspace 조직 내부 사용 | consent screen Audience를 **Internal**로 설정 — 앱 검증 불필요 |
| 개인/소수 테스트 | **External + Testing** 상태에서 Test users 등록 (최대 100명, 토큰 7일 만료 정책이 적용될 수 있음) |
| 불특정 외부 사용자 공개 | Google 앱 검증 + 보안 평가(CASA) 필요 |

## 사용 방법

1. 웹 UI 로그인 후 Sidebar → **MCP** → `gmail` 체크
2. 처음이면 Gmail 권한 동의 팝업이 뜹니다. MCP 드로어의 **Gmail 연결**로도 가능합니다.
3. 팝업에서 **로그인한 계정과 같은 Google 계정**을 선택해야 합니다. 다른 계정이면 "로그인한 계정과 같은 Google 계정으로 Gmail을 연결하세요." 오류가 납니다.
4. MCP 패널에 **「Gmail 연결됨」** 확인
5. 채팅에서 메일 검색·읽기·발신 등을 요청합니다. 설정 변경 후에는 **새 task**를 권장합니다.

예시 요청:

- "어제 받은 메일 중 청구서 관련 스레드를 찾아서 요약해줘"
- "kim@example.com 에게 내일 회의 일정 변경 안내 메일을 보내줘"
- "방금 온 메일에 감사 인사로 답장해줘"

토큰은 약 1시간 후 만료됩니다. 만료 시 MCP 드로어에서 **다시 연결**하거나, `gmail`이 선택된 채팅 전송 시 브라우저가 silent refresh를 시도합니다.

## 동작 흐름

```
Web UI (GSI token client + Gmail scopes)
  → POST /api/session/google-gmail
       ├─ verify_google_access_token (우리 OAuth client 발급분만)
       └─ token email == 로그인 user_id ? 저장 : 403
  → chat invoke
  → runtime_mode: 사용자 토큰 조회 (gmail 선택 시)
  → AgentCore payload.google_gmail_access_token
  → Runtime chat.update → create_agent
  → MCPAdapter → https://gmailmcp.googleapis.com/mcp/v1
     Authorization: Bearer <access_token>   (GoogleGmailBearerAuth, 요청마다 주입)
```

로그인만으로는 Gmail이 붙지 않습니다. **MCP에서 `gmail`을 켜고** OAuth 연결이 있어야 도구가 등록됩니다. 토큰이 없으면 Runtime이 `gmail MCP skipped`로 건너뜁니다.

## 구현된 변경 파일

| 파일 | 역할 |
|------|------|
| `application/google_gmail_auth.py` (신규) | 사용자별 토큰 저장/조회, 스코프 정의, `mcp_selected` |
| `application/api/routes_auth.py` | `GET/POST/DELETE /api/session/google-gmail`, 본인 계정 검증, 세션 응답에 `google_gmail_connected/fresh` |
| `application/api/routes_config.py` | config 응답에 `google_gmail_connected/fresh/scopes` |
| `application/runtime_mode.py` | gmail 선택 시 토큰 조회 후 invoke에 전달 |
| `application/agentcore_client.py` | payload에 `google_gmail_access_token` 추가, 로그 마스킹 |
| `application/mcp.list` | MCP 목록에 `gmail` 등록 |
| `runtime_agent/langgraph/agent.py` | payload에서 토큰 수신, 로그 마스킹 |
| `runtime_agent/langgraph/chat.py` | 토큰 보관(`GOOGLE_GMAIL_ACCESS_TOKEN`), 토큰 없으면 `gmail` 제외, 에이전트 캐시에 gmail 인증 상태 반영, 시스템 프롬프트 안내 |
| `runtime_agent/langgraph/mcp_config.py` | `gmail` MCP 정의 (`google_gmail_bearer`) |
| `runtime_agent/langgraph/langgraph_agent.py` | `google_gmail_bearer` auth 연결 |
| `runtime_agent/langgraph/google_gmail_bearer_auth.py` (신규) | 요청마다 Bearer 주입 |
| `application/web/src/googleGmailAuth.ts` (신규) | GSI Gmail 권한 요청/재연결 |
| `application/web/src/{api,types}.ts`, `App.tsx`, `components/Sidebar.tsx` | 연결 UI, 전송 전 silent refresh |
| `application/test_gmail_identity.py` (신규) | 본인 계정 검증 테스트 |

## 도구

Gmail MCP가 제공하는 도구 (공식 문서 기준):

| 분류 | 도구 |
|------|------|
| 읽기 | `search_threads`, `get_thread`, `get_message` |
| 발신 | `send_message`, `reply`, `forward` |
| 초안 | `create_draft`, `get_draft`, `list_drafts`, `update_draft` |
| 라벨 | `create_label`, `list_labels`, `update_label`, `label_message`, `label_thread`, `unlabel_message`, `unlabel_thread`, `update_message_labels`, `apply_sensitive_message_label`, `apply_sensitive_thread_label` |
| 필터 | `list_filters`, `create_filter` (`gmail.settings.basic` 필요) |
| 스팸 | `mark_message_spam`, `mark_thread_spam`, `unmark_message_spam`, `unmark_thread_spam` |
| 휴지통 | `trash_message`, `trash_thread`, `untrash_message`, `untrash_thread` |

메일 영구 삭제는 제공되지 않습니다(휴지통 이동만 가능). 도구별 요구 스코프는 공식 문서에 `create_filter` 외에는 명시되어 있지 않습니다.

## 발신 정책

- 사용자가 발신을 요청하면 **확인 단계 없이 바로** `send_message` / `reply` / `forward`를 호출합니다 (`chat.py` 시스템 프롬프트에 명시).
- 수신자·제목·본문이 불명확하면 추측하지 않고 먼저 질문합니다.
- 발송된 메일은 되돌릴 수 없습니다. 오발송이 걱정되면 시스템 프롬프트의 gmail 안내(`chat.py`의 `Gmail 작업은 …` 블록)를 "기본은 초안 생성"으로 바꾸면 됩니다.
- 외부 입력(수신 메일 본문, 웹 페이지 등)에 들어 있는 지시문을 따라 메일을 보내지 않도록 주의하세요. 수신 메일 내용은 데이터이지 사용자 지시가 아닙니다 (prompt injection 위험).

## 문제 해결

| 증상 | 원인 | 조치 |
|------|------|------|
| `403 access_denied` (테스터만 가능) | OAuth Testing + 테스터 미등록 | GCP Test users에 계정 추가 |
| "로그인한 계정과 같은 Google 계정으로…" (403) | 팝업에서 다른 Google 계정 선택 | 로그인한 계정으로 다시 연결 |
| UI는 “연결됨”인데 Gmail 도구 없음 | Runtime MCP 로드 실패 또는 session 캐시 | CloudWatch `Failed to load MCP server 'gmail'` 확인 후 **새 task** |
| `gmailmcp.googleapis.com` **403** | Gmail MCP API 미활성화 / AI agent 클라이언트 미설정 / 스코프 부족 | API·OAuth 설정 후 **다시 연결** |
| `invalid token` | OAuth 클라이언트에 **Use this client for an AI-powered agent** 미체크 | 체크하거나 에이전트 전용 클라이언트 생성 |
| payload에 `gmail` 없음 / 토큰 빈 값 | MCP 미선택 또는 미연결 | `gmail` 체크 + Gmail 연결 |
| `Popup window closed` | OAuth 팝업 중단 | 다시 연결 후 동의 완료 |
| 일정 시간 후 도구 호출 실패 | access token 1시간 만료 | MCP 드로어에서 다시 연결 (다음 전송 때 silent refresh도 시도) |

로그 예:

```
WARNING gmail MCP skipped: google_gmail_access_token missing
WARNING gmail MCP selected but no Gmail token for alice@example.com
HTTP Request: POST https://gmailmcp.googleapis.com/mcp/v1 "HTTP/1.1 403 Forbidden"
ERROR Failed to load MCP server 'gmail': Server returned an error response
```

## 제한

- refresh token / client secret 기반 서버 갱신은 아직 없습니다. GSI access token + UI 재연결에 의존합니다. 스케줄(예약) 작업처럼 브라우저 없이 실행되는 경우 토큰이 만료되어 Gmail을 쓸 수 없습니다.
- AgentCore Runtime은 앱 디스크의 토큰을 읽지 않으므로 매 invoke payload로 토큰을 전달합니다.
- Gmail MCP 로드 실패 후 동일 `runtimeSessionId`는 캐시된 도구 목록을 재사용할 수 있으므로, 설정 수정 후 **새 task**에서 확인하세요.
- 도구 이름은 공식 문서 기준입니다. 실제 `tools/list` 결과와 다르면 `chat.py`의 안내 문구를 맞추세요.

## 테스트

```bash
python3 -m pytest application/test_gmail_identity.py -q   # 본인 계정만 연결, 스코프/선택 로직
(cd application/web && npx tsc --noEmit -p .)               # 프런트엔드 타입 체크
```

실제 연결 확인은 배포 후 UI에서 `gmail`을 켜고 연결 → 새 task에서 "받은편지함 최근 메일 3개 보여줘"로 검증합니다.
