"""Uploads, duplicates, replacement in place, spreadsheets, limits and the document endpoints."""

from __future__ import annotations

import io

import pytest
from openpyxl import Workbook

from tests.conftest import CORPUS, Api

pytestmark = pytest.mark.integration


async def test_every_supported_type_reaches_ready_and_reuploading_is_a_duplicate(api: Api) -> None:
    await api.create_collection("docs")
    names = [
        "handbook.pdf",
        "expense-policy.docx",
        "remote-work.md",
        "it-security.html",
        "meeting-notes.txt",
        "org-directory.xlsx",
    ]
    for name in names:
        response = await api.upload("docs", name)
        assert response.status_code == 202, response.text
        body = response.json()
        assert (
            body["duplicate"] is False
            and body["document"]["status"] == "processing"
            and body["job"]["kind"] == "document"
        )
    await api.state.worker.drain()
    documents = (await api.get("/v1/collections/docs/documents")).json()["data"]
    assert len(documents) == len(names)
    assert {d["status"] for d in documents} == {"ready"}, [d["error"] for d in documents]
    for name in names:
        again = await api.upload("docs", name)
        assert again.status_code == 200, name
        assert again.json()["duplicate"] is True and again.json()["job"] is None
    assert len((await api.get("/v1/collections/docs/documents")).json()["data"]) == len(names)


async def test_spreadsheet_rows_become_row_chunks(api: Api) -> None:
    await api.create_collection("docs")
    uploaded = await api.ingest("docs", "org-directory.xlsx")
    doc_id = uploaded["document"]["id"]
    chunks: list[dict[str, object]] = []
    cursor = None
    while True:
        page = (
            await api.get(
                f"/v1/collections/docs/documents/{doc_id}/chunks",
                params={"limit": 200, **({"cursor": cursor} if cursor else {})},
            )
        ).json()
        chunks += page["data"]
        cursor = page["next_cursor"]
        if not cursor:
            break
    assert len(chunks) == 50
    assert all(str(c["text"]).startswith("Name: ") and "; Title: " in str(c["text"]) for c in chunks)
    assert all(c["section"] == "Directory" for c in chunks)
    assert [c["ord"] for c in chunks] == list(range(50))
    assert chunks[0]["metadata"]["sheet"] == "Directory" and chunks[0]["metadata"]["row"]


async def test_replace_in_place_keeps_the_document_id(api: Api) -> None:
    await api.create_collection("docs")
    first = await api.ingest(
        "docs", "policy.md", content=b"# Policy\n\nThe refund window is thirty days.", external_id="policy.md"
    )
    doc_id = first["document"]["id"]
    chunk_ids = [
        c["id"] for c in (await api.get(f"/v1/collections/docs/documents/{doc_id}/chunks")).json()["data"]
    ]
    second = await api.ingest(
        "docs", "policy.md", content=b"# Policy\n\nThe refund window is sixty days.", external_id="policy.md"
    )
    assert second["document"]["id"] == doc_id and second["duplicate"] is False
    documents = (await api.get("/v1/collections/docs/documents")).json()["data"]
    assert len(documents) == 1 and documents[0]["status"] == "ready"
    chunks = (await api.get(f"/v1/collections/docs/documents/{doc_id}/chunks")).json()["data"]
    assert [c["id"] for c in chunks] != chunk_ids
    assert "sixty" in " ".join(c["text"] for c in chunks) and "thirty" not in " ".join(
        c["text"] for c in chunks
    )
    hits = (await api.query("docs", "refund window")).json()["results"]
    assert hits and all(h["document_id"] == doc_id for h in hits)
    assert "sixty" in hits[0]["text"]


async def test_metadata_is_stored_as_strings_and_lists(api: Api) -> None:
    await api.create_collection("docs")
    response = await api.upload(
        "docs",
        "w.md",
        content=b"# W\n\nWarranty text.",
        metadata={"allowed_roles": ["a", "b"], "year": 2025, "tier": "gold"},
    )
    assert response.status_code == 202
    metadata = response.json()["document"]["metadata"]
    assert metadata == {"allowed_roles": ["a", "b"], "year": "2025", "tier": "gold"}
    await api.state.worker.drain()
    hit = (await api.query("docs", "warranty")).json()["results"][0]
    assert hit["metadata"]["allowed_roles"] == ["a", "b"] and hit["metadata"]["year"] == "2025"
    assert (
        hit["metadata"]["title"]
        and hit["metadata"]["doc_id"]
        and hit["metadata"]["content_type"] == "text/markdown"
    )


@pytest.mark.parametrize("bad", [{"n": {"a": 1}}, {"flag": True}, {"x": [1, {"y": 2}]}, {"x": None}])
async def test_invalid_metadata_is_rejected(api: Api, bad: dict[str, object]) -> None:
    await api.create_collection("docs")
    response = await api.upload("docs", "w.md", content=b"# W\n\ntext", metadata=bad)
    assert response.status_code == 422
    assert response.json()["error"]["code"] == "VALIDATION_ERROR"
    not_object = await api.post(
        "/v1/collections/docs/documents", files={"file": ("w.md", b"# W\n\ntext")}, data={"metadata": "[1]"}
    )
    assert not_object.status_code == 422


