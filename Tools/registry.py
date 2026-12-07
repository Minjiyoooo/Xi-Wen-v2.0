"""Agent 工具注册与执行。"""
from __future__ import annotations

import logging
from typing import Any

from config import settings
from Tools.base import Tool, ToolContext, ToolOutcome
from Tools.document_tools import DOCUMENT_TOOLS
from Tools.search_tools import SEARCH_TOOLS

logger = logging.getLogger("xiwen.tools")


class Toolbox:
    def __init__(self, context: ToolContext):
        self.context = context
        self._tools: dict[str, Tool] = {}
        for tool in [*SEARCH_TOOLS, *DOCUMENT_TOOLS]:
            # 文库综述始终针对整个文库；若用户只选中部分文档则不提供该工具
            if tool.name == "analyze_library" and not context.scope_is_all:
                continue
            self._tools[tool.name] = tool

    @property
    def schemas(self) -> list[dict[str, Any]]:
        return [tool.schema() for tool in self._tools.values()]

    @property
    def labels(self) -> dict[str, str]:
        return {name: tool.label for name, tool in self._tools.items()}

    def execute(self, name: str, args: dict[str, Any] | None) -> ToolOutcome:
        tool = self._tools.get(name)
        if tool is None:
            return ToolOutcome(
                content=f"错误：未知工具 `{name}`。可用工具：{'、'.join(self._tools)}",
                summary="未知工具",
                ok=False,
            )
        try:
            outcome = tool.handler(args or {}, self.context)
        except ValueError as exc:
            return ToolOutcome(content=f"工具执行失败：{exc}", summary=str(exc)[:80], ok=False, label=tool.label)
        except Exception as exc:  # noqa: BLE001
            logger.exception("工具 %s 执行异常", name)
            return ToolOutcome(
                content=f"工具 `{name}` 执行失败：{exc}",
                summary=str(exc)[:80],
                ok=False,
                label=tool.label,
            )
        if not outcome.label:
            outcome.label = tool.label
        limit = settings.TOOL_RESULT_MAX_CHARS
        if len(outcome.content) > limit:
            outcome.content = outcome.content[:limit] + "\n\n[工具结果过长，已截断]"
        return outcome


def build_toolbox(context: ToolContext) -> Toolbox:
    return Toolbox(context)
