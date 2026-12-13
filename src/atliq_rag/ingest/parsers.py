"""Supported document types and the parser (``light`` by default, ``docling`` where it is installed)."""

from __future__ import annotations

import logging
from pathlib import PurePosixPath
from typing import Any

from atliq.rag import LightParser
from atliq.rag.protocols import Block

from atliq_rag.config import Settings

__all__ = ["SUPPORTED_TYPES", "ServiceParser", "build_parser", "content_type_for", "is_supported"]

log = logging.getLogger("atliq_rag.parser")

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


class ServiceParser(LightParser):
    """The parser of the service: the light parser, with Docling taking PDF, DOCX and HTML when it is enabled.

    Docling is an optional, heavy package. It is enabled only where it is installed (``Settings.effective_parser``)
    and never makes ingestion fail: when it cannot read a document (its models are unavailable, the layout is
    unsupported) the light parser reads that document instead and the reason goes to the log, not to the user.
    """

    def __init__(self, *, use_docling: bool = False) -> None:
        super().__init__()
        self._docling: Any = None
        if use_docling:
            from atliq.rag import DoclingParser

            self._docling = DoclingParser()
        self.name = "docling" if use_docling else "light"

    def parse(self, content: bytes, content_type: str, filename: str) -> list[Block]:
        if self._docling is not None and content_type_for(filename, content_type) in (PDF, DOCX, HTML):
            try:
                blocks: list[Block] = self._docling.parse(content, content_type, filename)
                if blocks:
                    return blocks
            except Exception as exc:
                log.warning(
                    "docling could not read the document, using the light parser",
                    extra={"file": filename, "error": str(exc)[:300]},
                )
        return super().parse(content, content_type, filename)


def build_parser(settings: Settings) -> Any:
    """The light parser; ``PARSER=docling`` adds Docling for PDF, DOCX and HTML where the package is installed
    (without it the light parser is used and nothing asks for an install)."""
    return ServiceParser(use_docling=settings.effective_parser == "docling")
