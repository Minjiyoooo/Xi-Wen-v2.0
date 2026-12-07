"""析文 · HTTP API。"""
from __future__ import annotations

import asyncio
import hashlib
import json
import logging
import mimetypes
import re
from pathlib import Path

from fastapi import APIRouter, BackgroundTasks, File, HTTPException, Query, UploadFile
from fastapi.responses import FileResponse, StreamingResponse

from config import settings
from LLM.agent import run_agent
from RAG.embeddings import embedding_status
from RAG.ingest import delete_document_files, process_document, reindex_document
from RAG.retriever import search as rag_search
from RAG.store import new_id, registry, resolve_doc_path
from server.schemas import (
    AnalyzeRequest,
    ChatRequest,
    LibraryCreate,
    LibraryUpdate,
    ReindexRequest,
    SearchRequest,
)
from Tools.analysis_service import (
    analyze_document,
    analyze_library,
    get_analysis,
    get_library_overview,
    invalidate_library,
    mark_library_processing,
)

logger = logging.getLogger("xiwen.api")
router = APIRouter(prefix="/api")


# --------------------------------------------------------------------------- 工具函数
def _library_or_404(library_id: str) -> dict:
    library = registry.get_library(library_id)
    if not library:
        raise HTTPException(status_code=404, detail="文档库不存在")
    return library


def _doc_or_404(doc_id: str) -> dict:
    doc = registry.get_document(doc_id)
    if not doc:
        raise HTTPException(status_code=404, detail="文档不存在")
    return doc


def _safe_filename(name: str | None) -> str:
    name = Path(name or "").name
    name = re.sub(r'[\x00-\x1f<>:"/\\|?*]', "_", name).strip().strip(".")
    if not name:
        name = "未命名文档"
    if len(name) > 180:
        suffix = Path(name).suffix[:20]
        name = name[: 180 - len(suffix)] + suffix
    return name


def _scope(library_id: str, document_ids: list[str] | None) -> tuple[dict, list[dict], str]:
    library = _library_or_404(library_id)
    all_docs = registry.list_documents(library_id)
    ready = [doc for doc in all_docs if doc.get("status") == "ready"]
    if document_ids:
        known = {doc["id"] for doc in all_docs}
        unknown = [doc_id for doc_id in document_ids if doc_id not in known]
        if unknown:
            raise HTTPException(status_code=400, detail=f"以下文档不属于该文库：{', '.join(unknown)}")
        wanted = set(document_ids)
        selected = [doc for doc in ready if doc["id"] in wanted]
        pending = len(wanted) - len(selected)
        label = f"已选 {len(selected)} 篇文档（文档库《{library['name']}》）"
        if pending:
            label += f"，另有 {pending} 篇尚未就绪"
        return library, selected, label
    return library, ready, f"文档库《{library['name']}》全部文档（{len(ready)} 篇）"


def _sse(event: str, payload: dict) -> str:
    return f"event: {event}\ndata: {json.dumps(payload, ensure_ascii=False)}\n\n"


def _doc_analysis_task(doc_id: str, force: bool) -> None:
    try:
        analyze_document(doc_id, force=force)
    except Exception:  # noqa: BLE001
        logger.exception("后台文档分析失败 %s", doc_id)


def _library_analysis_task(library_id: str, force: bool) -> None:
    try:
        analyze_library(library_id, force=force)
    except Exception:  # noqa: BLE001
        logger.exception("后台文库分析失败 %s", library_id)


# --------------------------------------------------------------------------- 健康检查
@router.get("/health")
def health() -> dict:
    stats = registry.stats()
    embedding = embedding_status()
    current_key = embedding.get("key") or ""
    incompatible = registry.incompatible_documents(current_key) if current_key else 0
    warnings: list[str] = []
    if not settings.llm_configured:
        warnings.append("尚未配置 DEEPSEEK_API_KEY，智能问答与文档分析不可用。")
    if embedding.get("notice"):
        warnings.append(embedding["notice"])
    if incompatible:
        warnings.append(
            f"有 {incompatible} 篇文档的向量索引与当前嵌入模型不一致，可重建索引后恢复语义检索。"
        )
    return {
        "status": "ok" if settings.llm_configured else "degraded",
        "app": settings.APP_NAME,
        "version": settings.VERSION,
        "model": settings.DEEPSEEK_MODEL,
        "llm": {
            "configured": settings.llm_configured,
            "base_url": settings.DEEPSEEK_BASE_URL,
            "model": settings.DEEPSEEK_MODEL,
            "thinking": settings.DEEPSEEK_THINKING,
        },
        "embedding": {**embedding, "incompatible_documents": incompatible},
        "stats": stats,
        "limits": {
            "upload_max_mb": settings.UPLOAD_MAX_MB,
            "supported_extensions": sorted(settings.SUPPORTED_EXTENSIONS),
            "chunk_size": settings.CHUNK_SIZE,
            "chunk_overlap": settings.CHUNK_OVERLAP,
        },
        "warnings": warnings,
    }


