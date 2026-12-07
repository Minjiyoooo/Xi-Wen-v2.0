"""Agent 工具基础设施：上下文、工具描述与结果。"""
from __future__ import annotations

import re
import threading
from dataclasses import dataclass, field
from typing import Any, Callable

from RAG.retriever import clean_snippet


@dataclass
class ToolOutcome:
    content: str
    summary: str = ""
    ok: bool = True
    label: str = ""
    extra: dict[str, Any] = field(default_factory=dict)


@dataclass
class ToolContext:
    """一次对话请求内的工具上下文；同时收集可被引用的来源。"""

    library_id: str
    library_name: str
    documents: list[dict]
    scope_is_all: bool = True
    sources: list[dict] = field(default_factory=list)
    _source_index: dict[str, str] = field(default_factory=dict)
    _lock: threading.RLock = field(default_factory=threading.RLock)

    def get_document(self, identifier: str) -> dict | None:
        identifier = (identifier or "").strip()
        if not identifier:
            return None
        for doc in self.documents:
            if doc["id"] == identifier:
                return doc
        # 容错：模型可能传标题或文件名
        lowered = identifier.lower()
        matches = [
            doc
            for doc in self.documents
            if (doc.get("title") or "").lower() == lowered
            or (doc.get("name") or "").lower() == lowered
        ]
        if len(matches) == 1:
            return matches[0]
        # 去掉书名号/引号后再试
        cleaned = re.sub(r"[《》\"“”'']", "", identifier).strip().lower()
        matches = [
            doc
            for doc in self.documents
            if (doc.get("title") or "").lower() == cleaned
            or (doc.get("name") or "").lower() == cleaned
        ]
        return matches[0] if len(matches) == 1 else None

    def add_source(
        self,
        *,
        kind: str,
        title: str,
        snippet: str,
        document_id: str | None = None,
        chunk_index: int | None = None,
        page: int | None = None,
        heading: str | None = None,
        score: float | None = None,
        dedupe: str | None = None,
    ) -> str:
        key = dedupe or f"{kind}:{document_id}:{chunk_index}"
        with self._lock:
            existing = self._source_index.get(key)
            if existing:
                return existing
            source_id = f"S{len(self.sources) + 1}"
            text = clean_snippet(snippet or "", 320)
            self.sources.append(
                {
                    "id": source_id,
                    "kind": kind,
                    "document_id": document_id,
                    "document_title": title,
                    "chunk_index": chunk_index,
                    "page": page,
                    "heading": heading,
                    "snippet": text,
                    "score": score,
                }
            )
            self._source_index[key] = source_id
            return source_id


@dataclass
class Tool:
    name: str
    label: str
    description: str
    parameters: dict[str, Any]
    handler: Callable[[dict[str, Any], ToolContext], ToolOutcome]

    def schema(self) -> dict[str, Any]:
        return {
            "type": "function",
            "function": {
                "name": self.name,
                "description": self.description,
                "parameters": self.parameters,
            },
        }
