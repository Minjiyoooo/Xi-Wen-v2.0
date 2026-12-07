"""嵌入模型：BGE-M3（OpenAI 兼容 API）与内置离线哈希向量。"""
from __future__ import annotations

import logging
import math
import re
import time
from collections import Counter
from functools import lru_cache
from typing import Callable

import httpx
import numpy as np

from config import settings

logger = logging.getLogger("xiwen.embedding")

_ASCII_TOKEN_RE = re.compile(r"[a-zA-Z0-9_]+")
_CJK_RUN_RE = re.compile(r"[㐀-䶿一-鿿]+")


class EmbeddingError(RuntimeError):
    pass


def tokenize(text: str) -> list[str]:
    """中英文混合分词：英文按单词，中文按二元组。供 BM25 与离线向量共用。"""
    text = (text or "").lower()
    tokens: list[str] = []
    for match in _ASCII_TOKEN_RE.finditer(text):
        token = match.group()
        if len(token) >= 1:
            tokens.append(token)
    for match in _CJK_RUN_RE.finditer(text):
        run = match.group()
        if len(run) == 1:
            tokens.append(run)
        else:
            tokens.extend(run[i : i + 2] for i in range(len(run) - 1))
    return tokens


class BaseEmbedder:
    name = "base"
    model = "base"
    kind = "local"
    dimension: int | None = None
    batch_size = 32

    @property
    def key(self) -> str:
        return f"{self.name}:{self.model}"

    def _embed_batch(self, texts: list[str]) -> np.ndarray:  # pragma: no cover - interface
        raise NotImplementedError

    def embed_documents(
        self,
        texts: list[str],
        progress: Callable[[int, int], None] | None = None,
    ) -> np.ndarray:
        if not texts:
            return np.zeros((0, self.dimension or 0), dtype=np.float32)
        chunks: list[np.ndarray] = []
        total = len(texts)
        done = 0
        for start in range(0, total, self.batch_size):
            batch = texts[start : start + self.batch_size]
            vectors = self._embed_batch(batch)
            if vectors.ndim != 2 or vectors.shape[0] != len(batch):
                raise EmbeddingError("嵌入服务返回的数据维度不正确")
            chunks.append(vectors.astype(np.float32))
            if self.dimension is None:
                self.dimension = int(vectors.shape[1])
            done += len(batch)
            if progress:
                progress(done, total)
        matrix = np.vstack(chunks).astype(np.float32)
        return matrix

    def embed_query(self, text: str) -> np.ndarray:
        vectors = self.embed_documents([text])
        return vectors[0]


class LocalHashEmbedder(BaseEmbedder):
    """无需联网的确定性特征哈希向量（中文二元组 + 英文单词）。"""

    name = "local"
    kind = "local"

    def __init__(self, dim: int | None = None):
        self.dimension = int(dim or settings.LOCAL_EMBEDDING_DIM)
        self.model = f"local-hash-v1-{self.dimension}"
        self.batch_size = 64

    def _embed_batch(self, texts: list[str]) -> np.ndarray:
        import hashlib

        matrix = np.zeros((len(texts), self.dimension), dtype=np.float32)
        for row, text in enumerate(texts):
            tokens = tokenize(text)
            if not tokens:
                continue
            counts = Counter(tokens)
            for token, freq in counts.items():
                digest = hashlib.blake2b(token.encode("utf-8"), digest_size=8).digest()
                index = int.from_bytes(digest[:4], "big") % self.dimension
                sign = 1.0 if digest[4] & 1 else -1.0
                matrix[row, index] += sign * (1.0 + math.log(freq))
        return matrix


class APIEmbedder(BaseEmbedder):
    """OpenAI 兼容 /embeddings 接口（默认硅基流动 BGE-M3）。"""

    name = "api"
    kind = "api"

    def __init__(self) -> None:
        if not settings.EMBEDDING_API_KEY:
            raise EmbeddingError("未配置 EMBEDDING_API_KEY")
        self.model = settings.EMBEDDING_MODEL
        self.batch_size = max(1, min(settings.EMBEDDING_BATCH_SIZE, 64))
        base = settings.EMBEDDING_BASE_URL.rstrip("/")
        self.endpoint = base if base.endswith("/embeddings") else base + "/embeddings"
        self._client = httpx.Client(
            timeout=settings.EMBEDDING_TIMEOUT,
            headers={
                "Authorization": f"Bearer {settings.EMBEDDING_API_KEY}",
                "Content-Type": "application/json",
            },
        )

    def _embed_batch(self, texts: list[str]) -> np.ndarray:
        payload = {"model": self.model, "input": texts}
        last_error = ""
        for attempt in range(1, 4):
            try:
                response = self._client.post(self.endpoint, json=payload)
                if response.status_code == 200:
                    data = response.json().get("data") or []
                    if len(data) != len(texts):
                        raise EmbeddingError(f"嵌入服务返回条数不匹配（{len(data)}/{len(texts)}）")
                    ordered = sorted(data, key=lambda item: int(item.get("index", 0)))
                    vectors = [item["embedding"] for item in ordered]
                    return np.asarray(vectors, dtype=np.float32)
                last_error = f"HTTP {response.status_code}: {response.text[:300]}"
                if response.status_code in {408, 409, 429, 500, 502, 503, 504}:
                    time.sleep(min(2**attempt, 8))
                    continue
                break
            except (httpx.TimeoutException, httpx.NetworkError) as exc:
                last_error = str(exc)
                time.sleep(min(2**attempt, 8))
            except Exception as exc:  # noqa: BLE001
                last_error = str(exc)
                break
        raise EmbeddingError(f"嵌入接口调用失败：{last_error}")


def _resolve_provider() -> tuple[str, str | None]:
    requested = settings.EMBEDDING_PROVIDER or "auto"
    has_key = bool(settings.EMBEDDING_API_KEY)
    if requested == "api":
        if has_key:
            return "api", None
        return "local", "已指定 API 嵌入，但未配置 EMBEDDING_API_KEY，当前使用离线向量。"
    if requested == "local":
        return "local", None
    if requested == "auto":
        if has_key:
            return "api", None
        return "local", None
    return "local", f"未知的 EMBEDDING_PROVIDER={requested}，当前使用离线向量。"


@lru_cache(maxsize=1)
def get_embedder() -> BaseEmbedder:
    provider, notice = _resolve_provider()
    if notice:
        logger.warning(notice)
    if provider == "api":
        try:
            return APIEmbedder()
        except Exception as exc:  # noqa: BLE001
            logger.error("API 嵌入初始化失败，回退离线向量: %s", exc)
    return LocalHashEmbedder()


def embedding_status() -> dict:
    notice = _resolve_provider()[1]
    try:
        embedder = get_embedder()
        return {
            "provider": embedder.name,
            "kind": embedder.kind,
            "model": embedder.model,
            "key": embedder.key,
            "dimension": embedder.dimension,
            "requested_provider": settings.EMBEDDING_PROVIDER,
            "api_key_present": bool(settings.EMBEDDING_API_KEY),
            "notice": notice,
        }
    except Exception as exc:  # noqa: BLE001
        return {
            "provider": "unavailable",
            "kind": "unknown",
            "model": "",
            "key": "",
            "dimension": None,
            "requested_provider": settings.EMBEDDING_PROVIDER,
            "api_key_present": bool(settings.EMBEDDING_API_KEY),
            "notice": f"嵌入模型不可用：{exc}",
        }


def embedding_key() -> str:
    return get_embedder().key
