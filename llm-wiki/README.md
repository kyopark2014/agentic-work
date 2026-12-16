# llm-wiki

**llm-wiki**에서 가져온 **Wiki 그래프** 기능의 소스입니다. Documents OCR markdown(`{user}/documents/markdown/*.md`)과
Note Sync로 가져온 ob-note vault 미러(`{user}/documents/vault/**/*.md`)를 graphify로 추출해
지식 그래프(`graph.json`, `app-graph.html`)를 만들고 검색합니다. 상세 설명은 루트 [llm-wiki.md](../llm-wiki.md)를 보세요.

> `knowledge_wiki/`(증류형 markdown wiki) · `MCP/knowledge-wiki/`와는 **별개 기능**입니다.

| 파일 | 역할 |
|------|------|
| `routes_wiki.py` | `/api/wiki/*` FastAPI 라우터 |
| `wiki_jobs.py` | Sync 백그라운드 job(서브프로세스) · 상태 저장 |
| `sync_wiki.py` | detect → 시맨틱 → cluster → HTML 파이프라인 (Sync) |

- 폴더명에 하이픈이 있어 `application/llm_wiki_loader.py`가 `llm_wiki` 패키지로 로드합니다.
- `graph/lib/`, `graph/pdf2text.py`는 Conversation Map과 **공유**하므로 `graph/`에 남아 있습니다.
- 작업·출력 폴더는 `{user}/documents/llm-wiki/`입니다(입력은 `{user}/documents/markdown/` + Note Sync `{user}/documents/vault/`). API 경로(`/api/wiki/*`), MCP 이름(`llm-wiki`)은 Settings → MCP에서 켭니다.
