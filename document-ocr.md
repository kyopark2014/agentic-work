# Document OCR (Settings → Documents)

한국어 인식 성능을 향상시키기 위해 여기에서는 Multimodal을 이용한 OCR로 문서를 markdown으로 관리합니다. 기본 비전 모델은 **Claude 5.0 Sonnet**(`us.anthropic.claude-sonnet-5`)이며, Sync 시 사이드바에 선택된 채팅 모델로 덮어쓸 수 있습니다.

Settings → Documents는 **Project / Drawing** 문서를 사용자별로 업로드·변환·조회하는 기능입니다. Configure에서 파일을 올리면 Sync가 자동으로 실행되어 PDF/문서를 Markdown으로 변환합니다.

---

## 전체 흐름

```
Configure (설정 + 파일 선택)
  → S3 presign 업로드 → complete (로컬 materialize)
  → 자동 Sync (documents_jobs)
  → sync_documents.py (PDF/문서 → Markdown)
  → 레지스트리(extracted) + S3 markdown/json 공개
  → Projects / Drawings 목록에서 조회
```

---

## 1. Configure (업로드)

진입: `DocumentsConfigureModal` (`application/web/src/components/DocumentsConfigureModal.tsx`)

1. Foundation Model Parser(FMP) / Parallel 설정을 `PUT /api/documents/config`로 저장
2. Project 또는 Drawing 파일 선택 (다중 가능)
3. 업로드 경로:
   - `POST /api/documents/{projects|drawings}/presign`
   - 브라우저가 `upload_url`로 S3에 직접 PUT
   - `POST /api/documents/{projects|drawings}/complete`
4. 서버가 S3 객체를 `.session_storage/{user}/documents/projects|drawings/docs/`로 내려받음 (`materialize_documents_*_from_s3`)
5. `doc_list`에 `status=uploaded`로 등록
6. 모달 닫힌 뒤 `onFileUploaded` → **자동 Sync**

관련 API: `application/api/routes_documents.py`  
관련 클라이언트: `application/web/src/api.ts`

---

## 2. Sync (백그라운드 잡)

파일: `application/documents_jobs.py`

1. `ensure_documents_sync(user_id, full, model)` — 이미 실행 중이면 skip
2. 상태 `queued` → 데몬 스레드에서 subprocess 실행:

```text
python -u documents/sync_documents.py --user {user_id} [--full] [--model …]
```

3. `start_new_session=True` — Sync 모달을 닫아도 잡은 계속 실행
4. stdout의 `[documents progress]` / `[documents sync]`를 UI progress로 반영
5. 상태 파일: `documents/out/.documents_sync_status.json`
6. 종료 상태: `ready` / `unchanged` / `error`

UI는 `GET /api/documents/status`를 약 1.5초 간격으로 폴링합니다.

---

## 3. 변환 파이프라인 (`documents/sync_documents.py`)

### 작업 트리

```text
.session_storage/{user}/documents/
  projects/
    docs/                   # 원본 (pdf, md, txt, …)
    markdown/               # 추출 {stem}.md
    json/                   # 추출 {stem}.json
  project_list.json
  drawings/
    docs/
    markdown/
    json/
  drawings_list.json
  out/
    converted/.pdf_pages/   # FMP 중간물 (페이지 PNG 등)
    manifest.json
    .last_fingerprint
    .documents_sync_status.json
```

S3도 동일하게 분리합니다.

```text
session-uploads/{user}/documents/projects/docs/{file}
session-uploads/{user}/documents/projects/markdown/{file}.md
session-uploads/{user}/documents/projects/json/{file}.json
```

### `sync_user()` 단계

1. `settings.json`에서 FMP / Parallel 토글 읽기
2. 소스 목록 + fingerprint 비교  
   - 변경 없고 incomplete PDF도 없으면 no-op (`unchanged`)
3. `--full`이면 intermediates 정리 후 전체 재변환, 아니면 변경·미완료분만
4. `_stage_docs_as_markdown`
   - `.md` / `.txt` / `.rst` 등 → 그대로 읽기
   - `.pdf` + **FMP on** → Multimodal OCR  
     (`pdf2text.pdf_to_text`: PyMuPDF로 페이지 PNG → Bedrock Vision → Markdown)
   - `.pdf` + **FMP off** → pdfplumber / pypdf (고전 추출)
   - Parallel on이면 페이지 병렬 처리 + resume(이미 끝난 페이지 skip)
