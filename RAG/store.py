"""文库与文档元数据注册表（JSON 单文件，原子写入）。"""
from __future__ import annotations

import copy
import json
import logging
import os
import threading
import uuid
from datetime import datetime, timezone
from pathlib import Path

from config import settings

logger = logging.getLogger("xiwen.registry")


def utc_now() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="seconds").replace("+00:00", "Z")


def new_id() -> str:
    return uuid.uuid4().hex[:12]


class Registry:
    def __init__(self, path: Path | None = None):
        self.path = path or settings.REGISTRY_FILE
        self._lock = threading.RLock()
        self._data: dict = {"version": 1, "libraries": [], "documents": []}
        self._load()
        self._ensure_default_library()

    # ------------------------------------------------------------------ 基础
    def _load(self) -> None:
        if not self.path.exists():
            self._save()
            return
        try:
            raw = json.loads(self.path.read_text(encoding="utf-8") or "{}")
            if isinstance(raw, dict) and isinstance(raw.get("libraries"), list) and isinstance(raw.get("documents"), list):
                self._data = raw
            else:
                raise ValueError("注册表结构不正确")
        except Exception as exc:  # noqa: BLE001
            backup = self.path.with_suffix(self.path.suffix + ".broken")
            try:
                self.path.replace(backup)
                logger.error("注册表损坏，已备份到 %s：%s", backup, exc)
            except OSError:
                logger.error("注册表损坏且无法备份：%s", exc)
            self._data = {"version": 1, "libraries": [], "documents": []}
            self._save()

    def _save(self) -> None:
        self.path.parent.mkdir(parents=True, exist_ok=True)
        tmp = self.path.with_suffix(".json.tmp")
        tmp.write_text(json.dumps(self._data, ensure_ascii=False, indent=2), encoding="utf-8")
        os.replace(tmp, self.path)

    def _ensure_default_library(self) -> None:
        with self._lock:
            if not self._data["libraries"]:
                self._data["libraries"].append(
                    {
                        "id": new_id(),
                        "name": "我的文档库",
                        "description": "默认文档库",
                        "created_at": utc_now(),
                        "updated_at": utc_now(),
                    }
                )
                self._save()

    # ------------------------------------------------------------------ 文库
    def list_libraries(self) -> list[dict]:
        with self._lock:
            libraries = copy.deepcopy(self._data["libraries"])
            docs = self._data["documents"]
        result = []
        for lib in libraries:
            lib_docs = [d for d in docs if d.get("library_id") == lib["id"]]
            lib["document_count"] = len(lib_docs)
            lib["ready_count"] = sum(1 for d in lib_docs if d.get("status") == "ready")
            lib["chunk_count"] = sum(int(d.get("chunks") or 0) for d in lib_docs)
            result.append(lib)
        result.sort(key=lambda item: item.get("created_at", ""))
        return result

    def get_library(self, library_id: str) -> dict | None:
        with self._lock:
            for lib in self._data["libraries"]:
                if lib["id"] == library_id:
                    return copy.deepcopy(lib)
        return None

    def create_library(self, name: str, description: str = "") -> dict:
        name = (name or "").strip()
        if not name:
            raise ValueError("文库名称不能为空")
        if len(name) > 40:
            raise ValueError("文库名称不能超过 40 个字符")
        with self._lock:
            now = utc_now()
            library = {
                "id": new_id(),
                "name": name,
                "description": (description or "").strip()[:200],
                "created_at": now,
                "updated_at": now,
            }
            self._data["libraries"].append(library)
            self._save()
            return copy.deepcopy(library)

    def update_library(self, library_id: str, **fields) -> dict | None:
        allowed = {"name", "description"}
        with self._lock:
            for lib in self._data["libraries"]:
                if lib["id"] == library_id:
                    for key, value in fields.items():
                        if key in allowed and value is not None:
                            lib[key] = str(value).strip()[:200]
                    lib["updated_at"] = utc_now()
                    self._save()
                    return copy.deepcopy(lib)
        return None

    def delete_library(self, library_id: str) -> list[dict]:
        """删除文库并返回被删除的文档记录，由调用方清理文件。"""
        with self._lock:
            library = next((lib for lib in self._data["libraries"] if lib["id"] == library_id), None)
            if library is None:
                return []
            docs = [d for d in self._data["documents"] if d.get("library_id") == library_id]
            self._data["libraries"] = [lib for lib in self._data["libraries"] if lib["id"] != library_id]
            self._data["documents"] = [d for d in self._data["documents"] if d.get("library_id") != library_id]
            self._save()
            return copy.deepcopy(docs)

    # ------------------------------------------------------------------ 文档
    def list_documents(self, library_id: str) -> list[dict]:
        with self._lock:
            docs = [copy.deepcopy(d) for d in self._data["documents"] if d.get("library_id") == library_id]
        docs.sort(key=lambda d: d.get("created_at", ""), reverse=True)
        return docs

    def all_documents(self) -> list[dict]:
        with self._lock:
            return copy.deepcopy(self._data["documents"])

    def get_document(self, doc_id: str) -> dict | None:
        with self._lock:
            for doc in self._data["documents"]:
                if doc["id"] == doc_id:
                    return copy.deepcopy(doc)
        return None

    def find_by_sha(self, library_id: str, sha256: str) -> dict | None:
        with self._lock:
            for doc in self._data["documents"]:
                if doc.get("library_id") == library_id and doc.get("sha256") == sha256:
                    return copy.deepcopy(doc)
        return None

    def add_document(self, doc: dict) -> dict:
        with self._lock:
            doc.setdefault("created_at", utc_now())
            doc.setdefault("updated_at", utc_now())
            self._data["documents"].append(doc)
            self._save()
            return copy.deepcopy(doc)

    def update_document(self, doc_id: str, **fields) -> dict | None:
        with self._lock:
            for doc in self._data["documents"]:
                if doc["id"] == doc_id:
                    doc.update(fields)
                    doc["updated_at"] = utc_now()
                    self._save()
                    return copy.deepcopy(doc)
        return None

    def remove_document(self, doc_id: str) -> dict | None:
        with self._lock:
            for index, doc in enumerate(self._data["documents"]):
                if doc["id"] == doc_id:
                    removed = self._data["documents"].pop(index)
                    self._save()
                    return copy.deepcopy(removed)
        return None

    # ------------------------------------------------------------------ 统计
    def stats(self) -> dict:
        with self._lock:
            docs = self._data["documents"]
            libraries = self._data["libraries"]
        return {
            "libraries": len(libraries),
            "documents": len(docs),
            "ready": sum(1 for d in docs if d.get("status") == "ready"),
            "processing": sum(1 for d in docs if d.get("status") in {"processing", "indexing"}),
            "failed": sum(1 for d in docs if d.get("status") == "failed"),
            "chunks": sum(int(d.get("chunks") or 0) for d in docs),
            "chars": sum(int(d.get("chars") or 0) for d in docs),
        }

    def incompatible_documents(self, current_key: str) -> int:
        with self._lock:
            docs = self._data["documents"]
        return sum(
            1
            for d in docs
            if d.get("status") == "ready" and d.get("embedding_key") and d.get("embedding_key") != current_key
        )


def resolve_doc_path(doc: dict) -> Path:
    path = (settings.BASE_DIR / doc["path"]).resolve()
    data_root = settings.DATA_DIR.resolve()
    if data_root not in path.parents and path != data_root:
        raise ValueError("文档路径越界")
    return path


registry = Registry()
