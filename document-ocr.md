# Document OCR (Settings → Documents)

한국어 인식 성능을 향상시키기 위해 Multimodal OCR로 문서를 markdown으로 관리합니다. Documents UX·레이아웃은 **aws-context**와 동일합니다.

Settings → **Documents**에서 파일을 등록하면 Sync가 markdown 추출을 실행하고, Knowledge Base(ACL) 인제스트를 시작합니다.

---

## 전체 흐름

```
Documents 목록 → 등록(Configure)
  → multipart POST /api/documents/upload
  → {user}/documents/docs/ (+ S3)
  → Sync (in-process thread)
  → PDF/문서 → markdown + .metadata.json (original_url=s3://…)
  → {user}/documents/markdown/ 에 publish
  → documents_kb → per-user DS(agentic-work-{user}-s3) ensure + ACL 갱신 + ingestion
```

레이아웃 (로컬 + S3):

```
{user}/documents/
  docs/              # 원본
  markdown/          # {stem}.md + {stem}.md.metadata.json
  json/              # 추출 메타
  document_list.json
```

---

## API

| Method | Path | 설명 |
|--------|------|------|
| GET | `/api/documents/list` | 문서 목록 |
| GET/PUT | `/api/documents/config` | FMP / Parallel 설정 |
| GET | `/api/documents/status` | Sync 상태 |
| POST | `/api/documents/sync` | Sync 시작 |
| POST | `/api/documents/upload` | multipart 업로드 (`parse=0|1`) |
| DELETE | `/api/documents/{filename}` | 삭제 |
| GET | `/api/documents/{filename}/pdf` | 원본/PDF |
| GET | `/api/documents/{filename}/markdown` | Markdown 뷰어 |

---

## 구현 위치

| 역할 | 경로 |
|------|------|
| 서비스 | `application/services/documents_service.py` |
| KB sync | `application/services/documents_kb.py` (`agentic-work-{user}-s3`) |
| API | `application/api/routes_documents.py` |
| OCR | `application/documents/pdf2text.py` |
| UI | `DocumentsListModal` / `DocumentsConfigureModal` / `SyncProgressModal` |
| ACL prefix | `aws_context_stack.docs_prefixes` → `{user}/documents/markdown/` |
| Data source | Documents Sync가 사용자별 DS 생성 (`agentic-work-kyopark2014-s3`) |

레거시 `documents/projects|drawings` + `documents/sync_documents.py` subprocess 경로는 더 이상 UI에서 사용하지 않습니다.
