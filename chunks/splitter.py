"""文档分块：面向中英文的递归式分块器（主流 800 字 / 120 字重叠）。"""
from __future__ import annotations

import bisect
import re
from dataclasses import asdict, dataclass, field

from config import settings

_BOUNDARY_CHARS = set("。！？!?；;…\n")
_HARD_CUT_PUNCT = "。！？!?；;…，,、：:. \t\n"
_HEADING_RE = re.compile(r"(?m)^(#{1,6})[ \t]+(.+?)[ \t]*$")


@dataclass
class Chunk:
    index: int
    text: str
    start: int
    end: int
    chars: int = 0
    page: int | None = None
    heading: str | None = None

    def __post_init__(self) -> None:
        if not self.chars:
            self.chars = len(self.text)

    def to_dict(self) -> dict:
        return asdict(self)


@dataclass
class _Unit:
    start: int
    end: int


def _sentence_units(text: str, chunk_size: int) -> list[_Unit]:
    """按句末标点/换行切成原子单元；超长单元再按标点或长度硬切。"""
    raw: list[_Unit] = []
    start = 0
    for i, ch in enumerate(text):
        if ch in _BOUNDARY_CHARS:
            if i + 1 > start:
                raw.append(_Unit(start, i + 1))
            start = i + 1
    if start < len(text):
        raw.append(_Unit(start, len(text)))

    units: list[_Unit] = []
    for unit in raw:
        length = unit.end - unit.start
        if length <= chunk_size:
            units.append(unit)
            continue
        cursor = unit.start
        while unit.end - cursor > chunk_size:
            window_end = cursor + chunk_size
            # 在窗口后 40% 内寻找最靠后的标点，避免把句子从中间切断
            search_from = cursor + int(chunk_size * 0.6)
            cut = -1
            for pos in range(window_end, search_from - 1, -1):
                if text[pos - 1] in _HARD_CUT_PUNCT:
                    cut = pos
                    break
            if cut <= cursor:
                cut = window_end
            units.append(_Unit(cursor, cut))
            cursor = cut
        if cursor < unit.end:
            units.append(_Unit(cursor, unit.end))
    return units


def _heading_index(text: str) -> tuple[list[int], list[str]]:
    starts: list[int] = []
    paths: list[str] = []
    stack: list[tuple[int, str]] = []
    for match in _HEADING_RE.finditer(text):
        level = len(match.group(1))
        title = re.sub(r"\s+", " ", match.group(2)).strip()
        if not title:
            continue
        while stack and stack[-1][0] >= level:
            stack.pop()
        stack.append((level, title))
        starts.append(match.start())
        paths.append(" / ".join(t for _, t in stack))
    return starts, paths


def _page_index(page_offsets: list[tuple[int, int, int]] | None) -> tuple[list[int], list[int]]:
    if not page_offsets:
        return [], []
    ends = [int(offset[1]) for offset in page_offsets]
    pages = [int(offset[2]) for offset in page_offsets]
    return ends, pages


def _trim(text: str, start: int, end: int) -> tuple[int, int]:
    while start < end and text[start].isspace():
        start += 1
    while end > start and text[end - 1].isspace():
        end -= 1
    return start, end


def split_text(
    text: str,
    *,
    chunk_size: int | None = None,
    chunk_overlap: int | None = None,
    page_offsets: list[tuple[int, int, int]] | None = None,
) -> list[Chunk]:
    """将文本切分为带字符偏移的块。

    page_offsets: [(start, end, page_no), ...]，用于把 PDF 块映射到页码。
    """
    size = max(200, chunk_size or settings.CHUNK_SIZE)
    overlap = max(0, min(chunk_overlap if chunk_overlap is not None else settings.CHUNK_OVERLAP, size // 2))
    text = text or ""
    if not text.strip():
        return []

    units = _sentence_units(text, size)
    if not units:
        return []

    heading_starts, heading_paths = _heading_index(text)
    page_ends, page_numbers = _page_index(page_offsets)

    chunks: list[Chunk] = []
    i = 0
    while i < len(units):
        chunk_start = units[i].start
        chunk_end = chunk_start
        j = i
        while j < len(units):
            candidate_end = units[j].end
            if candidate_end - chunk_start > size and j > i:
                break
            if candidate_end - chunk_start > size and j == i:
                # 理论上不会发生（原子单元已受控），兜底硬切
                candidate_end = chunk_start + size
            chunk_end = candidate_end
            j += 1

        trimmed_start, trimmed_end = _trim(text, chunk_start, chunk_end)
        if trimmed_end > trimmed_start:
            page = None
            if page_ends:
                pos = bisect.bisect_left(page_ends, trimmed_start)
                if pos < len(page_numbers):
                    page = page_numbers[pos]
            heading = None
            if heading_starts:
                hidx = bisect.bisect_right(heading_starts, trimmed_start) - 1
                if hidx >= 0:
                    heading = heading_paths[hidx]
            chunks.append(
                Chunk(
                    index=len(chunks),
                    text=text[trimmed_start:trimmed_end],
                    start=trimmed_start,
                    end=trimmed_end,
                    page=page,
                    heading=heading,
                )
            )

        if j >= len(units):
            break

        # 让下一块与当前块有约 overlap 字的重叠，且必须向前推进
        next_i = j
        if overlap > 0:
            k = j - 1
            while k > i and chunk_end - units[k].start < overlap:
                k -= 1
            next_i = max(i + 1, k)
        i = max(i + 1, min(next_i, j))

    return chunks
