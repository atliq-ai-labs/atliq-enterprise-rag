"""Supported document types and the parser (``light`` by default, ``docling`` with the extra)."""

from __future__ import annotations

from pathlib import PurePosixPath
from typing import Any

from atliq.rag import LightParser

from atliq_rag.config import Settings

__all__ = ["SUPPORTED_TYPES", "build_parser", "content_type_for", "is_supported"]

PDF = "application/pdf"
DOCX = "application/vnd.openxmlformats-officedocument.wordprocessingml.document"
XLSX = "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet"
HTML = "text/html"
MARKDOWN = "text/markdown"
PLAIN = "text/plain"

SUPPORTED_TYPES = (PDF, DOCX, HTML, MARKDOWN, PLAIN, XLSX)

_BY_EXTENSION = {
    ".pdf": PDF,
    ".docx": DOCX,
    ".html": HTML,
    ".htm": HTML,
    ".md": MARKDOWN,
    ".markdown": MARKDOWN,
    ".txt": PLAIN,
    ".text": PLAIN,
    ".xlsx": XLSX,
}


def content_type_for(filename: str | None, declared: str | None = None) -> str | None:
    """The supported content type of an upload: from the file extension first (clients often send
    ``application/octet-stream``), else from the declared type. ``None`` when the type is not supported."""
    suffix = PurePosixPath((filename or "").replace("\\", "/")).suffix.lower()
    if suffix in _BY_EXTENSION:
        return _BY_EXTENSION[suffix]
    base = (declared or "").split(";")[0].strip().lower()
    if base == "text/x-markdown":
        return MARKDOWN
    return base if base in SUPPORTED_TYPES else None


def is_supported(content_type: str) -> bool:
    return content_type in SUPPORTED_TYPES


def build_parser(settings: Settings) -> Any:
    """``PARSER=light`` is the default; ``docling`` replaces the PDF, DOCX and HTML parsers (extra ``docling``)."""
    if settings.parser == "docling":
        from atliq.rag import DoclingParser

        return DoclingParser()
    return LightParser()
