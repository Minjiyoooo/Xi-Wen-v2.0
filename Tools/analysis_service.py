"""摘要与关键词分析服务：持久化、缓存与并发控制。"""
from __future__ import annotations

import hashlib
import json
import logging
import os
import threading
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

from config import settings
from LLM.analyzer import analyze_document_text, library_overview as build_library_overview, quick_digest
from RAG.retriever import read_extracted_text
from RAG.store import registry, utc_now

logger = logging.getLogger("xiwen.analysis")

_doc_locks: dict[str, threading.Lock] = {}
_library_locks: dict[str, threading.Lock] = {}
_locks_guard = threading.Lock()

_library_state: dict[str, dict] = {}


def _doc_lock(doc_id: str) -> threading.Lock:
    with _locks_guard:
        lock = _doc_locks.get(doc_id)
        if lock is None:
            lock = threading.Lock()
            _doc_locks[doc_id] = lock
        return lock


def _library_lock(library_id: str) -> threading.Lock:
    with _locks_guard:
        lock = _library_locks.get(library_id)
        if lock is None:
            lock = threading.Lock()
            _library_locks[library_id] = lock
        return lock


def analysis_path(doc_id: str) -> Path:
    return settings.ANALYSIS_DIR / f"{doc_id}.json"


def library_analysis_path(library_id: str) -> Path:
    return settings.ANALYSIS_DIR / f"library_{library_id}.json"


def _atomic_write(path: Path, data: dict) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_suffix(path.suffix + ".tmp")
    tmp.write_text(json.dumps(data, ensure_ascii=False, indent=2), encoding="utf-8")
    os.replace(tmp, path)


def _read_json(path: Path) -> dict | None:
    if not path.exists():
        return None
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
        return data if isinstance(data, dict) else None
    except Exception:  # noqa: BLE001
        return None


def get_analysis(doc_id: str) -> dict | None:
    return _read_json(analysis_path(doc_id))


def _signature(docs: list[dict]) -> str:
    payload = [
        [
            doc["id"],
            doc.get("updated_at"),
            doc.get("analysis_status"),
            doc.get("chunks"),
            doc.get("chars"),
        ]
        for doc in docs
    ]
    return hashlib.sha256(json.dumps(payload, ensure_ascii=False).encode("utf-8")).hexdigest()[:16]


def invalidate_library(library_id: str) -> None:
    with _locks_guard:
        _library_state.pop(library_id, None)
    try:
        library_analysis_path(library_id).unlink(missing_ok=True)
    except OSError:
        pass


def analyze_document(doc_id: str, *, force: bool = False) -> dict:
    doc = registry.get_document(doc_id)
    if not doc:
        raise ValueError("文档不存在")
    if doc.get("status") != "ready":
        raise ValueError("文档尚未完成解析，暂时无法分析")

    if not force:
        cached = get_analysis(doc_id)
        if cached:
            return cached

    lock = _doc_lock(doc_id)
    with lock:
        if not force:
            cached = get_analysis(doc_id)
            if cached:
                return cached

        registry.update_document(doc_id, analysis_status="processing", analysis_error=None)
        try:
            text = read_extracted_text(doc_id)
            if not text.strip():
                raise ValueError("未找到已提取的文档正文，请重新上传文档")
            result = analyze_document_text(
                title=doc.get("title") or doc.get("name") or "文档",
                ext=doc.get("ext", ""),
                text=text,
                chars=int(doc.get("chars") or len(text)),
                pages=int(doc.get("pages") or 0),
            )
            chars = int(doc.get("chars") or len(text))
            result.update(
                {
                    "document_id": doc_id,
                    "library_id": doc.get("library_id"),
                    "title": doc.get("title") or doc.get("name"),
                    "file_name": doc.get("name"),
                    "ext": doc.get("ext"),
                    "stats": {
                        "chars": chars,
                        "pages": int(doc.get("pages") or 0),
                        "chunks": int(doc.get("chunks") or 0),
                        "reading_time_minutes": max(1, round(chars / 500)),
                    },
                    "model": settings.DEEPSEEK_MODEL,
                    "generated_at": utc_now(),
                }
            )
            if not registry.get_document(doc_id):
                raise ValueError("文档已被删除，分析结果未保存")
            _atomic_write(analysis_path(doc_id), result)
            registry.update_document(doc_id, analysis_status="ready", analysis_error=None)
            invalidate_library(doc.get("library_id", ""))
            return result
        except Exception as exc:  # noqa: BLE001
            logger.exception("文档分析失败 %s", doc_id)
            registry.update_document(doc_id, analysis_status="failed", analysis_error=str(exc)[:1000])
            raise