5. `markdown/{stem}.md` + `markdown/{stem}.md.metadata.json` + `json/{stem}.json` 기록  
   - metadata는 rag-managed-kb Bedrock KB 포맷 + `original_url`(CloudFront로 `docs/` 원본 접근)
   - **파일 변환 직후** S3에 metadata→markdown→json 순으로 즉시 업로드 (Sync 종료/목록 enrich까지 미루지 않음)
6. `mark_extracted` → 레지스트리 `status=extracted`
7. `sync_all_doc_lists`로 `project_list.json` / `drawings_list.json` 재동기화
8. 누락분 S3 publish 보정 (`…/markdown/` · `…/json/`)
9. `manifest.json` / `.last_fingerprint` 갱신

### Foundation Model Parser (Multimodal OCR)

파일: `documents/pdf2text.py` (`_get_vision_chat`)

- PDF → 페이지별 PNG (`pdf_to_images`, PyMuPDF)
- 페이지 이미지를 Bedrock multimodal(vision) 모델에 넣어 Markdown 추출
- 한국어·도표·도면 등 classical OCR이 약한 구간을 보완하기 위한 경로
- Configure의 **Foundation Model Parser** / **Parallel processing** 토글로 제어

**사용하는 모델**

| 항목 | 값 |
|------|-----|
| 기본 모델 | **Claude 5.0 Sonnet** |
| Bedrock model ID | `us.anthropic.claude-sonnet-5` (`application/info.py`) |
| 호출 경로 | Claude → `ChatBedrock` (Bedrock Runtime). OpenAI 계열을 고르면 Mantle Responses API |

우선순위 (`pdf2text._get_vision_chat` / `sync_documents.py`):

1. Sync 시 전달된 `--model` (UI 사이드바의 현재 채팅 모델 → `DOCUMENTS_VISION_MODEL` / `ESS_VISION_MODEL`)
2. 없으면 기본값 **Claude 5.0 Sonnet**
3. 알 수 없는 모델명이면 동일하게 Claude 5.0 Sonnet으로 폴백

Configure에는 비전 모델 전용 셀렉터가 없고, Documents Sync는 업로드 직후 자동 실행되며 그때 사이드바에 선택된 채팅 모델을 그대로 씁니다.

---

## 4. 조회·삭제 (Projects / Drawings)

UI: `DocumentsListModal.tsx`

- `GET /api/documents/project-list` · `/drawing-list`
- Markdown viewer / PDF 스트림 / 채팅 경로 복사
- `DELETE /api/documents/documents/{filename}` — 로컬 원본·사이드카·레지스트리·S3 정리

---

## 5. 주요 모듈

| 영역 | 경로 |
|------|------|
| API | `application/api/routes_documents.py` |
| Sync job | `application/documents_jobs.py` |
| 변환 | `documents/sync_documents.py`, `documents/pdf2text.py` |
| 레지스트리 | `documents/doc_list.py` |
| 경로·S3·publish | `application/utils.py` (Documents 섹션) |
| Configure UI | `application/web/src/components/DocumentsConfigureModal.tsx` |
| 목록 UI | `application/web/src/components/DocumentsListModal.tsx` |

### S3 키 예

- 원본: `session-uploads/{user}/documents/projects/docs/{file}`
- Markdown: `session-uploads/{user}/documents/projects/markdown/{file}.md`
- JSON: `session-uploads/{user}/documents/projects/json/{file}.json`
- Drawings도 동일하게 `…/drawings/{docs|markdown|json}/`

---

## 사용자 시나리오

1. Settings → Documents → **Configure**
2. FMP / Parallel 토글 설정
3. Project 또는 Drawing 파일 선택
4. presign → S3 PUT → complete → 로컬 materialize (`uploaded`)
5. Configure 닫힘 → 자동 Sync
6. PDF면 Multimodal(FMP) 또는 classical로 Markdown 추출
7. 레지스트리 `extracted` + artifacts publish
8. Sync 모달 진행률 확인 후 완료
9. **Projects / Drawings**에서 Markdown·PDF·복사·삭제

수동 Sync 메뉴는 드로어 옵션에 없고, **업로드 후 자동 Sync**가 기본 경로입니다.
