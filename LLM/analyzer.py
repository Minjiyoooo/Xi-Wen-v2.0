"""文档摘要 / 关键词 / 文库综述的 LLM 分析器。"""
from __future__ import annotations

import logging
import math
from concurrent.futures import ThreadPoolExecutor, as_completed
from typing import Any

from LLM.client import chat_json
from LLM.prompts import (
    ANALYSIS_SYSTEM_PROMPT,
    analysis_map_prompt,
    analysis_reduce_prompt,
    analysis_single_prompt,
    library_overview_prompt,
    quick_digest_prompt,
)
from config import settings

logger = logging.getLogger("xiwen.analyzer")


def _as_str(value: Any, limit: int = 4000) -> str:
    if value is None:
        return ""
    if isinstance(value, (list, tuple)):
        value = "；".join(str(item) for item in value)
    return str(value).strip()[:limit]


def _as_list(value: Any, limit: int = 10, item_limit: int = 400) -> list[str]:
    if value is None:
        return []
    if isinstance(value, str):
        value = [value]
    if not isinstance(value, (list, tuple)):
        return []
    result: list[str] = []
    seen: set[str] = set()
    for item in value:
        text = _as_str(item, item_limit)
        if not text:
            continue
        key = text.lower()
        if key in seen:
            continue
        seen.add(key)
        result.append(text)
        if len(result) >= limit:
            break
    return result


def _normalize_keywords(value: Any, limit: int = 12) -> list[dict]:
    items: list[tuple[str, float | None]] = []
    if isinstance(value, dict):
        for term, weight in value.items():
            try:
                w = float(weight)
            except (TypeError, ValueError):
                w = None
            items.append((str(term), w))
    elif isinstance(value, (list, tuple)):
        for item in value:
            if isinstance(item, str):
                items.append((item, None))
            elif isinstance(item, dict):
                term = item.get("term") or item.get("keyword") or item.get("word") or item.get("name")
                if not term:
                    continue
                weight = item.get("weight", item.get("score"))
                try:
                    w = float(weight) if weight is not None else None
                except (TypeError, ValueError):
                    w = None
                items.append((str(term), w))
    result: list[dict] = []
    seen: set[str] = set()
    for index, (term, weight) in enumerate(items):
        term = " ".join(term.split()).strip(" ,，。;；")
        if not term or len(term) > 30:
            continue
        key = term.lower()
        if key in seen:
            continue
        seen.add(key)
        if weight is None:
            weight = max(0.2, 1.0 - 0.07 * index)
        elif weight > 1:
            weight = weight / 100 if weight <= 100 else 1.0
        weight = round(max(0.05, min(1.0, float(weight))), 2)
        result.append({"term": term, "weight": weight})
    result.sort(key=lambda item: item["weight"], reverse=True)
    return result[:limit]


def _normalize_entities(value: Any) -> dict[str, list[str]]:
    entities = {"people": [], "organizations": [], "locations": [], "dates": []}
    if not isinstance(value, dict):
        return entities
    aliases = {
        "people": ["people", "persons", "person", "人物", "人名"],
        "organizations": ["organizations", "orgs", "organization", "组织", "机构", "公司"],
        "locations": ["locations", "places", "location", "地点", "地区"],
        "dates": ["dates", "date", "时间", "日期"],
    }
    for key, names in aliases.items():
        for name in names:
            if name in value:
                entities[key] = _as_list(value[name], limit=12, item_limit=60)
                break
    return entities


def normalize_analysis(raw: dict, *, method: str = "single") -> dict:
    summary = _as_str(raw.get("summary", raw.get("摘要")), 4000)
    key_points = _as_list(raw.get("key_points", raw.get("要点")), limit=8, item_limit=400)
    one_liner = _as_str(raw.get("one_liner", raw.get("一句话概括")), 160)
    if not summary and key_points:
        summary = "；".join(key_points)[:1200]
    if not one_liner:
        one_liner = (summary.split("。")[0][:80] + "。") if summary else ""
    category = _as_str(raw.get("category", raw.get("类别")), 30) or "其他"
    return {
        "one_liner": one_liner,
        "summary": summary,
        "keywords": _normalize_keywords(raw.get("keywords")),
        "key_points": key_points,
        "category": category,
        "entities": _normalize_entities(raw.get("entities")),
        "method": method,
    }


def _windows(text: str, size: int, max_windows: int) -> list[str]:
    if len(text) <= size:
        return [text]
    size = max(size, math.ceil(len(text) / max_windows))
    windows: list[str] = []
    start = 0
    while start < len(text):
        end = min(len(text), start + size)
        if end < len(text):
            floor = start + int(size * 0.72)
            cut = text.rfind("\n\n", floor, end)
            if cut == -1:
                cut = text.rfind("\n", floor, end)
            if cut == -1:
                cut = text.rfind("。", floor, end)
            if cut > start:
                end = cut + 1
        windows.append(text[start:end])
        start = end
    return windows


def _single_pass(title: str, ext: str, text: str, chars: int, pages: int) -> dict:
    raw = chat_json(
        ANALYSIS_SYSTEM_PROMPT,
        analysis_single_prompt(title, ext, text, chars, pages),
        max_tokens=settings.ANALYSIS_MAX_TOKENS,
        temperature=0.2,
        thinking=False,
    )
    return normalize_analysis(raw, method="single-pass")


