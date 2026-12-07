"""API 请求模型。"""
from __future__ import annotations

from typing import Literal

from pydantic import BaseModel, Field


class LibraryCreate(BaseModel):
    name: str = Field(min_length=1, max_length=40)
    description: str = Field(default="", max_length=200)


class LibraryUpdate(BaseModel):
    name: str | None = Field(default=None, min_length=1, max_length=40)
    description: str | None = Field(default=None, max_length=200)


class AnalyzeRequest(BaseModel):
    force: bool = False


class SearchRequest(BaseModel):
    query: str = Field(min_length=1, max_length=2000)
    library_id: str
    document_ids: list[str] | None = None
    top_k: int = Field(default=6, ge=1, le=20)


class HistoryMessage(BaseModel):
    role: Literal["user", "assistant"]
    content: str = Field(max_length=12000)


class ChatRequest(BaseModel):
    message: str = Field(min_length=1, max_length=8000)
    library_id: str
    document_ids: list[str] | None = None
    history: list[HistoryMessage] = Field(default_factory=list, max_length=30)


class ReindexRequest(BaseModel):
    library_id: str | None = None
    document_ids: list[str] | None = None
    force: bool = False
