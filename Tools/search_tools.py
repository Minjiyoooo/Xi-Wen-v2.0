"""检索工具：混合检索文档片段并登记引用来源。"""
from __future__ import annotations

from config import settings
from RAG.retriever import search as rag_search
from Tools.base import Tool, ToolContext, ToolOutcome


def _location(result) -> str:
    bits = []
    if result.page:
        bits.append(f"第{result.page}页")
    if result.heading:
        bits.append(result.heading)
    bits.append(f"片段{result.chunk_index + 1}")
    return " · ".join(bits)


def search_documents(args: dict, ctx: ToolContext) -> ToolOutcome:
    query = str(args.get("query") or "").strip()
    if not query:
        return ToolOutcome(content="错误：query 不能为空。", ok=False, summary="参数缺失")
    try:
        top_k = int(args.get("top_k") or settings.RETRIEVAL_TOP_K)
    except (TypeError, ValueError):
        top_k = settings.RETRIEVAL_TOP_K
    top_k = max(1, min(10, top_k))

    outcome = rag_search(
        query,
        library_id=ctx.library_id,
        doc_ids=[doc["id"] for doc in ctx.documents],
        top_k=top_k,
    )
    if not outcome.results:
        message = f"未检索到与「{query}」相关的内容。"
        if outcome.warnings:
            message += "\n提示：" + "；".join(outcome.warnings)
        message += "\n可以尝试更换关键词，或先确认相关文档是否已完成解析。"
        return ToolOutcome(content=message, summary="未找到相关片段", ok=True)

    blocks: list[str] = []
    for result in outcome.results:
        source_id = ctx.add_source(
            kind="chunk",
            title=result.doc_title,
            snippet=result.text,
            document_id=result.doc_id,
            chunk_index=result.chunk_index,
            page=result.page,
            heading=result.heading,
            score=result.score,
        )
        blocks.append(
            f"[{source_id}] 《{result.doc_title}》（{_location(result)}）\n{result.text.strip()}"
        )

    header = f"检索「{query}」，共找到 {len(outcome.results)} 条相关片段（按相关度排序）："
    if outcome.warnings:
        header += "\n" + "；".join(outcome.warnings)
    content = header + "\n\n" + "\n\n---\n\n".join(blocks)
    return ToolOutcome(
        content=content,
        summary=f"找到 {len(outcome.results)} 条相关片段",
        label="检索文档",
        extra={"result_count": len(outcome.results), "vector_used": outcome.vector_used},
    )


SEARCH_TOOLS = [
    Tool(
        name="search_documents",
        label="检索文档",
        description=(
            "在当前文档范围内进行混合检索（BM25 + 语义向量），返回带 [S#] 编号的相关片段。"
            "适合查找事实、数据、观点，或为回答收集依据。结果不足时可更换关键词再次调用。"
        ),
        parameters={
            "type": "object",
            "properties": {
                "query": {"type": "string", "description": "检索关键词或自然语言问题，尽量具体"},
                "top_k": {
                    "type": "integer",
                    "description": "返回片段数量，1-10，默认 6",
                    "minimum": 1,
                    "maximum": 10,
                },
            },
            "required": ["query"],
        },
        handler=search_documents,
    )
]
