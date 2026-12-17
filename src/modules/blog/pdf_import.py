"""Turn an uploaded PDF into TipTap JSON for a blog post.

Images, tables and multi-column layouts are not reconstructed. Text keeps
paragraphs, headings (from font size), bold, italic, color and simple lists.
"""

from __future__ import annotations

import re
import statistics
from dataclasses import dataclass
from typing import Any

import fitz
from fastapi import UploadFile

from src.core.exceptions import ConflictError, ValidationAppError

MAX_BLOG_PDF_BYTES = 10 * 1024 * 1024
MAX_BLOG_PDF_PAGES = 40

_BULLET_RE = re.compile(r"^(?:[\u2022\u2023\u25E6\u2043\u2219\u25CF\u25AA\u25E6•●◦▪]|\*|[-–—])\s+")
_ORDERED_RE = re.compile(r"^\d{1,3}[.)]\s+")
_BOLD_FONT_RE = re.compile(r"bold", re.IGNORECASE)
_ITALIC_FONT_RE = re.compile(r"italic|oblique", re.IGNORECASE)


@dataclass
class _Line:
    nodes: list[dict[str, Any]]
    plain: str
    raw: str
    size: float
    x0: float
    y0: float
    y1: float
    page: int


def tiptap_has_text(content: dict[str, Any]) -> bool:
    def walk(node: Any) -> bool:
        if not isinstance(node, dict):
            return False
        text = node.get("text")
        if isinstance(text, str) and text.strip():
            return True
        children = node.get("content")
        if isinstance(children, list):
            return any(walk(child) for child in children)
        return False

    return walk(content)


def pdf_bytes_to_tiptap(data: bytes) -> dict[str, Any]:
    try:
        document = fitz.open(stream=data, filetype="pdf")
    except Exception as exc:
        raise ValidationAppError("Could not read the PDF.", code="invalid_pdf") from exc

    try:
        if document.page_count > MAX_BLOG_PDF_PAGES:
            raise ValidationAppError(
                f"PDF exceeds {MAX_BLOG_PDF_PAGES} pages.",
                code="too_many_pages",
            )
        lines = _collect_lines(document)
    finally:
        document.close()

    return _lines_to_doc(lines)


async def read_blog_pdf(file: UploadFile) -> dict[str, Any]:
    content_type = (file.content_type or "").lower()
    filename = (file.filename or "").lower()
    if content_type not in {"application/pdf", "application/x-pdf"} and not filename.endswith(
        ".pdf"
    ):
        raise ConflictError("Unsupported file type.", code="invalid_content_type")

    data = await file.read()
    if not data:
        raise ConflictError("Empty file.", code="empty_file")
    if len(data) > MAX_BLOG_PDF_BYTES:
        raise ConflictError("PDF exceeds 10 MB limit.", code="file_too_large")
    if not data.startswith(b"%PDF"):
        raise ConflictError("Unsupported file type.", code="invalid_content_type")
    return pdf_bytes_to_tiptap(data)


def _collect_lines(document: fitz.Document) -> list[_Line]:
    lines: list[_Line] = []
    for page_index, page in enumerate(document):
        data = page.get_text("dict")
        for block in data.get("blocks") or []:
            if block.get("type") != 0:
                continue
            for line in block.get("lines") or []:
                parsed = _parse_line(line, page_index)
                if parsed is not None:
                    lines.append(parsed)
    return lines


def _parse_line(line: dict[str, Any], page: int) -> _Line | None:
    nodes: list[dict[str, Any]] = []
    sizes: list[float] = []
    for span in line.get("spans") or []:
        text = span.get("text")
        if not isinstance(text, str) or not text:
            continue
        if text.strip():
            size = span.get("size")
            if isinstance(size, (int, float)):
                sizes.append(float(size))
        node: dict[str, Any] = {"type": "text", "text": text}
        marks = _span_marks(span)
        if marks:
            node["marks"] = marks
        nodes.append(node)
    if not nodes:
        return None
    raw = "".join(str(node["text"]) for node in nodes)
    plain = raw.strip()
    if not plain:
        return None
    bbox = line.get("bbox") or (0, 0, 0, 0)
    return _Line(
        nodes=nodes,
        plain=plain,
        raw=raw,
        size=max(sizes) if sizes else 12.0,
        x0=float(bbox[0]),
        y0=float(bbox[1]),
        y1=float(bbox[3]),
        page=page,
    )


def _span_marks(span: dict[str, Any]) -> list[dict[str, Any]]:
    flags = span.get("flags")
    flag_bits = int(flags) if isinstance(flags, int) else 0
    font = span.get("font") if isinstance(span.get("font"), str) else ""
    marks: list[dict[str, Any]] = []
    if flag_bits & 16 or _BOLD_FONT_RE.search(font):
        marks.append({"type": "bold"})
    if flag_bits & 2 or _ITALIC_FONT_RE.search(font):
        marks.append({"type": "italic"})
    color = _hex_color(span.get("color"))
    if color is not None:
        marks.append({"type": "textStyle", "attrs": {"color": color}})
    return marks


