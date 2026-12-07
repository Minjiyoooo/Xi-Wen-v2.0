"""析文 · 启动入口。

用法：python main.py
"""
from __future__ import annotations

import logging

import uvicorn

from config import settings


def main() -> None:
    logging.basicConfig(
        level=logging.INFO,
        format="%(asctime)s | %(levelname)-7s | %(name)s | %(message)s",
        datefmt="%H:%M:%S",
    )
    print(
        f"\n  析文 XiWen · 文档智能分析 Agent\n"
        f"  ➜  http://{settings.HOST}:{settings.PORT}\n"
        f"  模型：{settings.DEEPSEEK_MODEL}   数据目录：data/\n"
    )
    uvicorn.run(
        "server.app:app",
        host=settings.HOST,
        port=settings.PORT,
        reload=settings.DEBUG,
        log_level="info",
    )


if __name__ == "__main__":
    main()
