"""分块与向量数据的持久化。"""
from __future__ import annotations

import json
import threading
from pathlib import Path

import numpy as np

from config import settings

_chunk_cache: dict[str, list[dict]] = {}
_cache_lock = threading.RLock()


def _chunk_path(doc_id: str) -> Path:
    return settings.CHUNK_DATA_DIR / f"{doc_id}.jsonl"


def _vector_path(doc_id: str) -> Path:
    return settings.VECTOR_DIR / f"{doc_id}.npy"


def save_chunks(doc_id: str, chunks: list[dict]) -> None:
    path = _chunk_path(doc_id)
    tmp = path.with_suffix(".jsonl.tmp")
    with tmp.open("w", encoding="utf-8") as fh:
        for chunk in chunks:
            fh.write(json.dumps(chunk, ensure_ascii=False) + "\n")
    tmp.replace(path)
    with _cache_lock:
        _chunk_cache[doc_id] = chunks


def load_chunks(doc_id: str) -> list[dict]:
    with _cache_lock:
        cached = _chunk_cache.get(doc_id)
    if cached is not None:
        return cached
    path = _chunk_path(doc_id)
    if not path.exists():
        return []
    chunks: list[dict] = []
    with path.open("r", encoding="utf-8") as fh:
        for line in fh:
            line = line.strip()
            if not line:
                continue
            try:
                chunks.append(json.loads(line))
            except json.JSONDecodeError:
                continue
    with _cache_lock:
        _chunk_cache[doc_id] = chunks
    return chunks


def get_chunk(doc_id: str, index: int) -> dict | None:
    for chunk in load_chunks(doc_id):
        if int(chunk.get("index", -1)) == int(index):
            return chunk
    return None


def chunk_count(doc_id: str) -> int:
    path = _chunk_path(doc_id)
    if not path.exists():
        return 0
    with path.open("r", encoding="utf-8") as fh:
        return sum(1 for line in fh if line.strip())


def save_vectors(doc_id: str, vectors: np.ndarray) -> None:
    vectors = np.asarray(vectors, dtype=np.float32)
    if vectors.ndim != 2:
        raise ValueError("vectors 必须是二维数组")
    norms = np.linalg.norm(vectors, axis=1, keepdims=True)
    norms[norms == 0] = 1.0
    vectors = vectors / norms
    path = _vector_path(doc_id)
    tmp = path.with_name(path.stem + ".tmp.npy")
    np.save(tmp, vectors)
    tmp.replace(path)


def load_vectors(doc_id: str) -> np.ndarray | None:
    path = _vector_path(doc_id)
    if not path.exists():
        return None
    try:
        data = np.load(path)
        if data.ndim != 2:
            return None
        return data.astype(np.float32)
    except Exception:
        return None


def invalidate(doc_id: str) -> None:
    with _cache_lock:
        _chunk_cache.pop(doc_id, None)


def delete_doc_data(doc_id: str) -> None:
    invalidate(doc_id)
    for path in (_chunk_path(doc_id), _vector_path(doc_id)):
        try:
            path.unlink(missing_ok=True)
        except OSError:
            pass
