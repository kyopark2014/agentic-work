"""Read-only node-embedding lookup for hybrid wiki search (Runtime MCP).

The web app builds ``node_embeddings.json`` next to ``graph.json`` at Sync time
(``graph/lib/embeddings.py``, Titan Text Embeddings V2) and mirrors it to S3.
Here we only load that index and embed the *question* with the same Titan model,
so the heavy build path (openai / LiteLLM gateway / dotenv) is not needed.

``graph_query.query_user_graph`` imports ``find_start_nodes_by_embedding`` from
this module. Every failure soft-returns ``[]`` (lexical search still works).
"""

from __future__ import annotations

import json
import logging
import math
import os
from pathlib import Path
from typing import Any

logger = logging.getLogger("llm-wiki-mcp.embeddings")

EMBEDDINGS_FILENAME = "node_embeddings.json"
INDEX_VERSION = 1
DEFAULT_TOP_K = 5
DEFAULT_MIN_SCORE = 0.35
BEDROCK_TITAN_V2_MODEL_ID = "amazon.titan-embed-text-v2:0"
_TITAN_ALIASES = {
    "titan-embed-v2",
    "titan-embed-text-v2",
    BEDROCK_TITAN_V2_MODEL_ID,
}


def embeddings_path_for(graph_json: Path) -> Path:
    return Path(graph_json).resolve().parent / EMBEDDINGS_FILENAME


def load_index(graph_json: Path) -> dict[str, Any] | None:
    path = embeddings_path_for(graph_json)
    if not path.is_file():
        return None
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError) as exc:
        logger.warning("unreadable embeddings index %s: %s", path, exc)
        return None
    if not isinstance(data, dict) or not data.get("nodes"):
        return None
    if int(data.get("version") or 0) != INDEX_VERSION:
        return None
    return data


def _cosine(a: list[float], b: list[float]) -> float:
    if not a or not b or len(a) != len(b):
        return 0.0
    dot = na = nb = 0.0
    for x, y in zip(a, b):
        dot += x * y
        na += x * x
        nb += y * y
    if na <= 0.0 or nb <= 0.0:
        return 0.0
    return dot / (math.sqrt(na) * math.sqrt(nb))


def cosine_top_k(
    query_vec: list[float],
    index: dict[str, Any],
    *,
    k: int = DEFAULT_TOP_K,
    min_score: float = DEFAULT_MIN_SCORE,
) -> list[tuple[float, str]]:
    scored: list[tuple[float, str]] = []
    for nid, meta in (index.get("nodes") or {}).items():
        vec = meta.get("vector") if isinstance(meta, dict) else None
        if not isinstance(vec, list) or not vec:
            continue
        score = _cosine(query_vec, vec)
        if score >= min_score:
            scored.append((score, str(nid)))
    scored.sort(reverse=True)
    return scored[: max(0, int(k))]


def _embed_question(text: str, *, model: str, dim: int) -> list[float]:
    import boto3

    if model not in _TITAN_ALIASES and not model.startswith("amazon.titan-embed"):
        raise RuntimeError(f"unsupported embedding model for Runtime MCP: {model}")
    model_id = model if model.startswith("amazon.titan-embed") else BEDROCK_TITAN_V2_MODEL_ID
    client = boto3.client(
        "bedrock-runtime", region_name=os.environ.get("AWS_REGION") or "us-west-2"
    )
    resp = client.invoke_model(
        modelId=model_id,
        contentType="application/json",
        accept="application/json",
        body=json.dumps(
            {"inputText": (text or " ")[:20000], "dimensions": dim, "normalize": True}
        ),
    )
    emb = json.loads(resp["body"].read()).get("embedding")
    if not isinstance(emb, list) or not emb:
        raise RuntimeError("empty embedding")
    return [float(x) for x in emb]


def find_start_nodes_by_embedding(
    question: str,
    graph_json: Path,
    *,
    k: int = DEFAULT_TOP_K,
    min_score: float = DEFAULT_MIN_SCORE,
) -> list[tuple[float, str]]:
    """Top-k ``(score, node_id)`` by cosine similarity; ``[]`` on any failure."""
    question = (question or "").strip()
    if not question:
        return []
    index = load_index(Path(graph_json))
    if not index:
        return []
    try:
        dim = int(index.get("dim") or 1024)
        qvec = _embed_question(
            question, model=str(index.get("model") or "titan-embed-v2"), dim=dim
        )
    except Exception as exc:  # noqa: BLE001
        logger.warning("query embedding failed: %s", exc)
        return []
    return cosine_top_k(qvec, index, k=k, min_score=min_score)
