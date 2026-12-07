"""多格式文档解析：pdf / docx / doc / txt / md。"""
from __future__ import annotations

import logging
import os
import re
import shutil
import subprocess
import tempfile
import threading
from dataclasses import dataclass, field
from pathlib import Path

from config import settings

logger = logging.getLogger("xiwen.loader")


class DocumentParseError(RuntimeError):
    """文档无法解析时抛出，消息会直接展示给用户。"""


@dataclass
class LoadedDocument:
    text: str
    pages: int = 0
    page_offsets: list[tuple[int, int, int]] = field(default_factory=list)
    warnings: list[str] = field(default_factory=list)
    meta: dict = field(default_factory=dict)


_WORD_LOCK = threading.Lock()


def load_document(path: Path) -> LoadedDocument:
    suffix = path.suffix.lower()
    if suffix == ".pdf":
        result = _load_pdf(path)
    elif suffix == ".docx":
        result = _load_docx(path)
    elif suffix == ".doc":
        result = _load_doc(path)
    elif suffix in {".txt", ".md", ".markdown"}:
        result = _load_text(path)
    else:
        raise DocumentParseError(f"暂不支持的文件类型：{suffix}")

    result.text = _normalize(result.text)
    if not result.text.strip():
        raise DocumentParseError("未能从文档中提取到文本内容（可能是扫描版 PDF 或空文档）。")
    if len(result.text.strip()) < 20:
        result.warnings.append("文档文本非常短，分析结果可能有限。")
    return result


def _normalize(text: str) -> str:
    text = (text or "").replace("\r\n", "\n").replace("\r", "\n").replace("\x00", "")
    text = text.replace("\ufeff", "")
    # 去掉常见零宽字符
    text = re.sub(r"[\u200b\u200c\u200d\u2060]", "", text)
    text = re.sub(r"[ \t]+\n", "\n", text)
    text = re.sub(r"\n{4,}", "\n\n\n", text)
    return text.strip()


