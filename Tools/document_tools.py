"""文档类工具：清单、阅读、统计、摘要分析与文库综述。"""
from __future__ import annotations

from config import settings
from RAG.retriever import read_document_slice, read_extracted_text
from Tools.analysis_service import analyze_document as run_document_analysis
from Tools.analysis_service import analyze_library as run_library_analysis
from Tools.base import Tool, ToolContext, ToolOutcome


def _fmt_size(size: int | float) -> str:
    value = float(size or 0)
    for unit in ("B", "KB", "MB", "GB"):
        if value < 1024 or unit == "GB":
            return f"{value:.0f}{unit}" if unit == "B" else f"{value:.1f}{unit}"
        value /= 1024
    return f"{value:.1f}GB"


def _resolve(ctx: ToolContext, args: dict) -> tuple[dict | None, str | None]:
    identifier = str(args.get("document_id") or args.get("title") or "").strip()
    if not identifier:
        return None, "错误：必须提供 document_id。"
    doc = ctx.get_document(identifier)
    if not doc:
        ids = "、".join(f"《{d.get('title')}》({d['id']})" for d in ctx.documents) or "无"
        return None, f"错误：当前范围内找不到文档 `{identifier}`。可用文档：{ids}"
    return doc, None


def list_documents(args: dict, ctx: ToolContext) -> ToolOutcome:
    if not ctx.documents:
        return ToolOutcome(
            content="当前范围内没有已就绪的文档。请提示用户先上传文档，或选择其他文档库。",
            summary="文档范围为空",
        )
    lines = [f"当前文档范围共 {len(ctx.documents)} 篇已就绪文档："]
    for index, doc in enumerate(ctx.documents, 1):
        bits = [
            f"{index}. 《{doc.get('title') or doc.get('name')}》",
            f"id={doc['id']}",
            f"类型={doc.get('ext', '').lstrip('.')}",
            f"字数={doc.get('chars', 0)}",
        ]
        if doc.get("pages"):
            bits.append(f"页数={doc.get('pages')}")
        bits.append(f"分块={doc.get('chunks', 0)}")
        lines.append(" | ".join(bits))
        if doc.get("one_liner"):
            lines.append(f"   概要：{doc.get('one_liner')}")
    return ToolOutcome(content="\n".join(lines), summary=f"{len(ctx.documents)} 篇文档", label="查看文档清单")


def document_stats(args: dict, ctx: ToolContext) -> ToolOutcome:
    doc, error = _resolve(ctx, args)
    if error:
        return ToolOutcome(content=error, ok=False, summary="文档未找到")
    meta = doc.get("doc_meta") or {}
    lines = [
        f"《{doc.get('title')}》文件信息",
        f"- 文档 id：{doc['id']}",
        f"- 原始文件名：{doc.get('name')}",
        f"- 类型：{doc.get('ext', '').lstrip('.')}",
        f"- 大小：{_fmt_size(doc.get('size'))}",
        f"- 上传时间：{doc.get('created_at')}",
        f"- 状态：{doc.get('status')}",
        f"- 字数：{doc.get('chars', 0)}",
        f"- 页数：{doc.get('pages') or '未知'}",
        f"- 分块数：{doc.get('chunks', 0)}",
        f"- 索引模型：{doc.get('embedding_model') or '未知'}",
    ]
    if meta:
        extra = "，".join(f"{k}={v}" for k, v in list(meta.items())[:6] if v)
        if extra:
            lines.append(f"- 文档元信息：{extra}")
    if doc.get("warnings"):
        lines.append("- 解析提示：" + "；".join(doc["warnings"]))
    return ToolOutcome(content="\n".join(lines), summary="文件信息", label="查看文档信息")


def read_document(args: dict, ctx: ToolContext) -> ToolOutcome:
    doc, error = _resolve(ctx, args)
    if error:
        return ToolOutcome(content=error, ok=False, summary="文档未找到")
    try:
        start = max(0, int(args.get("start_char") or 0))
    except (TypeError, ValueError):
        start = 0
    try:
        max_chars = int(args.get("max_chars") or 8000)
    except (TypeError, ValueError):
        max_chars = 8000
    max_chars = max(1000, min(20000, max_chars))

    text, real_start, real_end = read_document_slice(doc["id"], start, max_chars)
    if not text.strip():
        total = len(read_extracted_text(doc["id"]))
        return ToolOutcome(
            content=f"《{doc.get('title')}》没有更多可读内容（总字数 {total}，请求起点 {start}）。",
            summary="没有更多内容",
            ok=False,
        )
    source_id = ctx.add_source(
        kind="document",
        title=doc.get("title") or doc.get("name") or "文档",
        snippet=text,
        document_id=doc["id"],
        dedupe=f"read:{doc['id']}:{real_start}",
    )
    total = len(read_extracted_text(doc["id"]))
    header = (
        f"[{source_id}] 《{doc.get('title')}》 正文片段（字符 {real_start}-{real_end} / 共 {total}）\n"
        f"{'-' * 40}\n"
    )
    footer = ""
    if real_end < total:
        footer = (
            f"\n{'-' * 40}\n（内容尚未结束；如需继续阅读，请再次调用 read_document，"
            f"document_id={doc['id']}，start_char={real_end}）"
        )
    return ToolOutcome(
        content=header + text + footer,
        summary=f"读取 {real_end - real_start} 字",
        label=f"阅读《{doc.get('title') or doc.get('name')}》",
        extra={"document_id": doc["id"], "start": real_start, "end": real_end},
    )


