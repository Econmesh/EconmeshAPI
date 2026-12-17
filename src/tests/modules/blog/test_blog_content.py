"""Blog content sanitizing and PDF import."""

from __future__ import annotations

import fitz
import pytest
from fastapi import UploadFile
from src.core.exceptions import ConflictError, ValidationAppError
from src.modules.blog.pdf_import import (
    MAX_BLOG_PDF_PAGES,
    pdf_bytes_to_tiptap,
    read_blog_pdf,
)
from src.modules.blog.service import sanitize_tiptap_json
from starlette.datastructures import Headers

pytestmark = pytest.mark.unit


def test_sanitize_keeps_hex_color_and_highlight() -> None:
    cleaned = sanitize_tiptap_json(
        {
            "type": "doc",
            "content": [
                {
                    "type": "heading",
                    "attrs": {"level": 3, "id": "nope"},
                    "content": [{"type": "text", "text": "Secao"}],
                },
                {
                    "type": "paragraph",
                    "content": [
                        {
                            "type": "text",
                            "text": "Oi",
                            "marks": [
                                {
                                    "type": "textStyle",
                                    "attrs": {"color": "#b45309", "onclick": "alert(1)"},
                                },
                                {"type": "highlight", "attrs": {"color": "rgb(0,0,0)"}},
                                {"type": "highlight", "attrs": {"color": "#fde047"}},
                                {"type": "bold"},
                                {"type": "evil"},
                            ],
                        }
                    ],
                },
            ],
        }
    )

    heading = cleaned["content"][0]
    assert heading["attrs"] == {"level": 3}
    marks = cleaned["content"][1]["content"][0]["marks"]
    assert marks == [
        {"type": "textStyle", "attrs": {"color": "#b45309"}},
        {"type": "highlight", "attrs": {"color": "#fde047"}},
        {"type": "bold"},
    ]


def test_sanitize_drops_invalid_heading_level() -> None:
    cleaned = sanitize_tiptap_json(
        {
            "type": "doc",
            "content": [
                {
                    "type": "heading",
                    "attrs": {"level": "2"},
                    "content": [{"type": "text", "text": "Titulo"}],
                }
            ],
        }
    )
    assert cleaned["content"][0]["attrs"]["level"] == 2


def _sample_pdf() -> bytes:
    document = fitz.open()
    page = document.new_page()
    page.insert_text((72, 80), "Titulo grande", fontsize=24, fontname="helv")
    page.insert_text((72, 130), "Texto normal", fontsize=12, fontname="helv")
    page.insert_text((72, 160), "Negrito", fontsize=12, fontname="hebo")
    page.insert_text((72, 190), "Italico", fontsize=12, fontname="heit")
    page.insert_text(
        (72, 220),
        "Vermelho",
        fontsize=12,
        fontname="helv",
        color=(1, 0, 0),
    )
    page.insert_text((72, 260), "- Item um", fontsize=12, fontname="helv")
    page.insert_text((72, 280), "- Item dois", fontsize=12, fontname="helv")
    data = document.tobytes()
    document.close()
    return data


def _walk_text(node: dict) -> list[tuple[str, list[dict]]]:
    found: list[tuple[str, list[dict]]] = []

    def walk(current: dict) -> None:
        text = current.get("text")
        if isinstance(text, str):
            found.append((text, list(current.get("marks") or [])))
        for child in current.get("content") or []:
            if isinstance(child, dict):
                walk(child)

    walk(node)
    return found


def test_pdf_bytes_to_tiptap_keeps_formatting() -> None:
    content = sanitize_tiptap_json(pdf_bytes_to_tiptap(_sample_pdf()))
    heading = content["content"][0]
    assert heading["type"] == "heading"
    assert heading["attrs"]["level"] == 2
    assert heading["content"][0]["text"] == "Titulo grande"

    texts = dict(_walk_text(content))
    assert any(mark["type"] == "bold" for mark in texts["Negrito"])
    assert any(mark["type"] == "italic" for mark in texts["Italico"])
    color_marks = [mark for mark in texts["Vermelho"] if mark["type"] == "textStyle"]
    assert color_marks == [{"type": "textStyle", "attrs": {"color": "#ff0000"}}]

    lists = [node for node in content["content"] if node["type"] == "bulletList"]
    assert len(lists) == 1
    items = [item["content"][0]["content"][0]["text"] for item in lists[0]["content"]]
    assert items == ["Item um", "Item dois"]


def test_pdf_page_limit() -> None:
    document = fitz.open()
    for _ in range(MAX_BLOG_PDF_PAGES + 1):
        document.new_page()
    data = document.tobytes()
    document.close()

    with pytest.raises(ValidationAppError, match="40"):
        pdf_bytes_to_tiptap(data)


async def test_read_blog_pdf_rejects_non_pdf() -> None:
    file = UploadFile(
        filename="nota.txt",
        file=_BytesIO(b"nao e pdf"),
        headers=Headers({"content-type": "text/plain"}),
    )
    with pytest.raises(ConflictError, match="Unsupported file type"):
        await read_blog_pdf(file)


class _BytesIO:
    def __init__(self, data: bytes) -> None:
        self._data = data

    async def read(self, size: int = -1) -> bytes:
        return self._data if size < 0 else self._data[:size]
