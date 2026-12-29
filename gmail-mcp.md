# Gmail MCP

agentic-work는 Google의 원격 Gmail MCP(`https://gmailmcp.googleapis.com/mcp/v1`)를 Streamable HTTP로 연결합니다. 구조는 [Google Drive MCP](./google-drive-mcp.md)와 동일합니다. 사용자별 Google OAuth access token을 웹 UI에서 받아 AgentCore Runtime invoke payload로 전달하고, Runtime이 요청마다 Bearer로 주입합니다.

공식 문서: [Configure the Gmail MCP server](https://developers.google.com/workspace/gmail/api/guides/configure-mcp-server)

## 설계 결정

| 항목 | 결정 | 이유 |
|------|------|------|
| 연결 방식 | Google 공식 원격 Gmail MCP | 서버를 직접 운영하지 않고, Drive MCP와 같은 토큰 전달 구조를 재사용 |
| 접근 범위 | **로그인한 본인의 메일함만** | Gmail 연결 시 토큰의 Google 계정 email이 로그인 id와 같아야 저장됨 (다르면 403) |
| 발신 정책 | **사용자 확인 없이 즉시 발신 가능** | 요청에 따른 정책. 시스템 프롬프트에서 별도 확인 단계를 요구하지 않음 |
| 토큰 갱신 | **서버 OAuth + refresh token 자동 갱신** | 브라우저 토큰은 1시간 뒤 만료되고 실행 중에는 갱신할 수 없어, 서버가 인가 코드 흐름으로 refresh token을 받아 보관하고 만료 10분 전부터 자동 갱신 |

### Google 통합 연결

Gmail, Google Calendar, Google Drive는 동의 한 번과 토큰 하나를 공유합니다.

- 어느 서비스에서 연결을 시작해도 세 서비스의 스코프를 모두 요청하고, 토큰을 `oauth_token_store`의 `google_workspace` 키 하나에 저장합니다.
- UI는 `/api/session/google-gmail/authorize`와 `/api/session/google-gmail/callback`을 사용합니다. `google-drive`, `google-calendar` 경로도 같은 통합 흐름으로 동작하므로 리디렉션 URI를 새로 등록할 필요가 없습니다.
- Google 동의 화면에서 일부 권한을 뺄 수 있습니다. 서비스는 자신의 스코프가 **모두** 허용됐을 때만 연결됨으로 처리합니다. 허용된 서비스가 하나도 없으면 저장하지 않습니다.
- **Google 연결 해제**는 세 서비스의 연결을 모두 지웁니다. Google 쪽 승인 기록은 남으며, `include_granted_scopes=true`이므로 다시 연결하면 이전에 승인한 권한이 함께 포함됩니다.
- 통합 전에 만든 서비스별 토큰(`google_gmail`, `google_calendar`, `google_drive`)은 해당 서비스에서 계속 쓰입니다. 새 통합 연결이 그 서비스를 포함하면 기존 토큰을 지웁니다.
- MCP 선택은 그대로입니다. 각 MCP는 채팅에서 켠 경우에만 도구로 등록됩니다.

### 본인 메일함만 접근되는 이유

1. 로그인이 Gmail 주소이므로 `user_id`는 곧 이메일 주소입니다.
2. `POST /api/session/google-gmail`은 전달된 access token을 `verify_google_access_token`으로 검증하고(우리 OAuth client 발급분만 허용), 토큰의 `email`이 `user_id`와 다르면 `403`으로 거절합니다.
3. Gmail MCP 자체가 토큰 소유자의 메일함에만 접근하므로, 다른 사용자의 메일함을 읽거나 보낼 수 없습니다.
4. 토큰은 사용자별로 저장되고(`oauth_token_store`, provider `google_workspace`), Gmail 스코프가 허용된 경우에만 invoke 때 해당 사용자의 토큰만 payload에 실립니다.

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

## 서버 OAuth와 토큰 갱신

브라우저(GSI) 토큰은 약 1시간 뒤 만료되고 서버가 갱신할 수 없습니다. 에이전트 실행이 만료 시각에 걸리면 `get_thread` 등 모든 호출이 401(`-32603`)로 실패합니다. 그래서 서버가 인가 코드 흐름(PKCE)을 직접 수행합니다.

```
UI "Google 연결"
  → GET  /api/session/google-gmail/authorize   (세 서비스 스코프 요청, state·PKCE 저장, access_type=offline, prompt=consent)
  → 팝업: Google 동의 → GET /api/session/google-gmail/callback?code&state
       ├─ 코드 교환 (client_secret 은 서버만 보유)
       ├─ id_token 의 email == 로그인 user_id ? 저장 : 거절
       └─ access_token + refresh_token 저장 (DynamoDB oauth-tokens)
  → invoke 시 get_access_token(): 만료 10분 전이면 refresh_token 으로 갱신
```

- client id/secret: Secrets Manager `agentic-work/google-oauth-client` (`client_id`, `client_secret`). ECS 태스크 역할에 `GetSecretValue` 권한이 필요합니다(`installer.py`에 포함). Runtime은 시크릿을 읽지 못하며 갱신된 access token만 payload로 받습니다.
- 갱신 여유 10분: 한 번의 실행이 길어도 시작 시점의 토큰이 도중에 만료되지 않도록 합니다.
- 서버가 시크릿을 읽지 못하면 `authorize`가 503을 반환하고 UI가 기존 브라우저 토큰 방식으로 자동 전환합니다(갱신 불가, 1시간 제한).
- 갱신 실패(`invalid_grant`: 사용자가 권한을 철회했거나 refresh token 만료)이면 저장된 토큰을 그대로 두고 재연결을 안내합니다.

Google Drive MCP도 같은 모듈을 사용합니다([google-drive-mcp.md](./google-drive-mcp.md)).

### 추가 설정 (Google Cloud)

OAuth 클라이언트(웹 애플리케이션) > **승인된 리디렉션 URI**에 아래를 추가합니다.

```
https://cowork.my-agentic-ai.click/api/session/google-gmail/callback
http://localhost:8501/api/session/google-gmail/callback     # 로컬 테스트용(선택)
```

Testing 상태의 앱은 refresh token이 **7일 뒤 만료**됩니다. 장기 사용하려면 앱을 Production으로 게시하거나(restricted 스코프는 검증 필요), Workspace 내부(Internal) 앱으로 두세요.

## 사용 방법

1. 웹 UI 로그인 후 Sidebar → **MCP** → `gmail` 체크
2. 처음이면 Gmail·Calendar·Drive 통합 동의 팝업이 뜹니다. 이미 Google을 연결했다면 생략됩니다. MCP 드로어의 **Google 연결**로도 가능합니다.
3. 팝업에서 **로그인한 계정과 같은 Google 계정**을 선택해야 합니다. 다른 계정이면 "로그인한 계정과 같은 Google 계정으로 연결하세요." 오류가 납니다.
4. MCP 패널에 **「Gmail MCP 연결됨」** 확인
5. 채팅에서 메일 검색·읽기·발신 등을 요청합니다. 설정 변경 후에는 **새 task**를 권장합니다.

예시 요청:

- "어제 받은 메일 중 청구서 관련 스레드를 찾아서 요약해줘"
- "kim@example.com 에게 내일 회의 일정 변경 안내 메일을 보내줘"
- "방금 온 메일에 감사 인사로 답장해줘"

### 연결이 필요하면 전송을 막고 연결 UI를 엽니다

`gmail`이 선택돼 있는데 연결이 없거나(미연결) 만료됐고 서버 갱신도 불가능하면, 메시지를 **보내지 않고** MCP 드로어를 자동으로 열어 "Google 연결" 버튼을 강조합니다. 입력한 글은 지워지지 않으므로 연결이 끝난 뒤 다시 보내면 됩니다.

- 판단 기준: `google_gmail_connected` / `google_gmail_fresh` / `google_gmail_refreshable`(서버 OAuth로 연결돼 자동 갱신되는 경우는 통과).
- 팝업은 브라우저 정책상 사용자 클릭 없이 열 수 없어서, 드로어를 열고 버튼을 강조하는 방식입니다.
- 이 확인은 브라우저의 마지막 config 기준입니다. 토큰은 있는데 MCP 서버 로드가 실패한 경우(예: Gmail MCP API 비활성화)는 연결 UI로 해결되지 않아 이 안내가 뜨지 않습니다. 그 경우는 CloudWatch `Failed to load MCP server 'gmail'`을 확인하세요.

서버 OAuth로 연결하면 토큰이 자동 갱신됩니다. 브라우저 토큰(약 1시간)이 만료되면 MCP 드로어에서 **다시 연결**하거나, `gmail`이 선택된 채팅 전송 시 브라우저가 silent refresh를 시도합니다.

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
| `application/google_oauth.py` (신규) | 서버 OAuth 공용 모듈: 인가 코드+PKCE, refresh token 갱신, 본인 계정 검증, client secret 로드 |
| `application/google_gmail_auth.py` | Gmail 프로바이더 설정(스코프, 선택 이름)과 공개 함수 |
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
| `application/web/src/googleAuth.ts` | 세 서비스 공용 연결/재연결 |
| `application/web/src/{api,types}.ts`, `App.tsx`, `components/{Sidebar,ChatInput,OAuthMcpFooter}.tsx` | 연결 UI, 연결이 필요하면 전송 차단 + 드로어 강조 |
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
| payload에 `gmail` 없음 / 토큰 빈 값 | MCP 미선택 또는 미연결 | `gmail` 체크 + Google 연결 |
| `Popup window closed` | OAuth 팝업 중단 | 다시 연결 후 동의 완료 |
| 일정 시간 후 도구 호출 실패(`-32603`, 401) | refresh token 없이 연결한 토큰이 1시간 뒤 만료 | **Google 다시 연결**(서버 OAuth). 리디렉션 URI 미등록이면 `redirect_uri_mismatch` |
| 연결 팝업이 `redirect_uri_mismatch` | OAuth 클라이언트에 콜백 URI 미등록 | 위 "추가 설정"의 URI 등록 |
| `invalid_grant` 로 갱신 실패 | 권한 철회 / Testing 7일 만료 | Google 다시 연결 |

로그 예:

```
WARNING gmail MCP skipped: google_gmail_access_token missing
WARNING gmail MCP selected but no Gmail token for alice@example.com
HTTP Request: POST https://gmailmcp.googleapis.com/mcp/v1 "HTTP/1.1 403 Forbidden"
ERROR Failed to load MCP server 'gmail': Server returned an error response
```

## 제한

- 서버 OAuth로 연결한 경우에만 자동 갱신됩니다. 기존 브라우저 토큰 연결(refresh token 없음)은 1시간 뒤 만료되므로 **한 번 다시 연결**해야 합니다.
- Testing 상태 앱의 refresh token은 7일 뒤 만료됩니다(위 참고).
- AgentCore Runtime은 앱 디스크의 토큰을 읽지 않으므로 매 invoke payload로 토큰을 전달합니다.
- Gmail MCP 로드 실패 후 동일 `runtimeSessionId`는 캐시된 도구 목록을 재사용할 수 있으므로, 설정 수정 후 **새 task**에서 확인하세요.
- 도구 이름은 공식 문서 기준입니다. 실제 `tools/list` 결과와 다르면 `chat.py`의 안내 문구를 맞추세요.

## 테스트

```bash
python3 -m pytest application/test_gmail_identity.py application/test_google_oauth.py -q   # 본인 계정만 연결, 갱신, 상태 재사용 방지
(cd application/web && npx tsc --noEmit -p .)               # 프런트엔드 타입 체크
```

실제 연결 확인은 배포 후 UI에서 `gmail`을 켜고 연결 → 새 task에서 "받은편지함 최근 메일 3개 보여줘"로 검증합니다.
