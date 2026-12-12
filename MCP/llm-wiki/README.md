# llm-wiki MCP

LLM Wiki(Documents의 OCR markdown을 Settings → Wiki → LLM Wiki → Sync해 만든 지식 그래프) 검색용 Streamable-HTTP MCP입니다. AgentCore Runtime에 배포하며, Skills over MCP를 함께 제공합니다. 개념과 전체 동작은 [../../llm-wiki.md](../../llm-wiki.md)를 보세요.

> Knowledge Wiki(`MCP/knowledge-wiki`, `wiki_read`/`wiki_search`)와는 다른 데이터입니다.

## Tools

| Tool | 설명 |
|------|------|
| `recall_wiki(question, actor_id, mode="bfs", budget=2000)` | 그래프에서 시작 노드를 찾고 BFS/DFS로 순회해 원문 발췌(최대 12개)를 반환 |

Skill: `skill://my-llm-wiki/SKILL.md`

`actor_id`는 위키 소유자의 로그인 id입니다. 기본값은 없고, 비우면 오류를 돌려줍니다.

## 동작

```
recall_wiki → .wiki_sync_status.json 확인 → S3 pull(캐시) → query_user_graph → excerpts
```

웹 앱의 LLM Wiki Distill이 `s3://{bucket}/{user}/documents/llm-wiki/`로 미러한 그래프와, 원본 코퍼스인 `s3://{bucket}/{user}/documents/markdown/*.md`(발췌용)를 읽습니다. Runtime은 로컬 폴더가 없으므로 `S3_BUCKET`이 필수입니다.

| 파일 | 역할 |
|------|------|
| `mcp_server_llm_wiki.py` | MCP 서버, `recall_wiki` 도구 |
| `llm_wiki_client.py` | S3 pull(캐시, TTL 30초), Sync 상태 확인, 검색 호출 |
| `graph_query.py` | BFS/DFS 순회 + excerpt (`application/graph_query.py` 사본) |
| `graph_embeddings.py` | Sync가 만든 `node_embeddings.json`을 읽어 질문만 Titan으로 임베딩 |
| `wiki_skills.py` · `skills/` | Skills over MCP |
| `installer.py` · `uninstaller.py` | IAM 역할 → ECR → Runtime 배포 / 삭제 |

- pull 범위: `graphify-out/`(graph.json, node_embeddings.json, converted/)와 `raw/`의 5MB 이하 텍스트 파일. `app-graph.html`, `cache/`, PDF·이미지는 받지 않습니다.
- hybrid 검색은 `config.json`의 `hybrid_graph_search`(`enable`)로 켭니다. 임베딩 인덱스가 없거나 실패하면 lexical 검색만 씁니다.
- `graph_query.py`는 `application/graph_query.py`와 같은 코드입니다. 순회 로직을 바꾸면 두 파일을 함께 고치세요.

## 로컬 실행

```bash
cd MCP/llm-wiki
export SESSION_STORAGE_DIR=../../application/.session_storage   # S3_BUCKET이 없으면 {SESSION_STORAGE_DIR}/{user}/documents/{llm-wiki,markdown} 를 직접 읽음
export PORT=8012
python mcp_server_llm_wiki.py
# application/config.json: "llm_wiki_local": true  (또는 LLM_WIKI_LOCAL=1)
```

## AgentCore Runtime 배포

```bash
cd MCP/llm-wiki && python3 installer.py
cd MCP/llm-wiki && python3 uninstaller.py --yes
```

설치하면 런타임·ECR 이름은 `llm_wiki`, IAM 역할은 `role-llm-wiki-mcp-for-agentic-work-<region>`입니다. 역할에는 S3 버킷 읽기와 `bedrock:InvokeModel`(Titan Embed V2, 질문 임베딩) 권한이 붙고, `llm_wiki_mcp_*` 키가 `application/config.json`에 동기화됩니다.
