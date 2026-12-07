"""析文 Agent：规划 → 调用工具 → 引用来源 → 流式作答。"""
from __future__ import annotations

import asyncio
import json
import logging
import time
from dataclasses import dataclass, field
from typing import Any, Awaitable, Callable

from config import settings
from LLM.client import LLMError, create_stream
from LLM.prompts import catalog_text, render_agent_system
from Tools.base import ToolContext, ToolOutcome
from Tools.registry import build_toolbox

logger = logging.getLogger("xiwen.agent")

Emit = Callable[[str, dict[str, Any]], Awaitable[None]]


@dataclass
class RoundResult:
    content: str = ""
    reasoning: str = ""
    tool_calls: list[dict] = field(default_factory=list)
    finish_reason: str = ""
    usage: dict[str, int] = field(default_factory=dict)


def _clean_history(history: list[dict] | None) -> list[dict]:
    messages: list[dict] = []
    for item in (history or [])[-settings.AGENT_HISTORY_MESSAGES :]:
        if not isinstance(item, dict):
            continue
        role = item.get("role")
        content = item.get("content")
        if role not in {"user", "assistant"} or not isinstance(content, str):
            continue
        content = content.strip()
        if not content:
            continue
        messages.append({"role": role, "content": content[:6000]})
    while messages and messages[0]["role"] != "user":
        messages.pop(0)
    return messages


def _merge_usage(total: dict[str, int], usage: Any) -> None:
    if usage is None:
        return
    for key in ("prompt_tokens", "completion_tokens", "total_tokens"):
        value = getattr(usage, key, None)
        if isinstance(value, int):
            total[key] = total.get(key, 0) + value


async def _stream_round(
    messages: list[dict],
    *,
    tools: list[dict] | None,
    emit: Emit,
    state: dict[str, Any],
) -> RoundResult:
    result = RoundResult()
    tool_acc: dict[int, dict] = {}
    stream = await create_stream(messages, tools=tools, include_usage=True)
    emitted_content = False
    thinking_announced = False

    async for chunk in stream:
        _merge_usage(result.usage, getattr(chunk, "usage", None))
        choices = getattr(chunk, "choices", None)
        if not choices:
            continue
        choice = choices[0]
        if getattr(choice, "finish_reason", None):
            result.finish_reason = choice.finish_reason
        delta = getattr(choice, "delta", None)
        if delta is None:
            continue

        reasoning = getattr(delta, "reasoning_content", None)
        if reasoning:
            result.reasoning += reasoning
            if not thinking_announced and not emitted_content:
                thinking_announced = True
                state["thinking"] = True
                await emit("status", {"stage": "thinking", "message": "正在思考…"})

        content = getattr(delta, "content", None)
        if content:
            if not emitted_content:
                emitted_content = True
                state["emitted_content"] = True
                await emit("status", {"stage": "answering", "message": "正在组织回答…"})
            result.content += content
            await emit("delta", {"content": content})

        for call in getattr(delta, "tool_calls", None) or []:
            index = call.index if call.index is not None else 0
            acc = tool_acc.setdefault(
                index,
                {"id": "", "type": "function", "function": {"name": "", "arguments": ""}},
            )
            if call.id:
                acc["id"] = call.id
            function = getattr(call, "function", None)
            if function is not None:
                if function.name:
                    acc["function"]["name"] += function.name
                if function.arguments:
                    acc["function"]["arguments"] += function.arguments

    result.tool_calls = [acc for _, acc in sorted(tool_acc.items()) if acc["function"]["name"]]
    return result


async def _run_tool(
    toolbox,
    name: str,
    args: dict,
    label: str,
    emit: Emit,
) -> ToolOutcome:
    task = asyncio.create_task(asyncio.to_thread(toolbox.execute, name, args))
    while True:
        done, _ = await asyncio.wait({task}, timeout=8.0)
        if task in done:
            return task.result()
        await emit("status", {"stage": "tool", "message": f"正在{label}…"})


async def _force_final(messages: list[dict], emit: Emit, state: dict[str, Any]) -> str:
    messages.append(
        {
            "role": "user",
            "content": "请基于以上全部信息，用中文直接给出完整的最终回答。不要再调用任何工具。",
        }
    )
    round_result = await _stream_round(messages, tools=None, emit=emit, state=state)
    return round_result.content


