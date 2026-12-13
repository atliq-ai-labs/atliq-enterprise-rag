"""``PARSER=docling`` on an installation without Docling, and a component that is missing: no install hints in the API."""

from __future__ import annotations

import dataclasses
from typing import Any

import pytest
from atliq.errors import ConnectorError

from atliq_rag import config
from atliq_rag.config import Settings
from tests.api.test_ui import Ui
from tests.conftest import VIEWER_KEY, Api

pytestmark = pytest.mark.integration

NAMES = [
    "handbook.pdf",
    "returns-policy.pdf",
    "expense-policy.docx",
    "it-security.html",
    "remote-work.md",
    "meeting-notes.txt",
    "org-directory.xlsx",
]


@pytest.fixture
def settings(settings: Settings, monkeypatch: pytest.MonkeyPatch) -> Settings:
    """The service configured with ``PARSER=docling`` where the docling package is not installed."""
    monkeypatch.setattr(config, "docling_installed", lambda: False)
    return dataclasses.replace(settings, parser="docling")


async def test_parser_docling_without_docling_ingests_every_type_and_reports_the_light_parser(
    api: Api,
) -> None:
    await api.create_collection("docs")
    for name in NAMES:
        body = await api.ingest("docs", name)
        document = (await api.get(f"/v1/collections/docs/documents/{body['document']['id']}")).json()
        assert document["status"] == "ready", (name, document)
        assert document["error"] is None
    assert (await api.get("/v1/version", key=VIEWER_KEY)).json()["parser"] == "light"
    hits = (await api.query("docs", "annual leave", mode="keyword")).json()["results"]
    assert hits


async def test_a_missing_package_is_logged_and_never_shown_as_an_install_hint(api: Api) -> None:
    class Missing:
        name = "docling"

        def parse(self, content: bytes, content_type: str, filename: str) -> Any:
            raise ConnectorError("DoclingParser needs docling: pip install 'atliq-sdk[docling]'")

    api.state.pipelines.parser = Missing()
    await api.create_collection("docs")
    body = await api.ingest("docs", "handbook.pdf")
    document = (await api.get(f"/v1/collections/docs/documents/{body['document']['id']}")).json()
    assert document["status"] == "failed"
    assert "pip install" not in document["error"] and "docling" not in document["error"].lower()
    job = (await api.get(f"/v1/jobs/{body['job']['id']}")).json()
    assert job["status"] == "failed" and "pip install" not in (job["error"] or "")


async def test_a_failure_stored_with_an_install_hint_is_shown_plainly_and_a_reindex_repairs_it(
    api: Api,
) -> None:
    """Reasons stored by an earlier version (the explorer's own rows) must not show the hint either."""
    created = await api.create_collection("docs")
    document_id = (await api.ingest("docs", "remote-work.md"))["document"]["id"]
    await api.state.worker._fail_document(
        document_id, "ConnectorError: DoclingParser needs docling: pip install 'atliq-sdk[docling]'"
    )

    document = (await api.get(f"/v1/collections/docs/documents/{document_id}")).json()
    assert document["status"] == "failed" and "not available in this installation" in document["error"]
    listed = (await api.get("/v1/collections/docs/documents")).json()["data"]
    assert [d["error"] for d in listed if d["status"] == "failed"] == [document["error"]]

    browser = Ui(api)
    try:
        assert (await browser.login()).status_code == 303
        base = f"/ui/pipelines/{created['id']}"
        rows = await browser.hx_get(f"{base}/documents")
        assert "not available in this installation" in rows.text
        for path in (
            f"{base}/documents",
            f"{base}/documents/{document_id}",
            f"{base}/summary",
            f"{base}/jobs",
        ):
            page = await browser.hx_get(path)
            assert page.status_code == 200, path
            assert "pip install" not in page.text and "needs docling" not in page.text, path

        assert (await browser.post(f"{base}/documents/{document_id}/reindex")).status_code in (200, 202)
        await api.state.worker.drain()
    finally:
        await browser.http.aclose()
    repaired = (await api.get(f"/v1/collections/docs/documents/{document_id}")).json()
    assert repaired["status"] == "ready" and repaired["error"] is None