# --------------------------------------------------------------------------- 文库
@router.get("/libraries")
def list_libraries() -> dict:
    return {"libraries": registry.list_libraries()}


@router.post("/libraries", status_code=201)
def create_library(payload: LibraryCreate) -> dict:
    name = payload.name.strip()
    if any(lib["name"] == name for lib in registry.list_libraries()):
        raise HTTPException(status_code=409, detail="已存在同名文档库")
    try:
        library = registry.create_library(name, payload.description)
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    return {"library": library}


@router.patch("/libraries/{library_id}")
def update_library(library_id: str, payload: LibraryUpdate) -> dict:
    _library_or_404(library_id)
    if payload.name is not None:
        name = payload.name.strip()
        if any(lib["name"] == name and lib["id"] != library_id for lib in registry.list_libraries()):
            raise HTTPException(status_code=409, detail="已存在同名文档库")
    library = registry.update_library(
        library_id,
        name=payload.name.strip() if payload.name is not None else None,
        description=payload.description,
    )
    return {"library": library}


@router.delete("/libraries/{library_id}")
def delete_library(library_id: str) -> dict:
    library = _library_or_404(library_id)
    if len(registry.list_libraries()) <= 1:
        raise HTTPException(status_code=400, detail="至少需要保留一个文档库")
    docs = registry.delete_library(library_id)
    for doc in docs:
        delete_document_files(doc)
    invalidate_library(library_id)
    try:
        upload_dir = settings.UPLOAD_DIR / library_id
        if upload_dir.exists() and not any(upload_dir.iterdir()):
            upload_dir.rmdir()
    except OSError:
        pass
    return {"ok": True, "library": library, "deleted_documents": len(docs)}


@router.get("/libraries/{library_id}/documents")
def list_documents(library_id: str) -> dict:
    library = _library_or_404(library_id)
    docs = registry.list_documents(library_id)
    return {
        "library": library,
        "documents": docs,
        "stats": {
            "documents": len(docs),
            "ready": sum(1 for d in docs if d.get("status") == "ready"),
            "processing": sum(1 for d in docs if d.get("status") in {"processing", "indexing"}),
            "failed": sum(1 for d in docs if d.get("status") == "failed"),
            "chunks": sum(int(d.get("chunks") or 0) for d in docs),
            "chars": sum(int(d.get("chars") or 0) for d in docs),
        },
    }


# --------------------------------------------------------------------------- 上传
@router.post("/libraries/{library_id}/documents", status_code=202)
async def upload_documents(
    library_id: str,
    background_tasks: BackgroundTasks,
    files: list[UploadFile] = File(...),
) -> dict:
    library = _library_or_404(library_id)
    if len(files) > settings.UPLOAD_MAX_FILES:
        raise HTTPException(status_code=400, detail=f"单次最多上传 {settings.UPLOAD_MAX_FILES} 个文件")

    added: list[dict] = []
    errors: list[dict] = []
    upload_dir = settings.UPLOAD_DIR / library_id
    upload_dir.mkdir(parents=True, exist_ok=True)

    for upload in files:
        original_name = _safe_filename(upload.filename)
        ext = Path(original_name).suffix.lower()
        if ext not in settings.SUPPORTED_EXTENSIONS:
            errors.append(
                {
                    "filename": original_name,
                    "error": "不支持的文件类型，仅支持 " + "、".join(sorted(settings.SUPPORTED_EXTENSIONS)),
                }
            )
            continue
        try:
            data = await upload.read()
        except Exception as exc:  # noqa: BLE001
            errors.append({"filename": original_name, "error": f"读取文件失败：{exc}"})
            continue
        finally:
            try:
                await upload.close()
            except Exception:
                pass

        if not data:
            errors.append({"filename": original_name, "error": "文件为空"})
            continue
        if len(data) > settings.max_upload_bytes:
            errors.append(
                {"filename": original_name, "error": f"文件超过 {settings.UPLOAD_MAX_MB}MB 限制"}
            )
            continue

        sha256 = hashlib.sha256(data).hexdigest()
        duplicate = registry.find_by_sha(library_id, sha256)
        if duplicate:
            errors.append(
                {"filename": original_name, "error": f"文档已存在：《{duplicate.get('title')}》"}
            )
            continue

        doc_id = new_id()
        stored_path = upload_dir / f"{doc_id}{ext}"
        try:
            await asyncio.to_thread(stored_path.write_bytes, data)
        except Exception as exc:  # noqa: BLE001
            errors.append({"filename": original_name, "error": f"保存文件失败：{exc}"})
            continue

        title = Path(original_name).stem.strip()[:200] or "未命名文档"
        try:
            relative = stored_path.resolve().relative_to(settings.BASE_DIR).as_posix()
        except ValueError:
            relative = str(stored_path)
        record = {
            "id": doc_id,
            "library_id": library_id,
            "name": original_name,
            "title": title,
            "ext": ext,
            "size": len(data),
            "sha256": sha256,
            "path": relative,
            "status": "processing",
            "stage": "排队处理",
            "progress": 0,
            "error": None,
            "chars": 0,
            "pages": 0,
            "chunks": 0,
            "warnings": [],
            "doc_meta": {},
            "embedding_provider": "",
            "embedding_model": "",
            "embedding_key": "",
            "embedding_dim": 0,
            "analysis_status": "none",
            "analysis_error": None,
        }
        try:
            record = registry.add_document(record)
        except Exception as exc:  # noqa: BLE001
            try:
                stored_path.unlink(missing_ok=True)
            except OSError:
                pass
            errors.append({"filename": original_name, "error": f"注册文档失败：{exc}"})
            continue
        background_tasks.add_task(process_document, doc_id)
        added.append(record)

    if added:
        invalidate_library(library_id)
    return {
        "library": library,
        "documents": added,
        "errors": errors,
        "message": f"已接收 {len(added)} 个文件，正在后台解析与索引。",
    }