async def run_agent(
    *,
    question: str,
    history: list[dict] | None,
    library: dict,
    documents: list[dict],
    scope_label: str,
    emit: Emit,
    scope_is_all: bool = True,
) -> None:
    """执行一次完整的 Agent 对话，并通过 emit 推送 SSE 事件。"""
    started = time.monotonic()
    context = ToolContext(
        library_id=library["id"],
        library_name=library.get("name") or "文档库",
        documents=documents,
        scope_is_all=scope_is_all,
    )
    toolbox = build_toolbox(context)
    system_prompt = render_agent_system(scope_label, catalog_text(documents))
    messages: list[dict] = [{"role": "system", "content": system_prompt}]
    messages.extend(_clean_history(history))
    messages.append({"role": "user", "content": question})

    state: dict[str, Any] = {"emitted_content": False, "thinking": False}
    usage_total: dict[str, int] = {}
    total_tool_calls = 0
    final_content = ""
    finish_reason = ""

    try:
        await emit(
            "status",
            {
                "stage": "analyzing",
                "message": "正在理解问题…" if documents else "当前文档范围为空，正在直接回答…",
            },
        )

        for round_index in range(settings.AGENT_MAX_ROUNDS):
            round_result = await _stream_round(
                messages, tools=toolbox.schemas, emit=emit, state=state
            )
            for key, value in round_result.usage.items():
                usage_total[key] = usage_total.get(key, 0) + value
            finish_reason = round_result.finish_reason or finish_reason

            if round_result.tool_calls:
                total_tool_calls += len(round_result.tool_calls)
                if state.get("emitted_content"):
                    await emit("reset", {})
                    state["emitted_content"] = False
                assistant_message: dict[str, Any] = {
                    "role": "assistant",
                    "content": round_result.content or None,
                    "tool_calls": round_result.tool_calls,
                }
                if round_result.reasoning:
                    assistant_message["reasoning_content"] = round_result.reasoning
                messages.append(assistant_message)

                for call in round_result.tool_calls:
                    name = call["function"]["name"]
                    label = toolbox.labels.get(name, name)
                    raw_args = call["function"].get("arguments") or "{}"
                    try:
                        args = json.loads(raw_args)
                        if not isinstance(args, dict):
                            raise ValueError("参数必须是 JSON 对象")
                    except Exception as exc:  # noqa: BLE001
                        messages.append(
                            {
                                "role": "tool",
                                "tool_call_id": call["id"],
                                "content": f"工具参数解析失败：{exc}。请修正参数后重新调用。",
                            }
                        )
                        await emit(
                            "tool_end",
                            {
                                "name": name,
                                "label": label,
                                "ok": False,
                                "summary": "参数格式错误",
                            },
                        )
                        continue

                    await emit("tool_start", {"name": name, "label": label, "args": args})
                    outcome = await _run_tool(toolbox, name, args, label, emit)
                    await emit(
                        "tool_end",
                        {
                            "name": name,
                            "label": label,
                            "ok": outcome.ok,
                            "summary": outcome.summary,
                        },
                    )
                    messages.append(
                        {
                            "role": "tool",
                            "tool_call_id": call["id"],
                            "content": outcome.content,
                        }
                    )
                await emit("status", {"stage": "organizing", "message": "正在整理分析结果…"})
                continue

            if round_result.content.strip():
                messages.append({"role": "assistant", "content": round_result.content})
                final_content = round_result.content
                break

            # 没有工具调用也没有正文（通常只返回了思考内容）：要求模型直接作答
            if state.get("emitted_content"):
                await emit("reset", {})
                state["emitted_content"] = False
            final_content = await _force_final(messages, emit, state)
            if final_content.strip():
                messages.append({"role": "assistant", "content": final_content})
                break

        if not final_content.strip():
            final_content = await _force_final(messages, emit, state)
            if not final_content.strip():
                raise LLMError("模型未返回有效回答，请稍后重试。")

        if finish_reason == "length":
            await emit("status", {"stage": "warning", "message": "回答可能因长度限制被截断"})

        await emit("sources", {"sources": context.sources})
        await emit(
            "done",
            {
                "elapsed": round(time.monotonic() - started, 1),
                "tool_calls": total_tool_calls,
                "usage": usage_total,
            },
        )
    except asyncio.CancelledError:
        raise
    except LLMError as exc:
        await emit("error", {"message": str(exc)})
    except Exception as exc:  # noqa: BLE001
        logger.exception("Agent 运行失败")
        await emit("error", {"message": f"Agent 运行出错：{exc}"})