def analyze_document(args: dict, ctx: ToolContext) -> ToolOutcome:
    doc, error = _resolve(ctx, args)
    if error:
        return ToolOutcome(content=error, ok=False, summary="文档未找到")
    force = args.get("force")
    if isinstance(force, str):
        force = force.strip().lower() in {"1", "true", "yes", "是"}
    result = run_document_analysis(doc["id"], force=bool(force))
    summary = result.get("summary", "")
    source_id = ctx.add_source(
        kind="analysis",
        title=doc.get("title") or doc.get("name") or "文档",
        snippet=summary,
        document_id=doc["id"],
        dedupe=f"analysis:{doc['id']}",
    )
    keywords = "、".join(
        f"{item['term']}({item['weight']})" for item in (result.get("keywords") or [])
    )
    points = result.get("key_points") or []
    entities = result.get("entities") or {}
    entity_lines = []
    for key, label in (
        ("people", "人物"),
        ("organizations", "组织/机构"),
        ("locations", "地点"),
        ("dates", "时间"),
    ):
        values = entities.get(key) or []
        if values:
            entity_lines.append(f"{label}：" + "、".join(values))

    lines = [
        f"《{doc.get('title')}》结构化分析结果（引用来源 [{source_id}]）",
        f"一句话概括：{result.get('one_liner') or '—'}",
        f"文档类别：{result.get('category') or '—'}",
        f"摘要：{summary or '—'}",
        f"关键词：{keywords or '—'}",
    ]
    if points:
        lines.append("关键要点：")
        lines.extend(f"- {point}" for point in points)
    if entity_lines:
        lines.append("主要实体：")
        lines.extend(f"- {line}" for line in entity_lines)
    lines.append(f"分析方式：{result.get('method', 'unknown')}")
    return ToolOutcome(
        content="\n".join(lines),
        summary=f"已生成摘要与 {len(result.get('keywords') or [])} 个关键词",
        label=f"分析《{doc.get('title') or doc.get('name')}》",
        extra={"document_id": doc["id"]},
    )


def analyze_library(args: dict, ctx: ToolContext) -> ToolOutcome:
    if not ctx.documents:
        return ToolOutcome(
            content="当前文库没有已就绪的文档，无法生成文库综述。",
            ok=False,
            summary="文档范围为空",
        )
    data = run_library_analysis(ctx.library_id)
    overview = data.get("overview", "")
    source_id = ctx.add_source(
        kind="library",
        title=f"文库《{ctx.library_name}》综述",
        snippet=overview,
        dedupe=f"library:{ctx.library_id}",
    )
    lines = [
        f"文库《{ctx.library_name}》综合概览（引用来源 [{source_id}]）",
        f"综述：{overview}",
    ]
    themes = data.get("themes") or []
    if themes:
        lines.append("核心主题：")
        for item in themes:
            docs = "、".join(item.get("documents") or [])
            lines.append(f"- {item.get('title')}：{item.get('description')}" + (f"（涉及：{docs}）" if docs else ""))
    insights = data.get("insights") or []
    if insights:
        lines.append("跨文档发现：")
        lines.extend(f"- {item}" for item in insights)
    questions = data.get("suggested_questions") or []
    if questions:
        lines.append("建议追问：")
        lines.extend(f"- {item}" for item in questions)
    return ToolOutcome(
        content="\n".join(lines),
        summary=f"已生成 {len(ctx.documents)} 篇文档的文库综述",
        label="生成文库综述",
    )


DOCUMENT_TOOLS = [
    Tool(
        name="list_documents",
        label="查看文档清单",
        description="列出当前文档范围内所有已就绪文档的标题、id、类型、字数与分块数。不确定有哪些文档时先调用。",
        parameters={"type": "object", "properties": {}, "required": []},
        handler=list_documents,
    ),
    Tool(
        name="read_document",
        label="阅读文档",
        description=(
            "按字符范围读取一篇文档的正文。适合在检索片段不足、需要通读或核对上下文时使用。"
            "返回内容带 [S#] 引用编号。"
        ),
        parameters={
            "type": "object",
            "properties": {
                "document_id": {"type": "string", "description": "文档 id（也可传完整标题）"},
                "start_char": {"type": "integer", "description": "起始字符位置，默认 0", "minimum": 0},
                "max_chars": {
                    "type": "integer",
                    "description": "最多读取字符数，1000-20000，默认 8000",
                    "minimum": 1000,
                    "maximum": 20000,
                },
            },
            "required": ["document_id"],
        },
        handler=read_document,
    ),
    Tool(
        name="document_stats",
        label="查看文档信息",
        description="查看单篇文档的元信息：文件类型、大小、字数、页数、分块数、索引模型与解析提示。",
        parameters={
            "type": "object",
            "properties": {"document_id": {"type": "string", "description": "文档 id 或完整标题"}},
            "required": ["document_id"],
        },
        handler=document_stats,
    ),
    Tool(
        name="analyze_document",
        label="生成文档摘要",
        description=(
            "对单篇文档生成结构化分析：一句话概括、摘要、关键词与权重、关键要点、类别和实体。"
            "结果会被缓存。用户要求总结/关键词/要点时调用；需要多个文档时逐个调用。"
        ),
        parameters={
            "type": "object",
            "properties": {
                "document_id": {"type": "string", "description": "文档 id 或完整标题"},
                "force": {"type": "boolean", "description": "是否强制重新分析，默认 false"},
            },
            "required": ["document_id"],
        },
        handler=analyze_document,
    ),
    Tool(
        name="analyze_library",
        label="生成文库综述",
        description=(
            "对当前整个文档范围生成综述：整体关注点、核心主题、跨文档发现与建议问题。"
            "适合用户要求总结整个文档库、对比多篇文档或提炼共同主题时使用。"
        ),
        parameters={"type": "object", "properties": {}, "required": []},
        handler=analyze_library,
    ),
]