# --------------------------------------------------------------------------- 文档
@router.get("/documents/{doc_id}")
def get_document(doc_id: str) -> dict:
    doc = _doc_or_404(doc_id)
    library = registry.get_library(doc["library_id"])
    cached = get_analysis(doc_id)
    embedding = embedding_status()
    return {
        "document": doc,
        "library": library,
        "analysis": cached,
        "analysis_status": doc.get("analysis_status") or ("ready" if cached else "none"),
        "analysis_error": doc.get("analysis_error"),
        "embedding_match": bool(embedding.get("key") and doc.get("embedding_key") == embedding.get("key")),
    }


@router.delete("/documents/{doc_id}")
def delete_document(doc_id: str) -> dict:
    doc = _doc_or_404(doc_id)
    delete_document_files(doc)
    registry.remove_document(doc_id)
    invalidate_library(doc["library_id"])
    return {"ok": True, "document": doc}


@router.get("/documents/{doc_id}/file")
def download_document(doc_id: str) -> FileResponse:
    doc = _doc_or_404(doc_id)
    try:
        path = resolve_doc_path(doc)
    except ValueError as exc:
        raise HTTPException(status_code=400, detail="文档路径异常") from exc
    if not path.exists():
        raise HTTPException(status_code=404, detail="原始文件不存在")
    media_type = mimetypes.guess_type(doc.get("name", ""))[0] or "application/octet-stream"
    return FileResponse(path, media_type=media_type, filename=doc.get("name") or path.name)


@router.get("/documents/{doc_id}/chunks")
def list_chunks(
    doc_id: str,
    offset: int = Query(default=0, ge=0),
    limit: int = Query(default=50, ge=1, le=200),
) -> dict:
    _doc_or_404(doc_id)
    from chunks.store import load_chunks

    chunks = load_chunks(doc_id)
    return {
        "total": len(chunks),
        "items": chunks[offset : offset + limit],
    }


@router.get("/documents/{doc_id}/chunks/{chunk_index}")
def get_chunk(doc_id: str, chunk_index: int) -> dict:
    _doc_or_404(doc_id)
    from chunks.store import get_chunk as load_one

    chunk = load_one(doc_id, chunk_index)
    if not chunk:
        raise HTTPException(status_code=404, detail="分块不存在")
    return {"chunk": chunk}


# --------------------------------------------------------------------------- 文档分析
@router.post("/documents/{doc_id}/analyze", status_code=202)
def analyze_document_endpoint(
    doc_id: str,
    background_tasks: BackgroundTasks,
    payload: AnalyzeRequest | None = None,
) -> dict:
    doc = _doc_or_404(doc_id)
    if doc.get("status") != "ready":
        raise HTTPException(status_code=409, detail="文档尚未完成解析")
    force = bool(payload.force) if payload else False
    if not force:
        cached = get_analysis(doc_id)
        if cached:
            return {"status": "ready", "analysis": cached}
        if doc.get("analysis_status") == "processing":
            return {"status": "processing"}
    registry.update_document(doc_id, analysis_status="processing", analysis_error=None)
    background_tasks.add_task(_doc_analysis_task, doc_id, force)
    return {"status": "processing"}


@router.get("/documents/{doc_id}/analysis")
def get_document_analysis(doc_id: str) -> dict:
    doc = _doc_or_404(doc_id)
    cached = get_analysis(doc_id)
    status = doc.get("analysis_status") or ("ready" if cached else "none")
    if cached and status == "none":
        status = "ready"
    return {
        "status": status,
        "error": doc.get("analysis_error"),
        "analysis": cached,
    }


