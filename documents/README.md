# Documents / 문서 동기화

Per-user project & drawing document staging (ESS subset) for agentic-work.

## Layout

```
.session_storage/{user}/documents/
  projects/
    docs/                originals (pdf, md, txt, …)
    markdown/            extracted {stem}.md
    json/                extracted {stem}.json
  project_list.json
  drawings/
    docs/
    markdown/
    json/
  drawings_list.json
  out/
    converted/           FMP intermediates (.pdf_pages)
    manifest.json
    .documents_sync_status.json
```

S3 (same split under the user id):

```
session-uploads/{user}/documents/projects/docs/{file}
session-uploads/{user}/documents/projects/markdown/{file}.md
session-uploads/{user}/documents/projects/json/{file}.json
```

(Drawings use `…/documents/drawings/{docs|markdown|json}/`.)

## Modules

| File | Role |
|------|------|
| `doc_list.py` | Registry for **projects** + **drawings** only |
| `pdf2text.py` | Shared PDF → text / Foundation Model Parser extractor |
| `sync_documents.py` | Sync CLI: PDF/docs → markdown under `markdown/` + `json/` |

## Usage

```bash
python documents/sync_documents.py --user alice
python documents/sync_documents.py --user alice --full --model "Claude 4.6 Sonnet"
```

Settings (per-user `settings.json`):

- `documents_foundation_model_parser_enabled` (default: `true`)
- `documents_parallel_processing_enabled` (default: `true`)

API prefix: `/api/documents` (Configure / Projects / Drawings / Sync).

## 한국어 요약

사용자별 **Projects**·**Drawings** PDF/문서를 업로드하고 Sync하면 마크다운으로 추출합니다.
원본은 `docs/`, 추출 결과는 `markdown/`·`json/`에 둡니다.
Regulations / Test Cases는 포함하지 않습니다.
