"""混合检索：BM25 + 向量相似度，使用 RRF 融合排序。"""
from __future__ import annotations

import logging
import math
import re
import threading
from collections import Counter
from dataclasses import dataclass, field
from pathlib import Path

import numpy as np

from chunks.store import load_chunks
from config import settings
from RAG.embeddings import EmbeddingError, get_embedder, tokenize
from RAG.store import registry

logger = logging.getLogger("xiwen.retrieval")


@dataclass
class SearchResult:
    doc_id: str
    doc_title: str
    chunk_index: int
    text: str
    score: float
    page: int | None = None
    heading: str | None = None
    bm25_score: float = 0.0
    vector_score: float = 0.0

    def snippet(self, limit: int = 320) -> str:
        text = clean_snippet(self.text, limit)
        return text


def clean_snippet(text: str, limit: int = 320) -> str:
    """把 Markdown 片段整理成适合来源卡片展示的纯文本。"""
    value = text or ""
    value = re.sub(r"(?m)^\s*#{1,6}\s*", "", value)
    value = re.sub(r"(?m)^\s*[-*_]{3,}\s*$", " ", value)
    value = re.sub(r"(?m)^\s*\|?[\s:|-]{4,}\|?\s*$", " ", value)
    value = value.replace("|", " ")
    value = re.sub(r"\*{1,3}([^*\n]+)\*{1,3}", r"\1", value)
    value = re.sub(r"`{1,3}", "", value)
    value = re.sub(r"\s+", " ", value).strip()
    return value if len(value) <= limit else value[:limit].rstrip() + "…"

    def to_source(self) -> dict:
        return {
            "document_id": self.doc_id,
            "document_title": self.doc_title,
            "chunk_index": self.chunk_index,
            "page": self.page,
            "heading": self.heading,
            "snippet": self.snippet(),
            "score": round(self.score, 3),
        }


@dataclass
class SearchOutcome:
    results: list[SearchResult] = field(default_factory=list)
    warnings: list[str] = field(default_factory=list)
    vector_used: bool = False
    total_chunks: int = 0
    documents: int = 0


_token_cache: dict[str, list[list[str]]] = {}
_token_lock = threading.RLock()
_query_cache: dict[tuple[str, str], np.ndarray] = {}
_query_lock = threading.RLock()


def invalidate_doc(doc_id: str) -> None:
    with _token_lock:
        _token_cache.pop(doc_id, None)
    with _vectors_lock:
        _vectors_cache.pop(doc_id, None)
    with _query_lock:
        _query_cache.clear()


def clear_cache() -> None:
    with _token_lock:
        _token_cache.clear()
    with _vectors_lock:
        _vectors_cache.clear()
    with _query_lock:
        _query_cache.clear()


def _tokens_for_doc(doc_id: str, chunks: list[dict]) -> list[list[str]]:
    with _token_lock:
        cached = _token_cache.get(doc_id)
    if cached is not None and len(cached) == len(chunks):
        return cached
    tokens = [tokenize(chunk.get("text", "")) for chunk in chunks]
    with _token_lock:
        _token_cache[doc_id] = tokens
    return tokens


def _eligible_documents(library_id: str, doc_ids: list[str] | None) -> list[dict]:
    docs = registry.list_documents(library_id)
    allowed = set(doc_ids) if doc_ids is not None else None
    return [
        doc
        for doc in docs
        if doc.get("status") == "ready" and (allowed is None or doc["id"] in allowed)
    ]


def _bm25_ranking(
    query_tokens: list[str],
    corpus: list[tuple[str, dict, list[str]]],
    top_n: int,
) -> dict[tuple[str, int], float]:
    if not query_tokens or not corpus:
        return {}
    query_terms = list(dict.fromkeys(query_tokens))
    n_docs = len(corpus)
    df: Counter[str] = Counter()
    lengths: list[int] = []
    for _, _, tokens in corpus:
        lengths.append(len(tokens))
        for term in set(tokens):
            if term in query_terms:
                df[term] += 1
    avgdl = (sum(lengths) / n_docs) if n_docs else 0.0
    if avgdl <= 0:
        return {}
    idf = {
        term: math.log(1 + (n_docs - df.get(term, 0) + 0.5) / (df.get(term, 0) + 0.5))
        for term in query_terms
    }
    k1, b = settings.BM25_K1, settings.BM25_B
    scored: list[tuple[float, tuple[str, int]]] = []
    for (doc_id, chunk, tokens) in corpus:
        if not tokens:
            continue
        tf = Counter(tokens)
        dl = len(tokens)
        score = 0.0
        for term in query_terms:
            freq = tf.get(term, 0)
            if not freq:
                continue
            score += idf[term] * (freq * (k1 + 1)) / (freq + k1 * (1 - b + b * dl / avgdl))
        if score > 0:
            scored.append((score, (doc_id, int(chunk.get("index", 0)))))
    scored.sort(key=lambda item: item[0], reverse=True)
    return {key: value for value, key in scored[: top_n * 2]}


def _embed_query(query: str) -> np.ndarray | None:
    embedder = get_embedder()
    cache_key = (embedder.key, query)
    with _query_lock:
        cached = _query_cache.get(cache_key)
    if cached is not None:
        return cached
    try:
        vector = embedder.embed_query(query).astype(np.float32)
    except EmbeddingError as exc:
        logger.warning("查询向量化失败: %s", exc)
        return None
    except Exception as exc:  # noqa: BLE001
        logger.warning("查询向量化异常: %s", exc)
        return None
    norm = float(np.linalg.norm(vector))
    if norm > 0:
        vector = vector / norm
    with _query_lock:
        if len(_query_cache) > 256:
            _query_cache.clear()
        _query_cache[cache_key] = vector
    return vector


