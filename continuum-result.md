# AWS Continuum 보안 이슈 수정 결과

AWS Continuum의 `agentic-work` environment(us-west-2)에서 탐지된 CRITICAL 이슈의 수정 내역을 정리합니다.

- 기준 스캔: 2026-12-18 (environment `01a271d45365721c926588990da9a3aa`)
- 수정 작업일: 2026-12-20
- 상태: 코드 수정은 `origin/main`에 push 완료. **배포와 Continuum 재스캔은 아직 하지 않았습니다.** 따라서 콘솔에서는 아래 이슈가 여전히 CONFIRMED로 보입니다.

## 목차

1. [요약](#1-요약)
2. [수정 완료 항목](#2-수정-완료-항목)
3. [남은 CRITICAL 항목](#3-남은-critical-항목)
4. [배포 전 확인 사항](#4-배포-전-확인-사항)
5. [배포 후 조치(secret 교체)](#5-배포-후-조치secret-교체)
6. [알려진 한계](#6-알려진-한계)
7. [남은 HIGH/MEDIUM/LOW](#7-남은-highmediumlow)

---

## 1. 요약

| 구분 | 이슈 수(이슈 단위) | 비고 |
|---|---|---|
| CRITICAL 전체 | 18 | 같은 문제가 두 스캔에서 중복 탐지되어 finding 기준으로는 22건 |
| 수정 완료 | 17 | 아래 2장 |
| 남음 | 1 | 3장. 공유 마운트(그룹 D)만 남았고 설계 변경이 필요합니다 |

수정한 항목은 원인별로 10개 그룹, 17개 커밋입니다. 그룹 H, F, G, E는 설계 방향을 정한 뒤 진행했습니다.

| 그룹 | 내용 | 커밋 |
|---|---|---|
| P0-1 | SPA fallback 경로 순회 | `b0be2d5` |
| P0-2 | Host 헤더 위조 인증 우회 | `075f33f` |
| P0-3 | LLM gateway key 유출 | `90d0f86` |
| P0-4 | 문서 sync 경로 순회 | `4540796` |
| A | 도구가 `actor_id`/`user_id`를 신뢰 | `b7a4823` |
| B | ScheduleAgent HMAC 위조 | `e52976c`, `e91e2b6` |
| C | `files[]` 소유권 검증 누락 | `1dfa07c`, `3121b29` |
| H | `use_aws` MCP 무제한 boto3 | `6d59f24`, `0ffb2db` |
| F | CloudFront signed cookie가 배포 전체를 덮음 | `76c4b86` |
| G | AgentCore Memory 격리 | `c0d3ec1`, `881365d` |
| E | OAuth 토큰이 공유 마운트에 저장 | `0432141`, `b15d769`, `583f800` |

## 2. 수정 완료 항목

### P0-1. SPA fallback 경로 순회 (인증 불필요)

- 문제: `os.path.join(_WEB_DIST, full_path)`를 그대로 열어서, 인증 없이 `%2F` 절대경로나 `..`로 서버의 임의 파일(설정, 다른 사용자의 OAuth 토큰과 데이터)을 읽을 수 있었습니다.
- 수정: `realpath`로 해석한 뒤 `_WEB_DIST` 하위일 때만 파일을 반환하고, 아니면 `index.html`을 반환합니다. (`application/server.py`)
- 확인: 정상 파일 허용, `../`·절대경로·`a.js/../../x` 거부를 로직 단위로 시험했습니다.

### P0-2. Host 헤더 위조로 인증 우회 및 admin 획득

- 문제: 요청의 `Host`가 `localhost`이면 인증을 건너뛰고, `require_admin`도 같은 조건으로 통과했습니다. Host는 클라이언트가 정하는 값입니다.
- 수정 (`application/api/routes_auth.py`, `routes_admin.py`, `server.py`)
  - `local_auth_bypass_enabled()`는 `ALLOW_LOCAL_AUTH_BYPASS` 환경변수만 확인합니다.
  - ECS(`ECS_CONTAINER_METADATA_URI(_V4)`)에서 이 플래그가 켜져 있으면 앱 기동을 거부합니다.
  - `require_admin`에서 `or local_auth_bypass_enabled(...)`를 삭제했습니다.
- 동작 변화: 플래그 없이 `localhost`로만 접속하던 로컬 흐름은 더 이상 우회되지 않습니다. `./run_local.sh`는 플래그를 기본 설정하므로 영향이 없습니다.

### P0-3. `/api/config/llm-gateway/verify`로 gateway key 유출 (MEDIUM SSRF 포함)

- 문제: 로그인한 누구나 gateway URL을 임의 주소로 바꿔 저장된 key를 그곳으로 보낼 수 있었습니다.
- 수정 (`application/api/routes_config.py`)
  - `require_admin`으로 제한했습니다.
  - URL이 저장값과 다르면 key를 함께 입력해야 하며, 저장된 key는 다른 URL로 보내지 않습니다.
  - 변경되는 URL은 https만 허용하고, URL 내 인증 정보를 거부합니다. DNS로 풀어 사설·루프백·링크로컬(169.254.169.254 포함)·예약·멀티캐스트 주소를 거부합니다.
  - `LLM_GATEWAY_ALLOWED_HOSTS`(쉼표 구분, `.example.com` 서브도메인 지원)로 호스트 allowlist를 걸 수 있습니다.
  - 리다이렉트를 따라가지 않고, 예외 내용을 클라이언트에 노출하지 않으며, 설정 변경을 admin id와 함께 로그에 남깁니다.
  - 로컬 개발(`ALLOW_LOCAL_AUTH_BYPASS`)에서는 http와 사설 주소 검사를 건너뜁니다.

### P0-4. 문서 sync에서 `document_list.json` 경로 순회

- 문제: 사용자가 쓸 수 있는 레지스트리의 파일명을 그대로 열어서 `/proc/self/environ`(`SESSION_SIGNING_KEY` 포함) 같은 임의 파일을 읽을 수 있었습니다.
- 수정 (`application/services/documents_service.py`)
  - `safe_doc_name()`: 빈 값, `.`, `..`, `/`, `\`, NUL, basename과 다른 이름을 거부합니다.
  - `resolve_doc_source()`: `docs_dir.resolve()` 기준으로 풀고 심볼릭 링크와 `is_relative_to` 위반을 거부합니다.
  - `_pending_sync_filenames`, `_parse_and_finalize`, `enrich_document`에 적용했습니다.
- 확인: 레지스트리에 `/proc/self/environ`, `../../secret`을 넣었을 때 sync 대상에서 빠지고 처리가 차단됨을 시험했습니다.

### 그룹 A. 도구가 `actor_id`/`user_id`를 신뢰 (5건)

대상: llm-wiki(2), knowledge-wiki(2), aws-context KB ACL(1)

- 문제: LLM이 넘긴 `actor_id`/`user_id`를 데이터 소유자와 Bedrock KB ACL 주체로 사용했습니다. 프롬프트 인젝션 한 번으로 다른 사용자의 데이터를 읽고 쓸 수 있었습니다.
- 수정
  - `runtime_agent/langgraph/identity_tool_interceptor.py`(신규): `recall_wiki`, `save_to_wiki`, `wiki_*`의 `actor_id`와 `context_search`, `context_kb_retrieve`, `context_agentic_retrieve`의 `user_id`를 항상 세션 사용자로 덮어씁니다. 인증된 사용자가 없으면(`""`, `agent`, `default`) 거부합니다.
  - `chat.update()`가 payload의 `userId`를 sanitizer에 전달합니다.
  - 기존 `tool_interceptor.py`의 wrapper 버그를 수정했습니다. LangGraph `ToolNode`는 `{"name","args","type":"tool_call"}` 형태로 호출하는데, 기존 코드는 이를 인자 dict로 오인해 sanitizer가 한 번도 적용되지 않았습니다. 같은 이유로 Tavily sanitizer도 동작하지 않았습니다.
  - knowledge-wiki의 하드코딩된 기본 owner(`kyopark2014@gmail.com`)와 llm-wiki의 `LLM_WIKI_DEFAULT_ACTOR_ID` fallback을 제거했습니다.
  - aws-context의 전역 ACL 사용자(`CONTEXT_ACL_USER`, `context_acl_user` 등)는 `CONTEXT_ALLOW_DEFAULT_ACL_USER=1`일 때만 사용합니다.
- 확인: `ToolNode` 형태와 직접 호출 형태 모두에서 모델이 넘긴 타인의 id가 세션 사용자로 덮어써지는 것, 사용자가 `default`일 때 거부되는 것, 무관한 도구는 영향이 없는 것을 시험했습니다.

### 그룹 B. ScheduleAgent HMAC 위조 (2건)

- 문제: 공유 HMAC 키를 multi-tenant runtime role이 읽을 수 있었고, 서명 payload의 `uid`를 서명하는 쪽이 정했습니다. 에이전트가 `lib_schedule.py --user-id`로 임의 사용자의 스케줄을 읽고, 만들고, 삭제할 수 있었습니다.
- 수정 (커밋 `e52976c`: `schedule_auth.py`, `routes_schedules.py`, `agentcore_client.py`, `agent.py`, `lib_schedule.py`)
  - ECS가 `ScheduleUser v2` 토큰(세션 사용자와 task에 묶임, 2시간 유효)을 만들어 invoke payload로 전달합니다. 서명 키는 runtime이 읽을 수 없는 `session-signing-key`에서 파생합니다.
  - 스킬은 이 토큰만 사용하며, 토큰이 있으면 `--user-id`와 `USER_ID`를 무시합니다.
  - 공유 HMAC(v1)은 Lambda의 `/api/internal/schedules/{id}/run`에서 `schedule-runner` uid로만 통과합니다. 사용자 API에서는 거부합니다. 로컬 개발(`ALLOW_LOCAL_AUTH_BYPASS`)에서는 v1을 사용자 작업에도 허용합니다.
  - `POST /api/schedules`는 토큰의 task와 요청의 task가 다르면 403입니다.
- 수정 (커밋 `e91e2b6`: `runtime_agent/langgraph/installer.py`): runtime role의 허용 secret 목록에서 `schedule-agent-token`을 빼고 `DenySensitiveSecrets`에 추가했습니다.
- 확인: 공유 키로 위조한 v1(원래 공격)과 v2, 만료 토큰이 모두 401, Lambda 경로는 `schedule-runner`만 통과, 사용자 토큰으로 `/internal` 호출은 401임을 시험했습니다.

### 그룹 C. `files[]` 소유권 검증 누락 (2건)

- 문제: 채팅 요청의 `files[]`가 웹 계층과 runtime 어디서도 소유권 검증 없이 쓰여, 다른 사용자의 업로드 파일을 읽을 수 있었습니다.
- 수정
  - 커밋 `1dfa07c`: `application/file_ref_guard.py`(신규)와 `routes_chat.py`. 허용 형태는 `/mnt/workspace/{본인}/upload/<파일명>` 또는 `images|docs/{본인}/…` 하위 URL·키뿐입니다. 하나라도 위반하면 요청 전체를 400으로 거부합니다.
  - 커밋 `3121b29`: `runtime_agent/langgraph/file_ref_guard.py`(동일 내용)와 `chat.py`. `get_summary_of_uploaded_file`이 payload의 `user_id` 소유 파일만 읽습니다.
- 확인: 허용/거부 19개 케이스(한글 파일명, 쿼리스트링, `%20`, `%2e%2e`, 타 사용자 경로, 추가 하위 폴더 등)와 runtime 호출 4건을 시험했습니다.

### 그룹 H. `use_aws` MCP가 공유 role로 임의 boto3 호출 실행

- 문제: 모든 사용자가 `use-aws`를 켜면 공유 runtime role로 어떤 AWS API든 호출할 수 있었습니다. `MUTATIVE_OPERATIONS` 목록은 선언만 있고 어디에서도 적용되지 않았습니다.
- 수정 (커밋 `6d59f24`: `runtime_agent/langgraph/use_aws_policy.py` 신규, `mcp_server_use_aws.py`)
  - 읽기 전용 allowlist: `get_`, `list_`, `describe_`, `batch_get_`, `lookup_`, `search_`와 `query`, `scan`, `filter_log_events`, `head_*`만 허용합니다.
  - 서비스 deny-list: `iam`, `sts`, `secretsmanager`, `kms`, `ssm`, `organizations`, `sso*`, `identitystore`, `cognito-*`, `bedrock-agentcore`, `bedrock-agentcore-control`, `acm-pca`.
  - 읽기여도 비밀을 돌려주는 `get_secret_value`, `get_parameter*`, `get_authorization_token`, `get_session_token` 등은 거부합니다.
  - 모델이 지정하는 `profile_name`은 무시합니다.
- 수정 (커밋 `0ffb2db`: `application/admin_only_mcp.py` 신규, `chat_stream_service.py`, `routes_config.py`)
  - 비admin 사용자에게는 UI의 MCP 목록에서 `use-aws`를 숨기고, runtime을 호출하기 전에도 서버에서 제거합니다. 저장된 task 설정이나 조작된 요청으로 켤 수 없습니다.
  - 로컬 개발(`ALLOW_LOCAL_AUTH_BYPASS`)은 admin처럼 동작합니다.
- 확인: 서비스·operation 16개 케이스(허용 4, 거부 12, 대소문자 우회 포함)와 admin/비admin/로컬 3가지 경로를 시험했습니다.

### 그룹 F. CloudFront signed cookie가 배포 전체를 덮음

- 문제: 정책 `Resource`가 `{sharing}/*` 하나여서, 어떤 사용자의 쿠키로도 모든 사용자의 `/images`, `/docs`, `/artifacts`를 읽을 수 있었습니다. 수명도 세션 최대치(기본 30일)였습니다.
- 수정 (커밋 `76c4b86`: `application/cloudfront_cookies.py`, `routes_auth.py`)
  - 사용자별 custom policy: `images/{user}/*`, `docs/{user}/*`, `artifacts/{user}/*`, `{user}/artifacts/*` 네 경로만 허용합니다. 한 policy에 Statement를 여러 개 넣었습니다.
  - 사용자 id가 없거나 `*`, `?`, 구분자가 들어 있으면 쿠키를 발급하지 않습니다(fail closed). `../x`는 `__x`로 치환되어 범위가 넓어지지 않습니다.
  - 수명을 최대 12시간으로 제한했습니다. 세션 확인(`GET /api/session`)마다 재발급하므로 활성 사용자는 끊기지 않습니다.
- 확인: 정책에 포함되는 Resource 4개, 수명 12시간, 잘못된 id에서 쿠키 미발급을 시험했습니다. 실제 RSA 서명은 이 환경의 `cryptography` 문제로 시험하지 못했습니다.

### 그룹 G. AgentCore Memory 격리

- 문제: runtime role이 `memory/*` 전체에 `ListActors`, `ListSessions`, `DeleteEvent`, `UpdateMemory`를 가졌습니다. `recall_memory get`은 record id만으로 어떤 기록이든 반환했습니다. 또한 namespace 소유권 검사는 actor id가 경로 어디에든 있으면 통과시켜 `/users/bob/sessions/alice`가 alice 소유로 판정됐습니다.
- 수정 (커밋 `c0d3ec1`: `runtime_agent/langgraph/installer.py`): 위 4개 동작(데이터 평면과 control 평면의 `UpdateMemory` 포함)을 runtime role에서 제거했습니다. 정상 흐름이 쓰는 `CreateEvent`, `GetEvent`, `ListEvents`, `RetrieveMemoryRecords`, `ListMemoryRecords`, `GetMemoryRecord`, `GetMemory`, `ListMemories`는 남겼습니다.
- 수정 (커밋 `881365d`: `runtime_agent/langgraph/mcp_memory.py`)
  - `recall_memory get`은 가져온 record의 namespace가 모두 `/users/{actor}` 아래일 때만 반환합니다. 아니면 "Memory record not found."로 응답합니다.
  - namespace 소유권은 경로 접두사(`/users/{actor}` 또는 `/users/{actor}/…`)만으로 판단합니다.
- 확인: namespace 13개 케이스(타 사용자, actor 이름이 경로 뒤쪽에 있는 우회, 접두사만 같은 `alice-evil`, 빈 값)를 시험했습니다.

### 그룹 E. OAuth 토큰이 공유 마운트에 저장

- 문제: Notion/Drive/Canva 토큰이 `{SESSION_STORAGE_DIR}/{user}/…_oauth.json`에 평문으로 있어, 같은 마운트를 쓰는 다른 사용자의 에이전트가 읽고 쓸 수 있었습니다. OAuth 진행 상태(`pending_*.json`)도 같은 곳에 있었습니다.
- 수정 (커밋 `0432141`: `application/oauth_token_store.py` 신규, `mcp_oauth.py`, `google_drive_auth.py`)
  - 토큰과 PKCE pending state를 DynamoDB 테이블 `{project}-oauth-tokens`(키 `user_id` + `provider`)에 저장합니다. pending state는 읽는 즉시 삭제하는 단일 사용 방식입니다. 로컬 개발은 기존 DynamoDB Local 경로를 따르며 테이블이 자동 생성됩니다.
  - 기존 파일은 첫 읽기에서 테이블로 옮기고 삭제합니다. 테이블 쓰기가 성공한 뒤에만 파일을 지웁니다.
  - `pending#` 접두사를 pending 전용으로 예약해, 사용자 id로 pending 레코드를 읽을 수 없습니다.
- 수정 (커밋 `b15d769`: `installer.py`, `uninstaller.py`): 테이블 생성과 ECS task role 권한, 삭제를 task-store 테이블 목록에 포함했습니다.
- 수정 (커밋 `583f800`: `runtime_agent/langgraph/installer.py`): runtime role에 해당 테이블 전체에 대한 명시적 Deny를 추가했습니다. storage policy 크기는 4476바이트로 IAM 한도(6144) 안입니다.
- 확인: 가짜 테이블로 파일 마이그레이션(파일 삭제 확인), 저장, 삭제, 사용자 간 분리, Notion `McpOAuth` 경로, pending 단일 사용, provider 불일치 시 조회 실패를 시험했습니다.

## 3. 남은 CRITICAL 항목

이슈 단위로 1건(finding 2건)입니다. 코드 한두 군데가 아니라 저장소 구조를 바꿔야 합니다.

| 그룹 | 건수 | 내용 | 수정 방향 |
|---|---|---|---|
| D. 공유 bucket 마운트 | 1 (finding 2) | bash, execute_code, read_file이 bucket 루트 `/mnt/workspace`를 공유해 모든 사용자의 workspace와 체크포인트를 읽고 씁니다. | 사용자별 S3 Files access point(`rootDirectory=/{user}`)를 세션마다 마운트하거나 per-user 샌드박스에서 실행합니다. |

E를 해결해서 이 마운트에서 OAuth 토큰은 사라졌습니다. 그러나 다른 사용자의 업로드 파일, 체크포인트, 에이전트 작업 파일은 여전히 읽을 수 있습니다. `allow_list.py`(HIGH)도 같은 마운트에 있어 함께 설계해야 합니다.

## 4. 배포 전 확인 사항

1. ECS task definition에 `ALLOW_LOCAL_AUTH_BYPASS`가 없어야 합니다. 있으면 새 코드가 기동을 거부해 배포가 실패합니다.
2. 운영 환경에는 `LLM_GATEWAY_ALLOWED_HOSTS`를 설정하는 것을 권합니다.
3. 로컬 aws-context 단일 사용자 테스트에는 `CONTEXT_ALLOW_DEFAULT_ACL_USER=1`이 필요합니다.
4. 배포 순서(그룹 B 때문에 중요합니다)
   1. ECS 앱을 먼저 배포합니다. invoke payload에 토큰이 들어가기 시작합니다.
   2. runtime 이미지를 갱신합니다. `agent.py`와 스킬 변경이 반영됩니다.
   3. 마지막에 runtime role의 IAM 정책을 적용합니다. 순서가 바뀌면 기존 스킬이 토큰을 얻지 못해 스케줄 기능이 멈춥니다.
5. `file_ref_guard.py`가 `application/`과 `runtime_agent/langgraph/`에 있으므로 두 쪽 모두 배포해야 양쪽 검증이 적용됩니다.
6. (그룹 E) installer를 다시 실행해 `{project}-oauth-tokens` 테이블과 ECS task role 권한을 만들어야 합니다. 테이블이 없으면 토큰 읽기가 실패해 Notion/Drive가 "미연결"로 보이며, 사용자는 재연결하면 됩니다. 배포 순서는 ECS 앱 → 첫 읽기에서 마이그레이션 → runtime role 갱신입니다.
7. (그룹 G) runtime role을 갱신하면 `ListActors`, `ListSessions`, `DeleteEvent`, `UpdateMemory`가 사라집니다. `agentcore_memory.py`가 필요 시 메모리 생성과 전략 추가를 호출하므로, 최초 설정은 installer 권한으로 한 번 해 두어야 합니다.
8. (그룹 F) 쿠키 수명이 12시간으로 줄어듭니다. 배포 후 이미지와 artifact 표시를 확인하세요. 공용으로 읽히던 경로가 있었다면 이제 막힙니다.
9. (그룹 H) 비admin 사용자의 `use-aws` 사용이 막힙니다. `admin_emails` 설정에 운영자 계정이 들어 있는지 확인하세요.
10. DynamoDB TTL을 `{project}-oauth-tokens`의 `expires_at` 속성에 켜면 끝나지 않은 OAuth 진행 상태가 자동 정리됩니다.

## 5. 배포 후 조치(secret 교체)

수정 전에 노출됐을 가능성이 있는 값입니다. 교체하지 않았습니다.

| Secret | 노출 가능 경로 |
|---|---|
| `SESSION_SIGNING_KEY` | P0-1, P0-4(`/proc/self/environ` 읽기). 교체하면 기존 세션이 모두 무효화됩니다. |
| gateway key, LiteLLM master key | P0-3 |
| ALB origin header secret | P0-2 |
| `{project}/schedule-agent-token` | 그룹 B. ECS secret과 Lambda 환경값도 함께 갱신해야 합니다. |
| Notion/Drive/Canva OAuth 토큰 | 그룹 E 이전에는 공유 마운트의 평문 파일이었습니다. 마이그레이션 전에 노출됐을 수 있으니 **모두 revoke 후 재연결**하세요. |

## 6. 알려진 한계

- 공유 마운트(그룹 D)가 남아 있어서, 에이전트가 `bash`나 `read_file`로 다른 사용자의 마운트 경로를 직접 읽는 문제는 그룹 C 수정으로 막히지 않습니다. 그룹 E로 OAuth 토큰은 이 경로에서 사라졌습니다.
- 사용자 식별자가 이메일의 local-part만 쓰므로(`alice@x.com`과 `alice@y.com`이 같은 `alice`), 그룹 C의 검증도 이 두 사용자를 구분하지 못합니다. 별도 HIGH 이슈입니다.
- 그룹 A의 방어는 runtime의 LangGraph 경로에 적용됩니다. MCP 서버가 인증된 JWT나 서명 헤더로 신원을 받는 근본 해결은 아직입니다.
- 그룹 B의 사용자 토큰은 에이전트 환경변수에 들어가므로 같은 세션에서 코드를 실행하는 사용자는 읽을 수 있습니다. 해당 사용자의 권한과 task 안으로 한정되고 2시간 후 만료됩니다.
- (그룹 E) 토큰은 DynamoDB에 평문으로 저장되며 KMS 암호화는 하지 않았습니다. runtime role은 접근할 수 없지만, ECS task role과 테이블 접근 권한이 있는 주체는 읽을 수 있습니다. 후속으로 KMS 암호화를 권합니다.
- (그룹 G) 공유 runtime role이 `memory/*`의 다른 사용자 namespace를 IAM 수준에서 읽는 것은 여전합니다. 사용자별 STS와 session tag로 `bedrock-agentcore:namespace` 조건을 거는 근본 해결은 하지 않았습니다. 에이전트의 직접 boto3 호출은 `use_aws`에서 `bedrock-agentcore`를 deny해 막았습니다.
- (그룹 H) 읽기 전용이어도 `s3.get_object`, `dynamodb.scan` 등으로 runtime role이 닿는 데이터는 읽을 수 있습니다. admin 전용이라 위험이 줄었지만 사용자별 자격증명은 아닙니다.
- (그룹 F) 사용자 구분은 이메일 local-part 기준이므로, 같은 local-part의 다른 도메인 사용자는 서로의 경로를 읽을 수 있습니다(별도 HIGH 이슈).
- gateway URL 검증은 검증 시점의 DNS만 확인합니다. DNS rebinding은 막지 못하므로 `LLM_GATEWAY_ALLOWED_HOSTS` 설정을 권합니다.
- 모든 수정은 문법 검사와 단위 수준 시험까지 했습니다. 앱을 기동하거나 AgentCore에 배포해 end-to-end로 확인하지는 않았습니다.
- 예약 실행 경로에서 에이전트를 호출하는 곳(`schedule_service` 등)이 `build_payload`를 거치는지 확인하지 못했습니다. 직접 payload를 만든다면 예약 작업 안에서는 스케줄 토큰이 비어 있을 수 있습니다.

## 7. 남은 HIGH/MEDIUM/LOW

12/18 스캔 기준으로 HIGH 10건, MEDIUM 19건(SSRF 1건 해결), LOW 3건이 남아 있습니다. 주요 묶음은 다음과 같습니다.

- 사용자 식별자 충돌(email local-part): `application/utils.py`, `runtime_agent/langgraph/utils.py`, `mcp_oauth.py`, `documents_kb.py`
- Stored XSS: `viewer_html.py`, graph legend `innerHTML`, RAG 업로드의 `.html`/`.js` 서빙, Knowledge Wiki·Documents markdown viewer, 그래프 iframe sandbox
- `allow_list.py`가 에이전트가 쓸 수 있는 bucket 루트에 저장됨
- ReDoS(`wiki_query.py`), 업로드 본문 메모리 적재, PDF 래스터화 무제한, graph query 무제한 탐색
- symlink 쓰기·읽기(`documents_service.py`, `graph_query.py`), `s3_sync.py` 절대경로 쓰기
- Notion OAuth 콜백 account-linking, `McpAppFrame.tsx`의 `postMessage` 검증

재스캔은 비용(12/14 스캔 288 USD)을 고려해 위 항목을 더 처리한 뒤 한 번만 실행하는 것을 권합니다.
