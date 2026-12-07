"""文档入库流水线：解析 → 分块 → 向量化 → 索引。"""
from __future__ import annotations

import logging
import os
import threading
import time
from pathlib import Path

from chunks.splitter import split_text
from chunks.store import delete_doc_data, load_chunks, save_chunks, save_vectors
from config import settings
from RAG import retriever
from RAG.embeddings import EmbeddingError, get_embedder
from RAG.loader import DocumentParseError, load_document
from RAG.store import registry, resolve_doc_path, utc_now

logger = logging.getLogger("xiwen.ingest")

_ingest_semaphore = threading.Semaphore(2)


def _set(doc_id: str, **fields) -> None:
    registry.update_document(doc_id, **fields)


def _extracted_path(doc_id: str) -> Path:
    return settings.EXTRACTED_DIR / f"{doc_id}.txt"


def _analysis_path(doc_id: str) -> Path:
    return settings.ANALYSIS_DIR / f"{doc_id}.json"


def _write_text_atomic(path: Path, text: str) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_suffix(path.suffix + ".tmp")
    tmp.write_text(text, encoding="utf-8")
    os.replace(tmp, path)


def _deleted_during_processing(doc_id: str) -> bool:
    """文档在处理期间被删除时，清理可能已产生的中间文件并中止。"""
    if registry.get_document(doc_id) is not None:
        return False
    try:
        delete_doc_data(doc_id)
    except Exception:  # noqa: BLE001
        pass
    try:
        _extracted_path(doc_id).unlink(missing_ok=True)
    except OSError:
        pass
    logger.info("文档 %s 已删除，中止后台处理", doc_id)
    return True


def process_document(doc_id: str) -> None:
    """在后台线程中解析并索引一篇文档。"""
    with _ingest_semaphore:
        doc = registry.get_document(doc_id)
        if not doc:
            return
        _set(
            doc_id,
            status="processing",
            stage="解析文档",
            progress=8,
            error=None,
            warnings=[],
        )
        try:
            path = resolve_doc_path(doc)
            if not path.exists():
                raise DocumentParseError("原始文件不存在，可能已被移动或删除。")

            loaded = load_document(path)
            text = loaded.text
            _write_text_atomic(_extracted_path(doc_id), text)
            if _deleted_during_processing(doc_id):
                return

            title = doc.get("title") or Path(doc.get("name", "文档")).stem
            _set(
                doc_id,
                stage="文本分块",
                progress=30,
                chars=len(text),
                pages=loaded.pages,
                warnings=loaded.warnings,
                doc_meta=loaded.meta,
            )

            chunks = split_text(text, page_offsets=loaded.page_offsets)
            if not chunks:
                raise DocumentParseError("文档拆分后没有得到有效文本块。")
            chunk_dicts = [chunk.to_dict() for chunk in chunks]
            save_chunks(doc_id, chunk_dicts)
            _set(doc_id, stage="生成向量", progress=45, chunks=len(chunk_dicts))
            if _deleted_during_processing(doc_id):
                return

            embedder = get_embedder()
            total = len(chunk_dicts)
            last_report = [0.0]

            def _progress(done: int, count: int) -> None:
                now = time.monotonic()
                if now - last_report[0] < 0.6 and done < count:
                    return
                last_report[0] = now
                pct = 45 + int(45 * done / max(1, count))
                _set(doc_id, progress=pct, stage=f"生成向量 {done}/{count}")

            vectors = embedder.embed_documents([c["text"] for c in chunk_dicts], progress=_progress)
            if vectors.shape[0] != len(chunk_dicts):
                raise EmbeddingError("向量数量与文本块数量不一致。")
            save_vectors(doc_id, vectors)
            retriever.invalidate_doc(doc_id)
            if _deleted_during_processing(doc_id):
                return

            _set(
                doc_id,
                status="ready",
                stage="已就绪",
                progress=100,
                chunks=len(chunk_dicts),
                chars=len(text),
                pages=loaded.pages,
                embedding_provider=embedder.name,
                embedding_model=embedder.model,
                embedding_key=embedder.key,
                embedding_dim=int(vectors.shape[1]),
                indexed_at=utc_now(),
                analysis_status="none",
                analysis_error=None,
                error=None,
            )
            try:
                _analysis_path(doc_id).unlink(missing_ok=True)
            except OSError:
                pass
            logger.info("文档 %s 索引完成：%s 块 / %s 字", doc_id, len(chunk_dicts), len(text))
        except (DocumentParseError, EmbeddingError) as exc:
            _fail(doc_id, str(exc))
        except Exception as exc:  # noqa: BLE001
            logger.exception("文档 %s 处理失败", doc_id)
            _fail(doc_id, f"文档处理失败：{exc}")


def _fail(doc_id: str, message: str) -> None:
    delete_doc_data(doc_id)
    try:
        _extracted_path(doc_id).unlink(missing_ok=True)
    except OSError:
        pass
    _set(
        doc_id,
        status="failed",
        stage="处理失败",
        progress=0,
        error=message[:1000],
        chunks=0,
    )
    logger.warning("文档 %s 失败: %s", doc_id, message)


def reindex_document(doc_id: str) -> None:
    """嵌入模型变化后，仅重新生成向量，不重复解析文档。"""
    with _ingest_semaphore:
        doc = registry.get_document(doc_id)
        if not doc or doc.get("status") not in {"ready", "failed"}:
            return
        chunks = load_chunks(doc_id)
        if not chunks:
            process_document(doc_id)
            return
        previous = {
            "embedding_provider": doc.get("embedding_provider"),
            "embedding_model": doc.get("embedding_model"),
            "embedding_key": doc.get("embedding_key"),
            "embedding_dim": doc.get("embedding_dim"),
            "status": doc.get("status", "ready"),
        }
        _set(doc_id, status="indexing", stage="重建索引", progress=10, error=None)
        try:
            embedder = get_embedder()
            total = len(chunks)
            last_report = [0.0]

            def _progress(done: int, count: int) -> None:
                now = time.monotonic()
                if now - last_report[0] < 0.6 and done < count:
                    return
                last_report[0] = now
                _set(doc_id, progress=10 + int(85 * done / max(1, count)), stage=f"重建索引 {done}/{count}")

            vectors = embedder.embed_documents([c["text"] for c in chunks], progress=_progress)
            save_vectors(doc_id, vectors)
            retriever.invalidate_doc(doc_id)
            if _deleted_during_processing(doc_id):
                return
            _set(
                doc_id,
                status="ready",
                stage="已就绪",
                progress=100,
                embedding_provider=embedder.name,
                embedding_model=embedder.model,
                embedding_key=embedder.key,
                embedding_dim=int(vectors.shape[1]),
                indexed_at=utc_now(),
            )
        except Exception as exc:  # noqa: BLE001
            logger.exception("重建索引失败 %s", doc_id)
            registry.update_document(
                doc_id,
                **previous,
                progress=100,
                stage="已就绪",
                error=None,
                warnings=list(doc.get("warnings") or [])
                + [f"重建索引失败：{exc}"],
            )


def delete_document_files(doc: dict) -> None:
    doc_id = doc["id"]
    try:
        path = resolve_doc_path(doc)
        path.unlink(missing_ok=True)
    except Exception:
        pass
    delete_doc_data(doc_id)
    retriever.invalidate_doc(doc_id)
    for path in (_extracted_path(doc_id), _analysis_path(doc_id)):
        try:
            path.unlink(missing_ok=True)
        except OSError:
            pass
