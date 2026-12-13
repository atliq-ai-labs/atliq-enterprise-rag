"""The parser setup never asks the reader to install a package: Docling is optional, the image does not carry it."""

from __future__ import annotations

from typing import Any

import pytest
from atliq.errors import ConnectorError
from atliq.rag import LightParser
from atliq.rag.protocols import Block

from atliq_rag import config
from atliq_rag.config import Settings
from atliq_rag.core.errors import failure_text
from atliq_rag.ingest.parsers import ServiceParser, build_parser
from tests.conftest import CORPUS

DOCLING_MISSING = "DoclingParser needs docling: pip install 'atliq-sdk[docling]'"

#: every file type the service accepts, as a real file
REAL_FILES = [
    "handbook.pdf",
    "returns-policy.pdf",
    "expense-policy.docx",
    "onboarding-checklist.docx",
    "org-directory.xlsx",
    "parts-catalog.xlsx",
    "it-security.html",
    "index.html",
    "remote-work.md",
    "meeting-notes.txt",
]


class BrokenDocling:
    """Stands in for Docling when it cannot work: not installed, or its models are unavailable."""

    def __init__(self, error: Exception) -> None:
        self.error = error
        self.calls = 0

    def parse(self, content: bytes, content_type: str, filename: str) -> list[Block]:
        self.calls += 1
        raise self.error


class WorkingDocling:
    def __init__(self) -> None:
        self.files: list[str] = []

    def parse(self, content: bytes, content_type: str, filename: str) -> list[Block]:
        self.files.append(filename)
        return [Block(type="paragraph", text="read by docling")]


def _docling(parser: ServiceParser, stand_in: Any) -> ServiceParser:
    parser._docling = stand_in
    parser.name = "docling"
    return parser


@pytest.fixture
def docling_absent(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(config, "docling_installed", lambda: False)


def test_docling_is_used_only_where_it_is_installed(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(config, "docling_installed", lambda: False)
    asked = Settings(parser="docling")
    assert asked.effective_parser == "light" and asked.parser_fallback is True
    assert Settings(parser="light").parser_fallback is False

    monkeypatch.setattr(config, "docling_installed", lambda: True)
    assert asked.effective_parser == "docling" and asked.parser_fallback is False
    assert Settings(parser="light").effective_parser == "light"


@pytest.mark.usefixtures("docling_absent")
def test_the_parser_asked_for_but_not_installed_is_the_light_one() -> None:
    parser = build_parser(Settings(parser="docling"))
    assert isinstance(parser, LightParser) and parser.name == "light"


@pytest.mark.usefixtures("docling_absent")
@pytest.mark.parametrize("name", REAL_FILES)
@pytest.mark.parametrize("requested", ["light", "docling"])
def test_every_supported_file_type_parses_without_optional_packages(name: str, requested: str) -> None:
    parser = build_parser(Settings(parser=requested))
    blocks = parser.parse((CORPUS / name).read_bytes(), "application/octet-stream", name)
    assert blocks and all(block.text.strip() for block in blocks)


@pytest.mark.parametrize(
    "error",
    [
        ConnectorError(DOCLING_MISSING),
        ConnectorError("docling failed on 'handbook.pdf': could not download the layout model"),
        ImportError("No module named 'docling'"),
        RuntimeError("out of memory"),
    ],
)
def test_when_docling_cannot_read_a_document_the_light_parser_does(error: Exception) -> None:
    broken = BrokenDocling(error)
    parser = _docling(ServiceParser(), broken)
    for name in ("handbook.pdf", "expense-policy.docx", "it-security.html"):
        blocks = parser.parse((CORPUS / name).read_bytes(), "application/octet-stream", name)
        assert blocks
    assert broken.calls == 3


def test_docling_takes_pdf_docx_and_html_only() -> None:
    working = WorkingDocling()
    parser = _docling(ServiceParser(), working)
    for name in ("handbook.pdf", "expense-policy.docx", "it-security.html"):
        blocks = parser.parse((CORPUS / name).read_bytes(), "application/octet-stream", name)
        assert [b.text for b in blocks] == ["read by docling"]
    for name in ("remote-work.md", "meeting-notes.txt", "org-directory.xlsx"):
        blocks = parser.parse((CORPUS / name).read_bytes(), "application/octet-stream", name)
        assert blocks and blocks[0].text != "read by docling"
    assert working.files == ["handbook.pdf", "expense-policy.docx", "it-security.html"]


def test_a_file_that_neither_parser_can_read_still_fails_with_a_plain_reason() -> None:
    parser = _docling(ServiceParser(), BrokenDocling(ConnectorError(DOCLING_MISSING)))
    with pytest.raises(Exception) as caught:  # noqa: PT011 - the light parser's own error on a broken PDF
        parser.parse(b"%PDF-1.4 this is not a pdf", "application/pdf", "broken.pdf")
    assert "pip install" not in failure_text(caught.value)


@pytest.mark.parametrize(
    "error",
    [
        ConnectorError(DOCLING_MISSING),
        ConnectorError("parsing this format needs 'pypdf': pip install 'atliq-sdk[rag]'"),
        ConnectorError("FastEmbedEmbedder needs fastembed: pip install 'atliq-sdk[rag]'"),
        ImportError("No module named 'docling'"),
        ModuleNotFoundError("No module named 'torch'"),
    ],
)
def test_a_missing_package_never_reaches_the_reader_as_an_install_hint(error: Exception) -> None:
    text = failure_text(error)
    assert (
        "pip" not in text
        and "install" not in text.replace("installation", "")
        and "docling" not in text.lower()
    )
    assert "service log" in text


def test_other_failures_keep_their_reason() -> None:
    assert failure_text(ValueError("the file is empty")) == "ValueError: the file is empty"
    assert failure_text(ConnectorError("docling failed on 'a.pdf': bad page")) == (
        "ConnectorError: docling failed on 'a.pdf': bad page"
    )