def _vector_ranking(
    query_vector: np.ndarray,
    docs: list[dict],
    chunks_map: dict[str, list[dict]],
    top_n: int,
) -> dict[tuple[str, int], float]:
    embedder = get_embedder()
    scores: list[tuple[float, tuple[str, int]]] = []
    for doc in docs:
        if doc.get("embedding_key") != embedder.key:
            continue
        chunks = chunks_map.get(doc["id"]) or []
        if not chunks:
            continue
        vectors = _load_vectors_for(doc["id"])
        if vectors is None or vectors.shape[0] != len(chunks) or vectors.shape[1] != query_vector.shape[0]:
            continue
        sims = vectors @ query_vector
        for index, value in enumerate(sims):
            if value > 0:
                scores.append((float(value), (doc["id"], int(chunks[index].get("index", index)))))
    scores.sort(key=lambda item: item[0], reverse=True)
    return {key: value for value, key in scores[: top_n * 2]}


_vectors_cache: dict[str, np.ndarray] = {}
_vectors_lock = threading.RLock()


def _load_vectors_for(doc_id: str) -> np.ndarray | None:
    from chunks.store import load_vectors

    with _vectors_lock:
        cached = _vectors_cache.get(doc_id)
    if cached is not None:
        return cached
    vectors = load_vectors(doc_id)
    if vectors is not None:
        with _vectors_lock:
            _vectors_cache[doc_id] = vectors
    return vectors


def search(
    query: str,
    *,
    library_id: str,
    doc_ids: list[str] | None = None,
    top_k: int | None = None,
) -> SearchOutcome:
    query = (query or "").strip()
    outcome = SearchOutcome()
    if not query:
        return outcome

    docs = _eligible_documents(library_id, doc_ids)
    outcome.documents = len(docs)
    if not docs:
        outcome.warnings.append("当前范围内没有已就绪的文档。")
        return outcome

    chunks_map: dict[str, list[dict]] = {}
    corpus: list[tuple[str, dict, list[str]]] = []
    chunk_lookup: dict[tuple[str, int], tuple[dict, dict]] = {}
    for doc in docs:
        chunks = load_chunks(doc["id"])
        if not chunks:
            continue
        chunks_map[doc["id"]] = chunks
        tokens = _tokens_for_doc(doc["id"], chunks)
        for chunk, chunk_tokens in zip(chunks, tokens):
            corpus.append((doc["id"], chunk, chunk_tokens))
            chunk_lookup[(doc["id"], int(chunk.get("index", 0)))] = (doc, chunk)
    outcome.total_chunks = len(corpus)
    if not corpus:
        outcome.warnings.append("当前范围内没有可检索的文本分块。")
        return outcome

    candidate_n = max((top_k or settings.RETRIEVAL_TOP_K) * 6, settings.RETRIEVAL_CANDIDATES)
    bm25 = _bm25_ranking(tokenize(query), corpus, candidate_n)

    query_vector = _embed_query(query)
    vector: dict[tuple[str, int], float] = {}
    if query_vector is not None:
        vector = _vector_ranking(query_vector, docs, chunks_map, candidate_n)
        outcome.vector_used = bool(vector)
        if not vector:
            outcome.warnings.append("当前文档索引与嵌入模型不匹配，已使用关键词检索；可在设置中重建索引。")
    else:
        outcome.warnings.append("语义向量服务暂不可用，已降级为关键词检索。")

    if not bm25 and not vector:
        return outcome

    bm25_sorted = sorted(bm25.items(), key=lambda item: item[1], reverse=True)
    vector_sorted = sorted(vector.items(), key=lambda item: item[1], reverse=True)
    bm25_rank = {key: rank for rank, (key, _) in enumerate(bm25_sorted)}
    vector_rank = {key: rank for rank, (key, _) in enumerate(vector_sorted)}

    fused: dict[tuple[str, int], float] = {}
    for key in set(bm25) | set(vector):
        score = 0.0
        if key in bm25_rank:
            score += settings.BM25_WEIGHT / (settings.RRF_K + bm25_rank[key] + 1)
        if key in vector_rank:
            score += settings.VECTOR_WEIGHT / (settings.RRF_K + vector_rank[key] + 1)
        fused[key] = score

    ranked = sorted(fused.items(), key=lambda item: item[1], reverse=True)
    best = ranked[0][1] if ranked else 1.0
    limit = top_k or settings.RETRIEVAL_TOP_K
    for key, fused_score in ranked[:limit]:
        doc, chunk = chunk_lookup[key]
        outcome.results.append(
            SearchResult(
                doc_id=doc["id"],
                doc_title=doc.get("title") or doc.get("name") or doc["id"],
                chunk_index=int(chunk.get("index", 0)),
                text=chunk.get("text", ""),
                page=chunk.get("page"),
                heading=chunk.get("heading"),
                score=float(fused_score / best) if best else 0.0,
                bm25_score=float(bm25.get(key, 0.0)),
                vector_score=float(vector.get(key, 0.0)),
            )
        )
    return outcome


def read_extracted_text(doc_id: str) -> str:
    path = settings.EXTRACTED_DIR / f"{doc_id}.txt"
    if not path.exists():
        return ""
    try:
        return path.read_text(encoding="utf-8")
    except OSError:
        return ""


def read_document_slice(
    doc_id: str,
    start: int = 0,
    max_chars: int = 8000,
) -> tuple[str, int, int]:
    text = read_extracted_text(doc_id)
    start = max(0, min(int(start), len(text)))
    end = min(len(text), start + max(1000, int(max_chars)))
    return text[start:end], start, end