def _hex_color(value: Any) -> str | None:
    if isinstance(value, bool) or not isinstance(value, int):
        return None
    red = (value >> 16) & 255
    green = (value >> 8) & 255
    blue = value & 255
    if red < 32 and green < 32 and blue < 32:
        return None
    if red > 245 and green > 245 and blue > 245:
        return None
    return f"#{red:02x}{green:02x}{blue:02x}"


def _lines_to_doc(lines: list[_Line]) -> dict[str, Any]:
    if not lines:
        return {"type": "doc", "content": [{"type": "paragraph"}]}

    median = statistics.median(line.size for line in lines)
    content: list[dict[str, Any]] = []
    index = 0
    while index < len(lines):
        line = lines[index]
        bullet = _BULLET_RE.match(line.plain)
        ordered = _ORDERED_RE.match(line.plain)
        if bullet or ordered:
            list_type = "bulletList" if bullet else "orderedList"
            items: list[dict[str, Any]] = []
            while index < len(lines):
                current = lines[index]
                match = (
                    _BULLET_RE.match(current.plain)
                    if list_type == "bulletList"
                    else _ORDERED_RE.match(current.plain)
                )
                if match is None:
                    break
                item_nodes = _strip_prefix(current, match.end())
                index += 1
                while index < len(lines) and _is_list_continuation(current, lines[index], median):
                    item_nodes = _join_nodes(item_nodes, lines[index].nodes)
                    current = lines[index]
                    index += 1
                items.append(
                    {
                        "type": "listItem",
                        "content": [
                            {
                                "type": "paragraph",
                                "content": item_nodes
                                or [{"type": "text", "text": current.plain[match.end() :].strip()}],
                            }
                        ],
                    }
                )
            content.append({"type": list_type, "content": items})
            continue

        level = _heading_level(line.size, median, line.plain)
        if level is not None:
            content.append(
                {
                    "type": "heading",
                    "attrs": {"level": level},
                    "content": _merge_text_nodes(line.nodes),
                }
            )
            index += 1
            continue

        nodes = list(line.nodes)
        previous = line
        index += 1
        while index < len(lines):
            nxt = lines[index]
            if _BULLET_RE.match(nxt.plain) or _ORDERED_RE.match(nxt.plain):
                break
            if _heading_level(nxt.size, median, nxt.plain) is not None:
                break
            if not _same_paragraph(previous, nxt):
                break
            nodes = _join_nodes(nodes, nxt.nodes)
            previous = nxt
            index += 1
        content.append({"type": "paragraph", "content": _merge_text_nodes(nodes)})

    return {"type": "doc", "content": content or [{"type": "paragraph"}]}


def _heading_level(size: float, median: float, plain: str) -> int | None:
    if len(plain) > 160 or median <= 0:
        return None
    if size >= median * 1.55:
        return 2
    if size >= median * 1.28:
        return 3
    if size >= median * 1.12 and len(plain) < 90:
        return 4
    return None


def _same_paragraph(previous: _Line, nxt: _Line) -> bool:
    if nxt.page != previous.page or nxt.y0 < previous.y0 - 1:
        return False
    gap = nxt.y0 - previous.y1
    return gap <= max(6.0, previous.size * 0.85)


def _is_list_continuation(item: _Line, nxt: _Line, median: float) -> bool:
    if _BULLET_RE.match(nxt.plain) or _ORDERED_RE.match(nxt.plain):
        return False
    if _heading_level(nxt.size, median, nxt.plain) is not None:
        return False
    if not _same_paragraph(item, nxt):
        return False
    return nxt.x0 >= item.x0 + 6


def _strip_prefix(line: _Line, plain_end: int) -> list[dict[str, Any]]:
    leading = len(line.raw) - len(line.raw.lstrip())
    remaining = leading + plain_end
    nodes: list[dict[str, Any]] = []
    for node in line.nodes:
        text = str(node["text"])
        if remaining >= len(text):
            remaining -= len(text)
            continue
        if remaining:
            text = text[remaining:]
            remaining = 0
        if not nodes:
            text = text.lstrip()
        if not text:
            continue
        cloned = dict(node)
        cloned["text"] = text
        nodes.append(cloned)
    return _merge_text_nodes(nodes)


def _join_nodes(left: list[dict[str, Any]], right: list[dict[str, Any]]) -> list[dict[str, Any]]:
    if not left:
        return list(right)
    if not right:
        return list(left)
    previous = str(left[-1].get("text") or "")
    spacer = [] if previous.endswith((" ", "-")) else [{"type": "text", "text": " "}]
    return [*left, *spacer, *right]


def _merge_text_nodes(nodes: list[dict[str, Any]]) -> list[dict[str, Any]]:
    merged: list[dict[str, Any]] = []
    for node in nodes:
        text = node.get("text")
        if node.get("type") != "text" or not isinstance(text, str) or not text:
            continue
        if merged and merged[-1].get("marks") == node.get("marks"):
            merged[-1]["text"] = str(merged[-1]["text"]) + text
        else:
            cloned = dict(node)
            cloned["text"] = text
            merged.append(cloned)
    return merged