def _decode_bytes(data: bytes) -> tuple[str, str]:
    for encoding in ("utf-8-sig", "utf-8", "gb18030", "big5"):
        try:
            text = data.decode(encoding)
            bad = text.count("\ufffd")
            if bad <= max(1, len(text) // 1000):
                return text, encoding
        except UnicodeDecodeError:
            continue
    try:
        from charset_normalizer import from_bytes

        best = from_bytes(data).best()
        if best is not None:
            return str(best), best.encoding or "unknown"
    except Exception:
        pass
    return data.decode("utf-8", errors="replace"), "utf-8(替换非法字符)"


def _load_text(path: Path) -> LoadedDocument:
    data = path.read_bytes()
    text, encoding = _decode_bytes(data)
    warnings: list[str] = []
    if encoding not in {"utf-8", "utf-8-sig"}:
        warnings.append(f"检测到文本编码为 {encoding}，已自动转换。")
    return LoadedDocument(text=text, warnings=warnings, meta={"encoding": encoding})


def _load_pdf(path: Path) -> LoadedDocument:
    try:
        from pypdf import PdfReader
    except Exception as exc:  # noqa: BLE001
        raise DocumentParseError("缺少 pypdf 依赖，无法解析 PDF。") from exc

    try:
        reader = PdfReader(str(path))
    except Exception as exc:  # noqa: BLE001
        raise DocumentParseError(f"PDF 打开失败：{exc}") from exc

    if reader.is_encrypted:
        try:
            reader.decrypt("")
        except Exception as exc:  # noqa: BLE001
            raise DocumentParseError("PDF 已加密，无法读取，请先解除密码保护。") from exc

    parts: list[str] = []
    page_offsets: list[tuple[int, int, int]] = []
    empty_pages = 0
    cursor = 0
    total_pages = len(reader.pages)
    for page_no, page in enumerate(reader.pages, 1):
        try:
            page_text = page.extract_text() or ""
        except Exception as exc:  # noqa: BLE001
            logger.warning("PDF 第 %s 页解析失败: %s", page_no, exc)
            page_text = ""
        page_text = _normalize(page_text)
        if not page_text:
            empty_pages += 1
            continue
        if parts:
            parts.append("\n\n")
            cursor += 2
        start = cursor
        parts.append(page_text)
        cursor += len(page_text)
        page_offsets.append((start, cursor, page_no))

    text = "".join(parts)
    warnings: list[str] = []
    if total_pages and empty_pages >= max(1, total_pages // 2):
        warnings.append(
            f"共 {total_pages} 页，其中 {empty_pages} 页未提取到文本；若为扫描版 PDF，当前版本不做 OCR。"
        )
    meta: dict = {"pages": total_pages}
    try:
        info = reader.metadata or {}
        if info.title:
            meta["pdf_title"] = str(info.title)
        if info.author:
            meta["pdf_author"] = str(info.author)
    except Exception:
        pass
    return LoadedDocument(text=text, pages=total_pages, page_offsets=page_offsets, warnings=warnings, meta=meta)


def _heading_level(style_name: str) -> int | None:
    if not style_name:
        return None
    name = style_name.strip()
    match = re.match(r"(?:Heading|标题)\s*([1-6])$", name, re.I)
    if match:
        return int(match.group(1))
    if name.lower() in {"title", "标题"}:
        return 1
    return None


def _load_docx(path: Path) -> LoadedDocument:
    try:
        from docx import Document
    except Exception as exc:  # noqa: BLE001
        raise DocumentParseError("缺少 python-docx 依赖，无法解析 DOCX。") from exc

    try:
        document = Document(str(path))
    except Exception as exc:  # noqa: BLE001
        raise DocumentParseError(f"DOCX 打开失败：{exc}") from exc

    blocks: list[str] = []

    def add_paragraph(paragraph) -> None:
        text = (paragraph.text or "").strip()
        if not text:
            return
        level = _heading_level(getattr(paragraph.style, "name", "") or "")
        if level:
            blocks.append("#" * level + " " + text)
        else:
            blocks.append(text)

    try:
        inner = document.iter_inner_content()
    except AttributeError:
        inner = None

    if inner is not None:
        for item in inner:
            if hasattr(item, "text") and hasattr(item, "style"):
                add_paragraph(item)
            elif hasattr(item, "rows"):
                for row in item.rows:
                    cells = [c.text.strip().replace("\n", " ") for c in row.cells]
                    if any(cells):
                        blocks.append(" | ".join(cells))
    else:
        for paragraph in document.paragraphs:
            add_paragraph(paragraph)
        for table in document.tables:
            for row in table.rows:
                cells = [c.text.strip().replace("\n", " ") for c in row.cells]
                if any(cells):
                    blocks.append(" | ".join(cells))

    meta: dict = {}
    try:
        props = document.core_properties
        if props.title:
            meta["doc_title"] = props.title
        if props.author:
            meta["author"] = props.author
    except Exception:
        pass

    warnings: list[str] = []
    if not blocks:
        warnings.append("DOCX 中未找到可提取的文字内容。")
    return LoadedDocument(text="\n\n".join(blocks), warnings=warnings, meta=meta)


def _convert_doc_with_word(src: Path, out_dir: Path) -> Path | None:
    """使用本机 Word / WPS 的 COM 接口把 .doc 转成 .docx。"""
    try:
        import pythoncom  # type: ignore
        import win32com.client  # type: ignore
    except Exception:
        return None

    out_path = out_dir / (src.stem + ".docx")
    progids = ["Word.Application", "KWps.Application"]
    for progid in progids:
        word = None
        com_ready = False
        try:
            pythoncom.CoInitialize()
            com_ready = True
        except Exception:
            pass
        try:
            with _WORD_LOCK:
                word = win32com.client.DispatchEx(progid)
                word.Visible = False
                try:
                    word.DisplayAlerts = 0
                except Exception:
                    pass
                doc = word.Documents.Open(
                    str(src.resolve()),
                    ReadOnly=True,
                    AddToRecentFiles=False,
                    ConfirmConversions=False,
                )
                try:
                    doc.SaveAs2(str(out_path), FileFormat=16)  # wdFormatXMLDocument
                finally:
                    doc.Close(False)
            if out_path.exists() and out_path.stat().st_size > 0:
                logger.info("已通过 %s 将 .doc 转换为 .docx", progid)
                return out_path
        except Exception as exc:  # noqa: BLE001
            logger.info("使用 %s 转换 .doc 失败: %s", progid, exc)
        finally:
            if word is not None:
                try:
                    word.Quit()
                except Exception:
                    pass
            if com_ready:
                try:
                    pythoncom.CoUninitialize()
                except Exception:
                    pass
    return None


def _convert_doc_with_libreoffice(src: Path, out_dir: Path) -> Path | None:
    candidates = [
        shutil.which("soffice"),
        r"C:\Program Files\LibreOffice\program\soffice.exe",
        "/Applications/LibreOffice.app/Contents/MacOS/soffice",
        "/usr/bin/soffice",
        "/usr/local/bin/soffice",
    ]
    exe = next((c for c in candidates if c and Path(c).exists()), None)
    if not exe:
        return None
    try:
        result = subprocess.run(
            [exe, "--headless", "--convert-to", "docx", "--outdir", str(out_dir), str(src)],
            capture_output=True,
            timeout=120,
            check=False,
        )
        out_path = out_dir / (src.stem + ".docx")
        if result.returncode == 0 and out_path.exists():
            return out_path
        logger.info("LibreOffice 转换 .doc 失败: %s", (result.stderr or b"")[:300])
    except Exception as exc:  # noqa: BLE001
        logger.info("LibreOffice 转换异常: %s", exc)
    return None


def _extract_doc_with_antiword(src: Path) -> str | None:
    exe = shutil.which("antiword")
    if not exe:
        return None
    try:
        result = subprocess.run([exe, str(src)], capture_output=True, timeout=60, check=False)
        if result.returncode == 0 and result.stdout.strip():
            return _decode_bytes(result.stdout)[0]
    except Exception:
        pass
    return None


def _load_doc(path: Path) -> LoadedDocument:
    """旧版二进制 .doc：依次尝试 Word/WPS COM、LibreOffice、antiword。"""
    with tempfile.TemporaryDirectory(prefix="xiwen_doc_") as tmp:
        tmp_dir = Path(tmp)
        converted = _convert_doc_with_word(path, tmp_dir) or _convert_doc_with_libreoffice(path, tmp_dir)
        if converted:
            doc = _load_docx(converted)
            doc.warnings.insert(0, "检测到旧版 .doc 格式，已自动转换为 .docx 后解析。")
            return doc

    raw = _extract_doc_with_antiword(path)
    if raw:
        return LoadedDocument(text=raw, warnings=["已通过 antiword 提取 .doc 文本，格式信息可能丢失。"])

    raise DocumentParseError(
        "无法解析旧版 .doc 文件。请安装 Microsoft Word / WPS / LibreOffice 任一软件后重试，"
        "或将文件另存为 .docx 后重新上传。"
    )