async def test_unsupported_type_and_limits(api: Api) -> None:
    await api.create_collection("docs")
    unsupported = await api.upload("docs", "image.png", content=b"\x89PNG\r\n")
    assert unsupported.status_code == 415
    assert unsupported.json()["error"]["code"] == "UNSUPPORTED_MEDIA_TYPE"
    empty = await api.upload("docs", "empty.txt", content=b"")
    assert empty.status_code == 422
    big = await api.upload("docs", "big.txt", content=b"x" * (api.state.settings.max_upload_bytes + 1))
    assert big.status_code == 413 and big.json()["error"]["code"] == "PAYLOAD_TOO_LARGE"


async def test_a_document_that_cannot_be_parsed_fails_and_the_job_reports_it(api: Api) -> None:
    await api.create_collection("docs")
    body = (await api.upload("docs", "broken.pdf", content=b"%PDF-1.4 this is not a pdf")).json()
    await api.state.worker.drain()
    document = (await api.get(f"/v1/collections/docs/documents/{body['document']['id']}")).json()
    assert document["status"] == "failed" and document["error"]
    job = (await api.get(f"/v1/jobs/{body['job']['id']}")).json()
    assert job["status"] == "failed" and job["failed"] == 1 and job["processed"] == 0
    # fixing the file under the same name retries the document
    fixed = await api.ingest("docs", "broken.pdf", content=(CORPUS / "returns-policy.pdf").read_bytes())
    assert (await api.get(f"/v1/collections/docs/documents/{fixed['document']['id']}")).json()[
        "status"
    ] == "ready"


async def test_a_file_without_text_fails_with_a_reason(api: Api) -> None:
    await api.create_collection("docs")
    buffer = io.BytesIO()
    Workbook().save(buffer)  # a workbook with no cells
    body = (await api.upload("docs", "empty.xlsx", content=buffer.getvalue())).json()
    await api.state.worker.drain()
    document = (await api.get(f"/v1/collections/docs/documents/{body['document']['id']}")).json()
    assert document["status"] == "failed" and "text" in document["error"]


async def test_filter_documents_by_status_and_metadata(api: Api) -> None:
    await api.create_collection("docs")
    await api.ingest(
        "docs", "a.md", content=b"# A\n\nalpha text", metadata={"team": "hr", "tags": ["x", "y"]}
    )
    await api.ingest("docs", "b.md", content=b"# B\n\nbeta text", metadata={"team": "it"})
    await api.ingest("docs", "c.pdf", content=b"not a pdf")
    listed = lambda **params: api.get("/v1/collections/docs/documents", params=params)  # noqa: E731
    assert len((await listed()).json()["data"]) == 3
    assert [d["title"] for d in (await listed(status="failed")).json()["data"]] == ["c.pdf"]
    assert len((await listed(**{"filter.team": "hr"})).json()["data"]) == 1
    assert (
        len((await listed(**{"filter.tags": "y"})).json()["data"]) == 1
    )  # a list-valued field that contains the value
    assert (await listed(**{"filter.team": "none"})).json()["data"] == []
    assert (await listed(status="weird")).status_code == 422
    page = (await listed(limit=2)).json()
    assert len(page["data"]) == 2 and page["next_cursor"]
    rest = (await listed(limit=2, cursor=page["next_cursor"])).json()
    assert len(rest["data"]) == 1 and rest["next_cursor"] is None


async def test_reindex_and_delete(api: Api) -> None:
    await api.create_collection("docs")
    uploaded = await api.ingest("docs", "warranty.md")
    doc_id = uploaded["document"]["id"]
    before = [
        c["id"] for c in (await api.get(f"/v1/collections/docs/documents/{doc_id}/chunks")).json()["data"]
    ]
    response = await api.post(f"/v1/collections/docs/documents/{doc_id}/reindex")
    assert response.status_code == 202 and response.json()["kind"] == "reindex"
    await api.state.worker.drain()
    assert (await api.get(f"/v1/jobs/{response.json()['id']}")).json()["status"] == "succeeded"
    after = [
        c["id"] for c in (await api.get(f"/v1/collections/docs/documents/{doc_id}/chunks")).json()["data"]
    ]
    assert after and after != before
    assert (await api.state.blobs.read(doc_id)) is not None
    assert (await api.delete(f"/v1/collections/docs/documents/{doc_id}")).status_code == 204
    assert (await api.get(f"/v1/collections/docs/documents/{doc_id}")).status_code == 404
    assert (await api.state.blobs.read(doc_id)) is None
    assert (await api.query("docs", "warranty")).json()["results"] == []
    missing = await api.post(f"/v1/collections/docs/documents/{doc_id}/reindex")
    assert missing.status_code == 404 and missing.json()["error"]["code"] == "DOCUMENT_NOT_FOUND"


async def test_jobs_left_running_are_queued_again_at_startup(api: Api) -> None:
    from sqlalchemy import text

    await api.create_collection("docs")
    response = await api.upload("docs", "w.md", content=b"# W\n\nwarranty text for the restart test")
    job_id = response.json()["job"]["id"]
    await api.state.worker.drain()
    async with api.state.db.session() as session:
        await session.execute(
            text("UPDATE ingest_jobs SET status = 'running', finished_at = NULL WHERE id = :id"),
            {"id": job_id},
        )
    await api.state.worker.stop()
    await api.state.worker.start()  # a start-up re-queues jobs left running
    await api.state.worker.drain()
    assert (await api.get(f"/v1/jobs/{job_id}")).json()["status"] == "succeeded"