def _report_for_doc(doc: dict) -> dict:
    cached = get_analysis(doc["id"])
    if cached:
        return {
            "document_id": doc["id"],
            "title": doc.get("title") or doc.get("name"),
            "one_liner": cached.get("one_liner") or "",
            "summary": (cached.get("summary") or "")[:900],
            "keywords": [kw.get("term") for kw in cached.get("keywords") or [] if kw.get("term")][:10],
            "category": cached.get("category") or "",
            "chars": doc.get("chars") or 0,
            "chunks": doc.get("chunks") or 0,
            "analysis_ready": True,
        }
    text = read_extracted_text(doc["id"])[:8000]
    digest = quick_digest(doc.get("title") or doc.get("name") or "文档", text)
    return {
        "document_id": doc["id"],
        "title": doc.get("title") or doc.get("name"),
        "one_liner": digest.get("one_liner") or "",
        "summary": digest.get("one_liner") or "",
        "keywords": digest.get("keywords") or [],
        "category": "",
        "chars": doc.get("chars") or 0,
        "chunks": doc.get("chunks") or 0,
        "analysis_ready": False,
    }


def analyze_library(library_id: str, *, force: bool = False) -> dict:
    library = registry.get_library(library_id)
    if not library:
        raise ValueError("文档库不存在")
    docs = [d for d in registry.list_documents(library_id) if d.get("status") == "ready"]
    docs = docs[: settings.LIBRARY_OVERVIEW_MAX_DOCS]
    if not docs:
        raise ValueError("当前文档库中没有已就绪的文档")
    signature = _signature(docs)

    if not force:
        cached = _read_json(library_analysis_path(library_id))
        if cached and cached.get("source_signature") == signature:
            return cached

    lock = _library_lock(library_id)
    with lock:
        if not force:
            cached = _read_json(library_analysis_path(library_id))
            if cached and cached.get("source_signature") == signature:
                return cached

        _library_state[library_id] = {"status": "processing", "error": None}
        try:
            reports: list[dict | None] = [None] * len(docs)
            with ThreadPoolExecutor(max_workers=min(3, len(docs))) as pool:
                futures = {pool.submit(_report_for_doc, doc): index for index, doc in enumerate(docs)}
                for future, index in futures.items():
                    try:
                        reports[index] = future.result()
                    except Exception as exc:  # noqa: BLE001
                        logger.warning("读取文档资料失败：%s", exc)
            reports = [r for r in reports if r]
            overview = build_library_overview(library.get("name") or "文档库", reports)
            result = {
                "library_id": library_id,
                "library_name": library.get("name"),
                **overview,
                "documents": reports,
                "stats": {
                    "documents": len(docs),
                    "chars": sum(int(d.get("chars") or 0) for d in docs),
                    "chunks": sum(int(d.get("chunks") or 0) for d in docs),
                },
                "source_signature": signature,
                "model": settings.DEEPSEEK_MODEL,
                "generated_at": utc_now(),
            }
            _atomic_write(library_analysis_path(library_id), result)
            _library_state[library_id] = {"status": "ready", "error": None}
            return result
        except Exception as exc:  # noqa: BLE001
            logger.exception("文库综述生成失败 %s", library_id)
            _library_state[library_id] = {"status": "failed", "error": str(exc)[:1000]}
            raise


def mark_library_processing(library_id: str) -> None:
    with _locks_guard:
        _library_state[library_id] = {"status": "processing", "error": None}


def get_library_overview(library_id: str) -> dict:
    docs = [d for d in registry.list_documents(library_id) if d.get("status") == "ready"]
    signature = _signature(docs)
    cached = _read_json(library_analysis_path(library_id))
    state = _library_state.get(library_id) or {}
    status = state.get("status")
    if not status:
        status = "ready" if cached else "none"
    return {
        "status": status,
        "error": state.get("error"),
        "stale": bool(cached and cached.get("source_signature") != signature),
        "analysis": cached,
    }
