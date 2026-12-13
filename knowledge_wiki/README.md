# Knowledge Wiki Kit

파일을 올리면 `docs/`에 원본을 두고, OCR/텍스트 추출 후 `wiki/`에 markdown(+metadata)을 저장합니다.

Anthropic Managed Agents knowledge-wiki의 **“원본과 분리된 markdown 지식 저장소”** 아이디어와, aws-context Documents의 multimodal OCR 파이프라인을 합쳤습니다.  
extract→resolve→analyze→organize 증류와 MCP 조회도 이 패키지에 포함됩니다.

## 레이아웃

```text
{user}/documents/knowledge-wiki/       # 위키 페이지(_index.md, entities/ ...)가 바로 놓임
  sources/                             # Distill 입력 사본 (documents/markdown + documents/vault)
  _legacy/{docs,markdown,json}/        # /upload·/sync API 작업 파일 (위키 페이지 아님)
```

S3 키도 동일 prefix: `{user}/documents/knowledge-wiki/<위키 페이지>`

## 설치

1. 이 패키지 폴더(`knowledge_wiki/`)를 대상 저장소에 복사합니다.
2. **부모 디렉터리**를 `PYTHONPATH`에 넣거나, 앱 시작 시 `sys.path`에 추가합니다.
3. (선택) `requirements.txt` 의존성을 설치합니다. Foundation Model Parser에는 `pymupdf`와 host의 Bedrock/`langchain_aws`가 필요합니다.

```python
import sys
from pathlib import Path

# parents[N] = directory that contains knowledge_wiki/
REPO_OR_KIT_PARENT = Path(__file__).resolve().parents[N]
sys.path.insert(0, str(REPO_OR_KIT_PARENT))

from knowledge_wiki import configure
from knowledge_wiki.backend import CallableBackend
from knowledge_wiki.pdf2text import set_vision_chat_factory
from knowledge_wiki import service
```

## Host 연동

`CallableBackend`로 스토리지/설정을 주입한 뒤 `configure(...)`를 한 번 호출합니다.

필수 콜백:

| 콜백 | 역할 |
|------|------|
| `user_segment` | 사용자 경로 세그먼트 |
| `session_root` | `{SESSION}/{user}/` (그 아래 `knowledge-wiki/`) |
| `s3_bucket` / `s3_put` / `s3_delete` | 선택적 S3 미러 |
| `read_settings` / `write_settings` | FMP/parallel 플래그 |
| `content_type` | Content-Type |
| `markdown_viewer_html` | 뷰어 HTML (없으면 kit 기본 뷰어) |

Foundation Model Parser:

```python
set_vision_chat_factory(lambda model_name: your_chat_bedrock(...))
```

설정 키 (settings.json):

- `knowledge_wiki_foundation_model_parser_enabled` (기본 true)
- `knowledge_wiki_parallel_processing_enabled` (기본 true)

## API 표면 (`knowledge_wiki.service`)

- `get_config` / `put_config`
- `upload_document` / `start_sync` / `get_sync_status`
- `list_documents` / `delete_document`
- `resolve_source_path` / `resolve_markdown_path` / `markdown_viewer_html`

이 저장소의 FastAPI 래퍼는 `application/api/routes_knowledge_wiki.py` (`/api/knowledge-wiki/*`)입니다.

## Distill (extract → resolve → analyze → organize)

```python
from knowledge_wiki.distill import distill

result = distill(user_id, llm=my_bedrock_call)
```

프롬프트: `knowledge_wiki/prompts/`. 결과 그래프: `wiki/entities|relations|metrics|open_questions/`.

조회: `knowledge_wiki.wiki_query` (`tree` / `list` / `read` / `search` / `grep` / `graph`).

## MCP

프로젝트 루트 [`MCP/use-knowledge-wiki`](../MCP/use-knowledge-wiki) — Skills over MCP + MCP Apps (`ui://knowledge-wiki/viewer.html`).
