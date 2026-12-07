"""析文 · 全局配置与路径管理。"""
from __future__ import annotations

import os
from pathlib import Path

from dotenv import load_dotenv

BASE_DIR = Path(__file__).resolve().parent
load_dotenv(BASE_DIR / ".env", override=False)


def _env(key: str, default: str = "") -> str:
    return (os.getenv(key) or default).strip()


def _env_int(key: str, default: int) -> int:
    raw = _env(key, str(default))
    try:
        return int(raw)
    except ValueError:
        return default


def _env_float(key: str, default: float) -> float:
    raw = _env(key, str(default))
    try:
        return float(raw)
    except ValueError:
        return default


def _env_bool(key: str, default: bool) -> bool:
    raw = _env(key, "true" if default else "false").lower()
    return raw in {"1", "true", "yes", "on"}


class Settings:
    # ---------- 基础信息 ----------
    APP_NAME = "析文"
    APP_EN_NAME = "XiWen"
    VERSION = "1.0.0"
    BASE_DIR = BASE_DIR

    # ---------- Web 服务 ----------
    HOST = _env("HOST", "127.0.0.1")
    PORT = _env_int("PORT", 8000)
    DEBUG = _env_bool("DEBUG", False)
    CORS_ORIGINS = [o.strip() for o in _env("CORS_ORIGINS", "").split(",") if o.strip()]

    # ---------- LLM ----------
    DEEPSEEK_API_KEY = _env("DEEPSEEK_API_KEY")
    DEEPSEEK_BASE_URL = _env("DEEPSEEK_BASE_URL", "https://api.deepseek.com")
    DEEPSEEK_MODEL = _env("DEEPSEEK_MODEL", "deepseek-flash") or "deepseek-flash"
    DEEPSEEK_THINKING = _env("DEEPSEEK_THINKING", "enabled").lower()  # enabled | disabled
    DEEPSEEK_EFFORT = _env("DEEPSEEK_EFFORT", "")  # 留空使用服务端默认；可选 low / high / max
    LLM_TIMEOUT = _env_float("LLM_TIMEOUT", 180.0)
    LLM_MAX_RETRIES = _env_int("LLM_MAX_RETRIES", 3)
    CHAT_MAX_TOKENS = _env_int("CHAT_MAX_TOKENS", 4096)
    ANALYSIS_MAX_TOKENS = _env_int("ANALYSIS_MAX_TOKENS", 4096)
    LLM_TEMPERATURE = _env_float("LLM_TEMPERATURE", 0.4)

    # ---------- 嵌入模型 ----------
    # auto: 有 API Key 时用 API，否则退回本地离线向量；也可强制 api / local。
    EMBEDDING_PROVIDER = _env("EMBEDDING_PROVIDER", "auto").lower()
    EMBEDDING_API_KEY = (
        _env("EMBEDDING_API_KEY")
        or _env("BGE_M3_API_KEY")
        or _env("SILICONFLOW_API_KEY")
    )
    EMBEDDING_BASE_URL = _env("EMBEDDING_BASE_URL", "https://api.siliconflow.cn/v1").rstrip("/")
    EMBEDDING_MODEL = _env("EMBEDDING_MODEL", "BAAI/bge-m3")
    EMBEDDING_BATCH_SIZE = _env_int("EMBEDDING_BATCH_SIZE", 16)
    EMBEDDING_TIMEOUT = _env_float("EMBEDDING_TIMEOUT", 90.0)
    LOCAL_EMBEDDING_DIM = _env_int("LOCAL_EMBEDDING_DIM", 1024)

    # ---------- 文档处理 ----------
    UPLOAD_MAX_MB = _env_int("UPLOAD_MAX_MB", 50)
    UPLOAD_MAX_FILES = _env_int("UPLOAD_MAX_FILES", 10)
    CHUNK_SIZE = _env_int("CHUNK_SIZE", 800)
    CHUNK_OVERLAP = _env_int("CHUNK_OVERLAP", 120)
    SUPPORTED_EXTENSIONS = {".doc", ".docx", ".pdf", ".txt", ".md", ".markdown"}

    # ---------- 检索 ----------
    RETRIEVAL_TOP_K = _env_int("RETRIEVAL_TOP_K", 6)
    RETRIEVAL_CANDIDATES = _env_int("RETRIEVAL_CANDIDATES", 40)
    BM25_WEIGHT = _env_float("BM25_WEIGHT", 0.45)
    VECTOR_WEIGHT = _env_float("VECTOR_WEIGHT", 0.55)
    BM25_K1 = _env_float("BM25_K1", 1.5)
    BM25_B = _env_float("BM25_B", 0.75)
    RRF_K = _env_int("RRF_K", 60)

    # ---------- Agent ----------
    AGENT_MAX_ROUNDS = _env_int("AGENT_MAX_ROUNDS", 6)
    AGENT_HISTORY_MESSAGES = _env_int("AGENT_HISTORY_MESSAGES", 10)
    TOOL_RESULT_MAX_CHARS = _env_int("TOOL_RESULT_MAX_CHARS", 14000)

    # ---------- 分析 ----------
    ANALYSIS_SINGLE_PASS_CHARS = _env_int("ANALYSIS_SINGLE_PASS_CHARS", 60_000)
    ANALYSIS_MAP_CHARS = _env_int("ANALYSIS_MAP_CHARS", 18_000)
    ANALYSIS_MAX_MAP_WINDOWS = _env_int("ANALYSIS_MAX_MAP_WINDOWS", 24)
    LIBRARY_OVERVIEW_MAX_DOCS = _env_int("LIBRARY_OVERVIEW_MAX_DOCS", 20)

    # ---------- 数据路径 ----------
    DATA_DIR = BASE_DIR / "data"
    UPLOAD_DIR = DATA_DIR / "uploads"
    EXTRACTED_DIR = DATA_DIR / "extracted"
    CHUNK_DATA_DIR = DATA_DIR / "chunks"
    VECTOR_DIR = DATA_DIR / "vectors"
    ANALYSIS_DIR = DATA_DIR / "analyses"
    REGISTRY_FILE = DATA_DIR / "registry.json"
    WEB_DIR = BASE_DIR / "web"

    @property
    def max_upload_bytes(self) -> int:
        return self.UPLOAD_MAX_MB * 1024 * 1024

    @property
    def llm_configured(self) -> bool:
        return bool(self.DEEPSEEK_API_KEY)

    def ensure_dirs(self) -> None:
        for path in (
            self.DATA_DIR,
            self.UPLOAD_DIR,
            self.EXTRACTED_DIR,
            self.CHUNK_DATA_DIR,
            self.VECTOR_DIR,
            self.ANALYSIS_DIR,
        ):
            path.mkdir(parents=True, exist_ok=True)


settings = Settings()
settings.ensure_dirs()
