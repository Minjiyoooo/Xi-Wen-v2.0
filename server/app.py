"""FastAPI 应用入口。"""
from __future__ import annotations

import logging
from contextlib import asynccontextmanager

from fastapi import FastAPI
from fastapi.middleware.cors import CORSMiddleware
from fastapi.staticfiles import StaticFiles

from config import settings
from RAG.embeddings import embedding_status
from RAG.store import registry
from Tools.analysis_service import analysis_path
from server.routes import router

logger = logging.getLogger("xiwen.app")


def _reconcile_stale_state() -> None:
    """服务重启后修正停留在中间状态的文档与分析任务。"""
    for doc in registry.all_documents():
        updates: dict = {}
        status = doc.get("status")
        if status == "processing":
            updates.update(
                {
                    "status": "failed",
                    "stage": "处理失败",
                    "progress": 0,
                    "error": "服务重启导致处理中断，请删除该文档后重新上传。",
                }
            )
        elif status == "indexing":
            updates.update(
                {
                    "status": "ready",
                    "stage": "已就绪",
                    "progress": 100,
                    "error": None,
                    "warnings": list(doc.get("warnings") or [])
                    + ["上次重建索引被中断，向量可能仍是旧模型生成的，建议重新重建索引。"],
                }
            )
        if doc.get("analysis_status") == "processing":
            if analysis_path(doc["id"]).exists():
                updates["analysis_status"] = "ready"
            else:
                updates.update(
                    {
                        "analysis_status": "failed",
                        "analysis_error": "服务重启导致分析中断，请重新生成。",
                    }
                )
        elif doc.get("analysis_status") == "ready" and not analysis_path(doc["id"]).exists():
            updates["analysis_status"] = "none"
        if updates:
            registry.update_document(doc["id"], **updates)


@asynccontextmanager
async def lifespan(app: FastAPI):
    _reconcile_stale_state()
    stats = registry.stats()
    embedding = embedding_status()
    logger.info(
        "析文启动 | 模型=%s | 嵌入=%s(%s) | 文档=%s | 分块=%s",
        settings.DEEPSEEK_MODEL,
        embedding.get("model"),
        embedding.get("provider"),
        stats.get("documents"),
        stats.get("chunks"),
    )
    yield


app = FastAPI(
    title="析文 · 文档智能分析 Agent",
    description="上传文档，生成摘要与关键词，并与文档对话。",
    version=settings.VERSION,
    lifespan=lifespan,
)

if settings.CORS_ORIGINS:
    app.add_middleware(
        CORSMiddleware,
        allow_origins=settings.CORS_ORIGINS,
        allow_credentials=True,
        allow_methods=["*"],
        allow_headers=["*"],
    )

app.include_router(router)
app.mount("/", StaticFiles(directory=str(settings.WEB_DIR), html=True), name="web")