def _map_one(title: str, index: int, total: int, window: str) -> dict:
    try:
        raw = chat_json(
            ANALYSIS_SYSTEM_PROMPT,
            analysis_map_prompt(title, index, total, window),
            max_tokens=1200,
            temperature=0.2,
            thinking=False,
        )
        return raw
    except Exception as exc:  # noqa: BLE001
        logger.warning("分段分析失败（第 %s/%s 段）：%s", index, total, exc)
        return {"summary": window[:400], "key_points": [], "keywords": []}


def _map_reduce(title: str, ext: str, text: str, chars: int, pages: int) -> dict:
    windows = _windows(text, settings.ANALYSIS_MAP_CHARS, settings.ANALYSIS_MAX_MAP_WINDOWS)
    notes: list[str] = []
    results: list[dict | None] = [None] * len(windows)
    workers = min(3, len(windows)) or 1
    with ThreadPoolExecutor(max_workers=workers) as pool:
        futures = {
            pool.submit(_map_one, title, index + 1, len(windows), window): index
            for index, window in enumerate(windows)
        }
        for future in as_completed(futures):
            index = futures[future]
            try:
                results[index] = future.result()
            except Exception:  # noqa: BLE001
                results[index] = {"summary": windows[index][:400], "key_points": [], "keywords": []}
    for index, result in enumerate(results):
        result = result or {}
        summary = _as_str(result.get("summary"), 600)
        points = _as_list(result.get("key_points"), limit=4, item_limit=200)
        keywords = [kw["term"] for kw in _normalize_keywords(result.get("keywords"), limit=6)]
        note = f"摘要：{summary}"
        if points:
            note += "\n要点：\n- " + "\n- ".join(points)
        if keywords:
            note += "\n关键词：" + "、".join(keywords)
        notes.append(note)

    try:
        raw = chat_json(
            ANALYSIS_SYSTEM_PROMPT,
            analysis_reduce_prompt(title, ext, chars, pages, notes, text[:8000], text[-8000:]),
            max_tokens=settings.ANALYSIS_MAX_TOKENS,
            temperature=0.2,
            thinking=False,
        )
        return normalize_analysis(raw, method="map-reduce")
    except Exception as exc:  # noqa: BLE001
        logger.warning("综合分析失败，使用分段结果兜底：%s", exc)
        merged_summary = "\n\n".join(
            _as_str(result.get("summary"), 2000) for result in results if result
        )[:3000]
        merged_points: list[str] = []
        for result in results:
            if not result:
                continue
            merged_points.extend(_as_list(result.get("key_points"), limit=4, item_limit=200))
        merged_keywords: list[str] = []
        for result in results:
            if not result:
                continue
            merged_keywords.extend(kw["term"] for kw in _normalize_keywords(result.get("keywords"), limit=6))
        return normalize_analysis(
            {
                "one_liner": (merged_summary.split("。")[0][:80] + "。") if merged_summary else "",
                "summary": merged_summary,
                "key_points": merged_points,
                "keywords": merged_keywords,
                "category": "其他",
                "entities": {},
            },
            method="map-reduce-fallback",
        )


def analyze_document_text(
    *,
    title: str,
    ext: str,
    text: str,
    chars: int | None = None,
    pages: int = 0,
) -> dict:
    chars = chars if chars is not None else len(text)
    if not text.strip():
        raise ValueError("文档没有可分析的文本")
    if len(text) <= settings.ANALYSIS_SINGLE_PASS_CHARS:
        return _single_pass(title, ext, text, chars, pages)
    return _map_reduce(title, ext, text, chars, pages)


def quick_digest(title: str, text: str) -> dict:
    try:
        raw = chat_json(
            ANALYSIS_SYSTEM_PROMPT,
            quick_digest_prompt(title, text),
            max_tokens=600,
            temperature=0.2,
            thinking=False,
        )
        return {
            "one_liner": _as_str(raw.get("one_liner"), 160),
            "keywords": [item["term"] for item in _normalize_keywords(raw.get("keywords"), limit=6)],
        }
    except Exception as exc:  # noqa: BLE001
        logger.warning("快速摘要失败：%s", exc)
        return {"one_liner": " ".join(text[:120].split()), "keywords": []}


def library_overview(library_name: str, docs: list[dict]) -> dict:
    raw = chat_json(
        ANALYSIS_SYSTEM_PROMPT,
        library_overview_prompt(library_name, docs),
        max_tokens=settings.ANALYSIS_MAX_TOKENS,
        temperature=0.3,
        thinking=False,
    )
    allowed_titles = {doc.get("title", "") for doc in docs}

    themes: list[dict] = []
    for item in raw.get("themes") or []:
        if not isinstance(item, dict):
            continue
        title = _as_str(item.get("title"), 60)
        if not title:
            continue
        doc_titles = [
            name
            for name in _as_list(item.get("documents"), limit=20, item_limit=100)
            if name in allowed_titles
        ]
        themes.append(
            {
                "title": title,
                "description": _as_str(item.get("description"), 400),
                "documents": doc_titles,
            }
        )
        if len(themes) >= 5:
            break
    return {
        "overview": _as_str(raw.get("overview"), 1600),
        "themes": themes,
        "insights": _as_list(raw.get("insights"), limit=8, item_limit=400),
        "suggested_questions": _as_list(raw.get("suggested_questions"), limit=6, item_limit=200),
    }