# --------------------------------------------------------------------------- 文库分析
@router.post("/libraries/{library_id}/analysis", status_code=202)
def analyze_library_endpoint(
    library_id: str,
    background_tasks: BackgroundTasks,
    payload: AnalyzeRequest | None = None,
) -> dict:
    _library_or_404(library_id)
    ready = [d for d in registry.list_documents(library_id) if d.get("status") == "ready"]
    if not ready:
        raise HTTPException(status_code=409, detail="当前文档库中没有已就绪的文档")
    force = bool(payload.force) if payload else False
    state = get_library_overview(library_id)
    if not force:
        if state["status"] == "processing":
            return {"status": "processing"}
        if state["status"] == "ready" and not state.get("stale"):
            return {"status": "ready", "analysis": state.get("analysis")}
    mark_library_processing(library_id)
    background_tasks.add_task(_library_analysis_task, library_id, force)
    return {"status": "processing"}


@router.get("/libraries/{library_id}/analysis")
def get_library_analysis(library_id: str) -> dict:
    _library_or_404(library_id)
    return get_library_overview(library_id)


# --------------------------------------------------------------------------- 检索与重建索引
@router.post("/search")
def search_endpoint(payload: SearchRequest) -> dict:
    _, docs, _ = _scope(payload.library_id, payload.document_ids)
    outcome = rag_search(
        payload.query,
        library_id=payload.library_id,
        doc_ids=[doc["id"] for doc in docs],
        top_k=payload.top_k,
    )
    return {
        "results": [
            {
                **result.to_source(),
                "text": result.text,
                "bm25_score": round(result.bm25_score, 4),
                "vector_score": round(result.vector_score, 4),
            }
            for result in outcome.results
        ],
        "warnings": outcome.warnings,
        "vector_used": outcome.vector_used,
        "documents": outcome.documents,
        "chunks": outcome.total_chunks,
    }


@router.post("/reindex")
def reindex_endpoint(payload: ReindexRequest, background_tasks: BackgroundTasks) -> dict:
    if payload.document_ids:
        docs = [registry.get_document(doc_id) for doc_id in payload.document_ids]
        docs = [doc for doc in docs if doc and doc.get("status") == "ready"]
    elif payload.library_id:
        _library_or_404(payload.library_id)
        docs = [d for d in registry.list_documents(payload.library_id) if d.get("status") == "ready"]
    else:
        docs = [d for d in registry.all_documents() if d.get("status") == "ready"]

    current_key = embedding_status().get("key") or ""
    if not payload.force:
        docs = [doc for doc in docs if doc.get("embedding_key") != current_key]
    for doc in docs:
        background_tasks.add_task(reindex_document, doc["id"])
        invalidate_library(doc["library_id"])
    return {
        "queued": len(docs),
        "documents": [doc["id"] for doc in docs],
        "embedding": embedding_status(),
    }


# --------------------------------------------------------------------------- 对话
@router.post("/chat/stream")
async def chat_stream(payload: ChatRequest) -> StreamingResponse:
    question = payload.message.strip()
    if not question:
        raise HTTPException(status_code=400, detail="问题不能为空")
    library, documents, scope_label = _scope(payload.library_id, payload.document_ids)
    history = [message.model_dump() for message in payload.history]
    all_ready_ids = {
        doc["id"]
        for doc in registry.list_documents(library["id"])
        if doc.get("status") == "ready"
    }
    scope_is_all = {doc["id"] for doc in documents} == all_ready_ids

    # 用队列把 Agent 的事件实时转发给 SSE 客户端
    queue: asyncio.Queue[str | None] = asyncio.Queue()

    async def _emit_queued(event: str, data: dict) -> None:
        await queue.put(_sse(event, data))

    async def producer():
        try:
            await run_agent(
                question=question,
                history=history,
                library=library,
                documents=documents,
                scope_label=scope_label,
                scope_is_all=scope_is_all,
                emit=_emit_queued,
            )
        except asyncio.CancelledError:
            raise
        except Exception as exc:  # noqa: BLE001
            logger.exception("对话流异常")
            await queue.put(_sse("error", {"message": f"对话失败：{exc}"}))
        finally:
            await queue.put(None)

    async def consumer():
        task = asyncio.create_task(producer())
        try:
            while True:
                item = await queue.get()
                if item is None:
                    break
                yield item
        finally:
            if not task.done():
                task.cancel()
            try:
                await task
            except (asyncio.CancelledError, Exception):
                pass

    return StreamingResponse(
        consumer(),
        media_type="text/event-stream",
        headers={
            "Cache-Control": "no-cache, no-transform",
            "X-Accel-Buffering": "no",
            "Connection": "keep-alive",
        },
    )
