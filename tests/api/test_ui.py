"""The explorer UI: sessions, pages, partial swaps, toasts, and every action it offers."""

from __future__ import annotations

import json
import re
from collections.abc import AsyncIterator
from typing import Any

import httpx
import pytest

from tests.conftest import CORPUS, Api

pytestmark = pytest.mark.integration

HX = {"HX-Request": "true"}


class Ui:
    """A browser: cookies, and the CSRF header htmx would send."""

    def __init__(self, api: Api) -> None:
        transport = httpx.ASGITransport(app=api.app)
        self.http = httpx.AsyncClient(transport=transport, base_url="http://test", timeout=30)
        self.api = api
        self.csrf = ""

    async def login(self, user: str = "admin", password: str = "secret-password") -> httpx.Response:
        response = await self.http.post("/ui/login", data={"username": user, "password": password})
        if response.status_code == 303:
            page = await self.http.get("/ui/pipelines")
            self.csrf = re.search(r'data-csrf="([0-9a-f]+)"', page.text).group(1)  # type: ignore[union-attr]
        return response

    def headers(self, **extra: str) -> dict[str, str]:
        return {"X-CSRF-Token": self.csrf, **HX, **extra}

    async def get(self, path: str, **kw: Any) -> httpx.Response:
        return await self.http.get(path, **kw)

    async def hx_get(self, path: str, **kw: Any) -> httpx.Response:
        return await self.http.get(path, headers=HX, **kw)

    async def post(self, path: str, **kw: Any) -> httpx.Response:
        return await self.http.post(path, headers=self.headers(), **kw)

    async def patch(self, path: str, **kw: Any) -> httpx.Response:
        return await self.http.patch(path, headers=self.headers(), **kw)

    async def delete(self, path: str, **kw: Any) -> httpx.Response:
        return await self.http.request("DELETE", path, headers=self.headers(), **kw)


@pytest.fixture
async def ui(api: Api) -> AsyncIterator[Ui]:
    browser = Ui(api)
    assert (await browser.login()).status_code == 303
    try:
        yield browser
    finally:
        await browser.http.aclose()


async def test_the_service_address_leads_to_the_explorer(api: Api) -> None:
    """Opening the bare address in a browser lands on the sign-in page, not on a JSON error."""
    transport = httpx.ASGITransport(app=api.app)
    async with httpx.AsyncClient(transport=transport, base_url="http://test", timeout=30) as http:
        root = await http.get("/")
        assert root.status_code == 303 and root.headers["location"] == "/ui"
        landed = await http.get("/", follow_redirects=True)
        assert landed.status_code == 200 and "Sign in" in landed.text
        # the API is untouched: unknown API paths still answer with the JSON error
        missing = await http.get("/v1/nothing-here")
        assert missing.status_code in (401, 404) and missing.headers["content-type"].startswith(
            "application/json"
        )


def toast_of(response: httpx.Response) -> dict[str, Any]:
    return dict(json.loads(response.headers["hx-trigger"])["toast"])


async def make(ui: Ui, name: str = "docs") -> dict[str, Any]:
    created = await ui.api.create_collection(name)
    return created


# ------------------------------------------------------------------------------------------- sessions


async def test_pages_need_a_session(api: Api) -> None:
    browser = Ui(api)
    try:
        page = await browser.get("/ui/pipelines")
        assert page.status_code == 303 and page.headers["location"].startswith("/ui/login")
        partial = await browser.hx_get("/ui/pipelines/col_x/documents")
        assert partial.status_code == 401 and partial.headers["hx-redirect"] == "/ui/login"
        assert (await browser.get("/ui/login")).status_code == 200
        assert (await browser.get("/ui")).headers["location"] == "/ui/pipelines"
    finally:
        await browser.http.aclose()


async def test_login_checks_the_account_and_sets_a_safe_cookie(api: Api) -> None:
    browser = Ui(api)
    try:
        wrong = await browser.http.post("/ui/login", data={"username": "admin", "password": "nope"})
        assert (
            wrong.status_code == 401
            and "do not match" in wrong.text
            and 'name="username" class="au-input"' in wrong.text.replace("\n", " ")
            or "do not match" in wrong.text
        )
        assert "set-cookie" not in wrong.headers
        good = await browser.http.post(
            "/ui/login", data={"username": "admin", "password": "secret-password", "next": "/ui/keys"}
        )
        assert good.status_code == 303 and good.headers["location"] == "/ui/keys"
        cookie = good.headers["set-cookie"]
        assert "HttpOnly" in cookie and "SameSite=lax" in cookie and "atliq_rag_session=" in cookie
        elsewhere = await browser.http.post(
            "/ui/login",
            data={"username": "admin", "password": "secret-password", "next": "https://evil.example/"},
        )
        assert elsewhere.headers["location"] == "/ui/pipelines"
        assert (await browser.get("/ui/keys")).status_code == 200
    finally:
        await browser.http.aclose()


async def test_a_forged_or_tampered_cookie_is_refused(api: Api) -> None:
    browser = Ui(api)
    try:
        browser.http.cookies.set("atliq_rag_session", "YWRtaW58OTk5OTk5OTk5OQ.0000", domain="test")
        assert (await browser.get("/ui/pipelines")).status_code == 303
    finally:
        await browser.http.aclose()


async def test_state_changing_requests_need_the_csrf_token(ui: Ui) -> None:
    refused = await ui.http.post("/ui/pipelines", data={"name": "x"})
    assert refused.status_code == 403
    wrong_origin = await ui.http.post(
        "/ui/pipelines", data={"name": "x"}, headers={**ui.headers(), "Origin": "http://evil.example"}
    )
    assert wrong_origin.status_code == 403
    form = {
        "name": "ok-name",
        "chunk_max_tokens": "480",
        "chunk_overlap_tokens": "64",
        "mode": "hybrid",
        "top_k": "8",
    }
    assert (await ui.post("/ui/pipelines", data=form)).status_code == 204


async def test_logout_clears_the_session(ui: Ui) -> None:
    response = await ui.post("/ui/logout")
    assert response.status_code == 204 and response.headers["hx-redirect"] == "/ui/login"
    ui.http.cookies.clear()
    assert (await ui.get("/ui/pipelines")).status_code == 303


async def test_the_pages_use_only_vendored_assets(ui: Ui) -> None:
    await make(ui)
    pages = [
        "/ui/pipelines",
        "/ui/search",
        "/ui/answer",
        "/ui/keys",
        "/ui/queries",
        "/ui/about",
        "/ui/about/known-limitations",
    ]
    for path in pages:
        html = (await ui.get(path)).text
        assert not re.findall(r'(?:src|href)="https?://(?!localhost)[^"]*\.(?:js|css|woff2?)', html), path
        assert "/ui/static/atliq-ui/atliq-ui.css" in html and "/ui/static/htmx.min.js" in html
    login = await ui.http.get("/ui/login", follow_redirects=False)
    assert login.status_code in (200, 303)
    for asset in (
        "atliq-ui/atliq-ui.css",
        "atliq-ui/theme.js",
        "atliq-ui/halftone.js",
        "atliq-ui/fonts/inter-latin-wght-normal.woff2",
        "htmx.min.js",
        "app.js",
        "app.css",
    ):
        assert (await ui.get(f"/ui/static/{asset}")).status_code == 200, asset


# ------------------------------------------------------------------------------------------- pipelines


async def test_pipelines_page_shows_stats_and_rows(ui: Ui) -> None:
    empty = (await ui.get("/ui/pipelines")).text
    assert "No pipelines yet" in empty and "data-au-halftone" in empty and "Create a pipeline" in empty
    await make(ui, "handbook")
    await ui.api.ingest("handbook", "warranty.md")
    page = (await ui.get("/ui/pipelines")).text
    assert "handbook" in page and "Queries today" in page and 'href="/ui/pipelines/col_' in page
    assert "No pipelines yet" not in page
    for label in ("Pipelines", "Documents", "Chunks"):
        assert label in page


async def test_create_a_pipeline_with_live_and_server_validation(ui: Ui) -> None:
    ok = await ui.post(
        "/ui/pipelines",
        data={
            "name": "policies",
            "description": "HR",
            "chunk_max_tokens": "300",
            "chunk_overlap_tokens": "30",
            "mode": "keyword",
            "top_k": "4",
        },
    )
    assert ok.status_code == 204
    location = json.loads(ok.headers["hx-location"])
    assert location["path"].startswith("/ui/pipelines/col_") and location["target"] == "body"
    made = (await ui.api.get("/v1/collections/policies")).json()
    assert made["chunk_max_tokens"] == 300 and made["settings"]["retrieval"] == {
        "mode": "keyword",
        "top_k": 4,
    }
    too_big = await ui.post(
        "/ui/pipelines",
        data={
            "name": "big",
            "chunk_max_tokens": "500",
            "chunk_overlap_tokens": "64",
            "mode": "hybrid",
            "top_k": "8",
        },
    )
    assert too_big.status_code == 422 and "+ 32" in too_big.text and 'aria-invalid="true"' in too_big.text
    assert 'value="big"' in too_big.text  # the form keeps what was typed
    duplicate = await ui.post(
        "/ui/pipelines",
        data={
            "name": "policies",
            "chunk_max_tokens": "480",
            "chunk_overlap_tokens": "64",
            "mode": "hybrid",
            "top_k": "8",
        },
    )
    assert duplicate.status_code == 409 and "already exists" in duplicate.text
    bad_number = await ui.post(
        "/ui/pipelines",
        data={
            "name": "n1",
            "chunk_max_tokens": "abc",
            "chunk_overlap_tokens": "64",
            "mode": "hybrid",
            "top_k": "8",
        },
    )
    assert bad_number.status_code == 422 and "whole number" in bad_number.text
    bad_name = await ui.post(
        "/ui/pipelines",
        data={
            "name": "bad name",
            "chunk_max_tokens": "480",
            "chunk_overlap_tokens": "64",
            "mode": "hybrid",
            "top_k": "8",
        },
    )
    assert bad_name.status_code == 422


async def test_pipeline_detail_and_its_tabs(ui: Ui) -> None:
    created = await make(ui)
    await ui.api.ingest("docs", "warranty.md", metadata={"team": "support"})
    page = (await ui.get(f"/ui/pipelines/{created['id']}")).text
    for stage in ("Sources", "Parse", "Chunk", "Metadata", "Embed", "Index", "Retrieve", "Answer"):
        assert f'<span class="au-step__label">{stage}</span>' in page
    assert (
        "Northwind Outfitters Warranty Terms" in page
        and "team: support" in page
        and "Drop files here" in page
    )
    assert 'role="tablist"' in page and "Export as code" in page and "Run ingestion" in page
    sources = await ui.hx_get(f"/ui/pipelines/{created['id']}/tab/sources")
    assert "No sources yet" in sources.text and 'data-tab-active="sources"' in sources.text
    jobs = await ui.hx_get(f"/ui/pipelines/{created['id']}/tab/jobs")
    assert "Upload" in jobs.text and "Succeeded" in jobs.text and "every 2s" not in jobs.text
    assert (await ui.get(f"/ui/pipelines/{created['id']}?tab=jobs")).text.count('aria-selected="true"') == 1
    missing = await ui.get("/ui/pipelines/col_nothing")
    assert (
        missing.status_code == 404 and "No collection" in missing.text and "Back to pipelines" in missing.text
    )
    toast = await ui.hx_get("/ui/pipelines/col_nothing/tab/jobs")
    assert (
        toast.status_code == 404
        and toast_of(toast)["kind"] == "error"
        and toast.headers["hx-reswap"] == "none"
    )


async def test_every_stage_has_a_panel_with_the_sdk_code(ui: Ui) -> None:
    created = await make(ui)
    expected = {
        "sources": "FolderSource",
        "parse": "LightParser",
        "chunk": "StructureChunker(max_tokens=480, overlap=64)",
        "metadata": "MetadataFromPath",
        "embed": "HashEmbedder",
        "index": "PgVectorIndex",
        "retrieve": "HybridRetriever(top_k=8)",
        "answer": "NumberedCitationAnswerer",
    }
    for stage, snippet in expected.items():
        response = await ui.hx_get(f"/ui/pipelines/{created['id']}/stage/{stage}")
        assert response.status_code == 200, stage
        assert (
            snippet in response.text and "au-code__copy" in response.text and 'role="dialog"' in response.text
        ), stage
        editable = stage in ("retrieve", "answer")
        assert ("<form" in response.text) == editable, stage
        assert ("Read-only" in response.text) == (not editable), stage
    assert (await ui.hx_get(f"/ui/pipelines/{created['id']}/stage/nonsense")).status_code == 404


async def test_retrieve_and_answer_settings_are_editable_with_an_undo(ui: Ui) -> None:
    created = await make(ui)
    base = f"/ui/pipelines/{created['id']}/settings"
    saved = await ui.patch(f"{base}/retrieve", data={"mode": "vector", "top_k": "5"})
    assert saved.status_code == 200
    toast = toast_of(saved)
    assert toast["undo"]["values"] == {"mode": "hybrid", "top_k": 8} and toast["undo"]["method"] == "PATCH"
    assert (await ui.api.get(f"/v1/collections/{created['id']}")).json()["settings"]["retrieval"] == {
        "mode": "vector",
        "top_k": 5,
    }
    restored = await ui.http.patch(
        toast["undo"]["url"], headers={**ui.headers(), "X-Undo": "1"}, data=toast["undo"]["values"]
    )
    assert "undo" not in toast_of(restored)
    assert (await ui.api.get(f"/v1/collections/{created['id']}")).json()["settings"]["retrieval"] == {
        "mode": "hybrid",
        "top_k": 8,
    }
    invalid = await ui.patch(f"{base}/retrieve", data={"mode": "vector", "top_k": "99"})
    assert invalid.status_code == 422 and "top_k" in invalid.text
    not_number = await ui.patch(f"{base}/retrieve", data={"mode": "vector", "top_k": "x"})
    assert not_number.status_code == 422 and "whole number" in not_number.text
    answered = await ui.patch(
        f"{base}/answer", data={"model": "gpt-test", "instructions": "Answer in French."}
    )
    assert answered.status_code == 200
    assert (await ui.api.get(f"/v1/collections/{created['id']}")).json()["settings"]["answer"] == {
        "model": "gpt-test",
        "instructions": "Answer in French.",
    }
    read_only = await ui.patch(f"{base}/chunk", data={"mode": "vector"})
    assert read_only.status_code == 422


async def test_delete_a_pipeline_needs_its_name(ui: Ui) -> None:
    created = await make(ui)
    refused = await ui.delete(f"/ui/pipelines/{created['id']}", data={"confirm": "wrong"})
    assert refused.status_code == 422
    done = await ui.delete(f"/ui/pipelines/{created['id']}", data={"confirm": "docs"})
    assert done.status_code == 204 and json.loads(done.headers["hx-location"])["path"] == "/ui/pipelines"
    assert (await ui.api.get(f"/v1/collections/{created['id']}")).status_code == 404


# ------------------------------------------------------------------------------------------- documents


async def test_upload_list_filter_view_reindex_and_delete_documents(ui: Ui) -> None:
    created = await make(ui)
    base = f"/ui/pipelines/{created['id']}"
    sent = await ui.http.post(
        f"{base}/documents",
        headers={"X-CSRF-Token": ui.csrf},
        files={"file": ("w.md", b"# W\n\nwarranty text about claims")},
        data={"metadata": json.dumps({"team": ["a", "b"]})},
    )
    assert sent.status_code == 202 and sent.json()["ok"] is True and sent.json()["duplicate"] is False
    again = await ui.http.post(
        f"{base}/documents",
        headers={"X-CSRF-Token": ui.csrf},
        files={"file": ("w.md", b"# W\n\nwarranty text about claims")},
    )
    assert again.status_code == 200 and again.json()["duplicate"] is True
    bad = await ui.http.post(
        f"{base}/documents", headers={"X-CSRF-Token": ui.csrf}, files={"file": ("x.png", b"123")}
    )
    assert bad.status_code == 415 and bad.json()["ok"] is False and "Unsupported" in bad.json()["message"]
    nocsrf = await ui.http.post(f"{base}/documents", files={"file": ("y.md", b"# Y\n\ntext")})
    assert nocsrf.status_code == 403
    await ui.api.state.worker.drain()
    table = (await ui.hx_get(f"{base}/documents")).text
    assert (
        'id="doc-doc_' in table
        and "Ready" in table
        and "team: a, b" in table
        and 'id="document-table"' in table
    )
    assert (
        "No documents match" in (await ui.hx_get(f"{base}/documents", params={"q": "nothing-like-this"})).text
    )
    assert (
        "Failed" in (await ui.hx_get(f"{base}/documents", params={"status": "failed"})).text
    )  # the filter chip, with a count of 0
    doc_id = re.search(r'id="doc-(doc_[0-9A-Z]+)"', table).group(1)  # type: ignore[union-attr]
    drawer = await ui.hx_get(f"{base}/documents/{doc_id}")
    assert (
        drawer.status_code == 200 and "warranty text about claims" in drawer.text and "tokens" in drawer.text
    )
    row = await ui.post(f"{base}/documents/{doc_id}/reindex")
    assert row.status_code == 200 and f'id="doc-{doc_id}"' in row.text and "Processing" in row.text
    await ui.api.state.worker.drain()
    removed = await ui.delete(f"{base}/documents/{doc_id}")
    assert removed.status_code == 200 and removed.text == "" and "Deleted" in toast_of(removed)["message"]
    assert (await ui.api.get(f"/v1/collections/{created['id']}/documents")).json()["data"] == []


async def test_documents_paginate_with_load_more(ui: Ui) -> None:
    created = await make(ui)
    for n in range(27):
        await ui.api.upload("docs", f"d{n:02d}.md", content=f"# Doc {n}\n\ntext number {n}".encode())
    await ui.api.state.worker.drain()
    first = (await ui.hx_get(f"/ui/pipelines/{created['id']}/documents")).text
    assert first.count('id="doc-doc_') == 25 and "Load more" in first
    cursor = re.search(r"cursor=([A-Za-z0-9_-]+)&", first).group(1)  # type: ignore[union-attr]
    rest = (await ui.hx_get(f"/ui/pipelines/{created['id']}/documents", params={"cursor": cursor})).text
    assert rest.count('id="doc-doc_') == 2 and "Load more" not in rest


# ------------------------------------------------------------------------------------------- sources and jobs


async def test_sources_rules_test_sync_and_progress(ui: Ui) -> None:
    created = await make(ui)
    base = f"/ui/pipelines/{created['id']}"
    data_dir = ui.api.state.settings.data_dir
    import shutil
    from pathlib import Path

    (Path(data_dir) / "hr").mkdir()
    shutil.copy(CORPUS / "warranty.md", Path(data_dir) / "hr" / "warranty.md")
    tested = await ui.post(
        f"{base}/sources/test-rule",
        data={
            "sample": "hr/warranty.md",
            "rules": json.dumps([{"path_regex": "^/([^/]+)/", "set": {"department": "$1"}}]),
        },
    )
    assert "department = hr" in tested.text
    nothing = await ui.post(
        f"{base}/sources/test-rule",
        data={"sample": "x/y.md", "rules": json.dumps([{"path_regex": "^/zzz/", "set": {"a": "b"}}])},
    )
    assert "No rule matches" in nothing.text
    broken = await ui.post(
        f"{base}/sources/test-rule",
        data={"sample": "x", "rules": json.dumps([{"path_regex": "(", "set": {"a": "b"}}])},
    )
    assert "regular expression" in broken.text
    form = {
        "type": "folder",
        "name": "hr",
        "path": data_dir,
        "include": "*.md",
        "exclude": "",
        "delete_missing": "on",
        "rules": json.dumps([{"path_regex": "^/([^/]+)/", "set": {"department": "$1"}}]),
        "defaults": json.dumps({"allowed_roles": "staff, public"}),
    }
    invalid = await ui.post(f"{base}/sources", data={**form, "path": "/etc"})
    assert invalid.status_code == 422 and "must be under" in invalid.text and "data-reopen" in invalid.text
    created_source = await ui.post(f"{base}/sources", data=form)
    assert (
        created_source.status_code == 200
        and "Source hr created" in toast_of(created_source)["message"]
        and "hr" in created_source.text
    )
    source = (await ui.api.get(f"/v1/collections/{created['id']}/sources")).json()["data"][0]
    assert (
        source["metadata_defaults"] == {"allowed_roles": ["staff", "public"]}
        and source["delete_missing"] is True
    )
    duplicate = await ui.post(f"{base}/sources", data=form)
    assert duplicate.status_code == 422 and "already exists" in duplicate.text
    synced = await ui.post(f"{base}/sources/{source['id']}/sync")
    assert (
        synced.status_code == 200
        and "Sync queued" in toast_of(synced)["message"]
        and 'data-tab-active="jobs"' in synced.text
    )
    await ui.api.state.worker.drain()
    jobs = (await ui.hx_get(f"{base}/jobs")).text
    assert "Source sync" in jobs and "Succeeded" in jobs and "au-progress" in jobs
    docs = (await ui.api.get(f"/v1/collections/{created['id']}/documents")).json()["data"]
    assert docs[0]["metadata"]["department"] == "hr"
    ingestion = await ui.post(f"{base}/ingest")
    assert ingestion.status_code == 200 and "Queued 1 sync job" in toast_of(ingestion)["message"]
    await ui.api.state.worker.drain()
    removed = await ui.delete(f"{base}/sources/{source['id']}")
    assert removed.status_code == 200 and "No sources yet" in removed.text


async def test_run_ingestion_without_sources_says_so(ui: Ui) -> None:
    created = await make(ui)
    response = await ui.post(f"/ui/pipelines/{created['id']}/ingest")
    assert response.status_code == 200 and "no sources" in toast_of(response)["message"]


async def test_a_running_job_polls_every_two_seconds(ui: Ui) -> None:
    from sqlalchemy import text

    created = await make(ui)
    await ui.api.upload("docs", "w.md", content=b"# W\n\ntext for the polling test")
    await ui.api.state.worker.drain()
    async with ui.api.state.db.session() as session:
        await session.execute(text("UPDATE ingest_jobs SET status = 'running', finished_at = NULL"))
    html = (await ui.hx_get(f"/ui/pipelines/{created['id']}/jobs")).text
    assert 'hx-trigger="every 2s"' in html and "Live" in html and "au-progress--active" in html
    async with ui.api.state.db.session() as session:
        await session.execute(text("UPDATE ingest_jobs SET status = 'succeeded', finished_at = now()"))
    assert "every 2s" not in (await ui.hx_get(f"/ui/pipelines/{created['id']}/jobs")).text


# ------------------------------------------------------------------------------------------- export


async def test_export_dialog_lists_files_and_downloads(ui: Ui) -> None:
    created = await make(ui)
    await ui.api.ingest("docs", "warranty.md")
    base = f"/ui/pipelines/{created['id']}"
    dialog = (await ui.hx_get(f"{base}/export")).text
    assert (
        "spec/pipeline.yaml" in dialog
        and "data/README.md" in dialog
        and "include_documents" in dialog
        and "Download the project" in dialog
    )
    with_docs = (
        await ui.hx_get(f"{base}/export/files", params={"include_documents": "on", "include_queries": "on"})
    ).text
    assert "data/uploads/" in with_docs and "data/README.md" not in with_docs and "647 B" in with_docs
    zipped = await ui.get(f"{base}/export.zip", params={"include_documents": "1"})
    assert (
        zipped.status_code == 200
        and zipped.headers["content-type"] == "application/zip"
        and zipped.content[:2] == b"PK"
    )
    object.__setattr__(ui.api.state.settings, "export_max_document_mb", 0)
    too_large = (await ui.hx_get(f"{base}/export/files", params={"include_documents": "on"})).text
    assert "data-export-error" in too_large and "too large" in too_large


# ------------------------------------------------------------------------------------------- labs


async def seed_labs(ui: Ui) -> None:
    await make(ui, "docs")
    await ui.api.ingest(
        "docs",
        "traveller.md",
        content=b"# Trips\n\nTravellers may cancel a trip within 14 days for a full refund.",
        metadata={"allowed_roles": ["traveller"]},
    )
    await ui.api.ingest(
        "docs",
        "agents.md",
        content=b"# Agents\n\nSupport agents may cancel any trip and waive fees.",
        metadata={"allowed_roles": ["support_agent"]},
    )


async def test_search_lab_page_and_results(ui: Ui) -> None:
    empty = (await ui.get("/ui/search")).text
    assert "Nothing to search yet" in empty
    await seed_labs(ui)
    page = (await ui.get("/ui/search?pipeline=docs&q=cancel&mode=vector&top_k=3")).text
    assert (
        'data-lab="search"' in page
        and 'value="3"' in page
        and "cancel</textarea>" in page
        and 'value="vector" checked' in page
    )
    assert "Copy as curl" in page and "data-filter-add" in page and "data-recall" in page
    run = await ui.post(
        "/ui/search/run",
        data={
            "collection": "docs",
            "query": "cancel a trip",
            "mode": "hybrid",
            "top_k": "5",
            "filters": "[]",
        },
    )
    assert run.status_code == 200
    assert run.text.count('class="rag-excerpt"') == 2 and '<mark class="au-hit">cancel</mark>' in run.text
    assert (
        re.search(r"V\d", run.text)
        and re.search(r"K\d", run.text)
        and "hybrid ·" in run.text
        and "doc_" in run.text
    )
    filtered = await ui.post(
        "/ui/search/run",
        data={
            "collection": "docs",
            "query": "cancel a trip",
            "mode": "hybrid",
            "top_k": "5",
            "filters": json.dumps(
                [{"key": "allowed_roles", "op": "any_of", "values": ["traveller", "public"]}]
            ),
        },
    )
    assert filtered.text.count('class="rag-excerpt"') == 1 and "waive fees" not in filtered.text
    exact = await ui.post(
        "/ui/search/run",
        data={
            "collection": "docs",
            "query": "cancel a trip",
            "mode": "hybrid",
            "top_k": "5",
            "filters": json.dumps([{"key": "allowed_roles", "op": "is", "values": ["support_agent"]}]),
        },
    )
    assert exact.text.count('class="rag-excerpt"') == 1 and "waive fees" in exact.text
    none = await ui.post(
        "/ui/search/run",
        data={
            "collection": "docs",
            "query": "cancel",
            "mode": "keyword",
            "top_k": "5",
            "filters": json.dumps([{"key": "allowed_roles", "op": "is", "values": ["nobody"]}]),
        },
    )
    assert "Nothing matched" in none.text


async def test_search_lab_validation_is_shown_in_place(ui: Ui) -> None:
    await seed_labs(ui)
    cases = [
        {"query": "", "top_k": "5", "filters": "[]"},
        {"query": "x", "top_k": "500", "filters": "[]"},
        {"query": "x", "top_k": "five", "filters": "[]"},
        {"query": "x", "top_k": "5", "filters": "not json"},
        {"query": "x", "top_k": "5", "filters": json.dumps([{"key": "", "op": "is", "values": []}])},
        {
            "query": "x",
            "top_k": "5",
            "filters": json.dumps(
                [{"key": "a", "op": "is", "values": ["1"]}, {"key": "a", "op": "is", "values": ["2"]}]
            ),
        },
    ]
    for case in cases:
        response = await ui.post("/ui/search/run", data={"collection": "docs", "mode": "hybrid", **case})
        assert response.status_code == 422 and "This request cannot run" in response.text, case
    missing = await ui.post(
        "/ui/search/run",
        data={"collection": "nowhere", "query": "x", "mode": "hybrid", "top_k": "5", "filters": "[]"},
    )
    assert missing.status_code == 404 and "No collection" in missing.text


async def test_answer_lab_shows_citation_chips_and_the_calm_state(ui: Ui) -> None:
    await seed_labs(ui)
    page = (await ui.get("/ui/answer?pipeline=docs")).text
    assert 'data-lab="answer"' in page and "Instructions" in page
    ran = await ui.post(
        "/ui/answer/run",
        data={
            "collection": "docs",
            "query": "Can a traveller cancel a trip?",
            "mode": "hybrid",
            "top_k": "4",
            "filters": "[]",
            "instructions": "",
        },
    )
    assert ran.status_code == 200
    assert 'class="au-cite" data-cite="1"' in ran.text and "According to the first excerpt" in ran.text
    assert 'id="excerpt-1"' in ran.text and "model stub" in ran.text and "citation" in ran.text
    calm = await ui.post(
        "/ui/answer/run",
        data={
            "collection": "docs",
            "query": "anything",
            "mode": "hybrid",
            "top_k": "4",
            "instructions": "",
            "filters": json.dumps([{"key": "allowed_roles", "op": "is", "values": ["nobody"]}]),
        },
    )
    assert (
        "I cannot find this in the indexed documents." in calm.text
        and "no model call" in calm.text
        and "au-cite" not in calm.text
    )


async def test_answer_lab_reports_a_failing_model(ui: Ui) -> None:
    from atliq.errors import ModelError

    from tests.api.test_query_answer import ScriptedModel, use_model

    await seed_labs(ui)
    use_model(ui.api, ScriptedModel(error=ModelError("down", status=500)))
    failed = await ui.post(
        "/ui/answer/run",
        data={
            "collection": "docs",
            "query": "cancel trip",
            "mode": "hybrid",
            "top_k": "4",
            "filters": "[]",
            "instructions": "",
        },
    )
    assert failed.status_code == 502 and "did not answer" in failed.text


def test_markers_that_name_no_excerpt_are_not_chips() -> None:
    from atliq_rag.ui.labs import cite_markers

    html = str(cite_markers("Yes [1], also [2, 3] and [9] <b>", 3))
    assert (
        html.count("au-cite") == 3 and "[9]" in html and "&lt;b&gt;" in html and 'data-cite="9"' not in html
    )


def test_highlighting_escapes_and_skips_stop_words() -> None:
    from atliq_rag.ui.render import highlight

    out = str(highlight("What is <b>HB-4.2</b>? Annual leave is 24 days.", ["what", "is", "HB-4.2", "leave"]))
    assert (
        "&lt;b&gt;" in out
        and '<mark class="au-hit">HB-4.2</mark>' in out
        and '<mark class="au-hit">leave</mark>' in out
    )
    assert ">What<" not in out and ">is<" not in out  # stop words are not emphasised


# ------------------------------------------------------------------------------------------- keys, queries, about


async def test_keys_page_never_shows_secrets_and_reloads(ui: Ui) -> None:
    page = (await ui.get("/ui/keys")).text
    for name in ("root", "editor-docs", "viewer-all", "admin-docs", "viewer-docs"):
        assert name in page
    for secret in ("test-admin-key", "test-editor-key", "test-viewer-key", "test-scoped-admin-key"):
        assert secret not in page
    assert "all pipelines" in page and "Reload keys" in page
    reloaded = await ui.post("/ui/keys/reload")
    assert reloaded.status_code == 200 and "Reloaded 5 keys" in toast_of(reloaded)["message"]
    path = ui.api.state.settings.api_keys_file
    original = open(path, encoding="utf-8").read()
    try:
        with open(path, "w", encoding="utf-8") as handle:
            handle.write("keys: [{name: x, role: nope, pipelines: []}]")
        broken = await ui.post("/ui/keys/reload")
        assert (
            toast_of(broken)["kind"] == "error" and "stay in place" in broken.text and "root" in broken.text
        )
    finally:
        with open(path, "w", encoding="utf-8") as handle:
            handle.write(original)


async def test_queries_page_filters_and_pages(ui: Ui) -> None:
    created = await make(ui)
    await ui.api.ingest("docs", "warranty.md")
    for n in range(3):
        await ui.api.query("docs", f"warranty claim {n}")
    await ui.api.post("/v1/collections/docs/answer", json={"question": "what is the warranty period"})
    page = (await ui.get("/ui/queries")).text
    assert "warranty claim 2" in page and "docs" in page and "root" in page
    only = (await ui.hx_get("/ui/queries", params={"kind": "answer", "collection": created["id"]})).text
    assert (
        "what is the warranty period" in only
        and "warranty claim 1" not in only
        and 'id="query-table"' in only
    )
    assert (
        "No queries logged for these filters" in (await ui.hx_get("/ui/queries", params={"kind": "mcp"})).text
    )


async def test_about_renders_the_documentation_with_a_table_of_contents(ui: Ui) -> None:
    page = (await ui.get("/ui/about")).text
    assert "1.0.0" in page and "hash" in page and "light" in page and "stub" in page
    for title in (
        "Overview",
        "Concepts",
        "REST API",
        "MCP server",
        "Access control",
        "Operations",
        "Known limitations",
    ):
        assert title in page
    limits = await ui.get("/ui/about/known-limitations")
    assert (
        limits.status_code == 200
        and "No structured or graph retrieval" in limits.text
        and 'aria-current="page"' in limits.text
    )
    assert (
        limits.text.count("<li>") >= 9
        and "single node" in limits.text.lower()
        or "Single node" in limits.text
    )
    concepts = (await ui.get("/ui/about/concepts")).text
    assert "<table>" in concepts and 'id="filters"' in concepts and 'href="#filters"' in concepts
    overview = (await ui.get("/ui/about/overview")).text
    assert 'href="/ui/about/concepts"' in overview and ".md" not in re.sub(
        r"known-limitations\.md", "", re.findall(r'href="/ui/about/[^"]*"', overview)[0]
    )
    assert (await ui.get("/ui/about/nothing")).status_code == 404


async def test_palette_data_lists_pages_pipelines_and_docs(ui: Ui) -> None:
    await make(ui, "handbook")
    data = (await ui.get("/ui/palette.json")).json()
    assert [p["title"] for p in data["pages"]][:3] == ["Pipelines", "Search lab", "Answer lab"]
    assert data["pipelines"][0]["title"] == "handbook" and data["pipelines"][0]["url"].startswith(
        "/ui/pipelines/col_"
    )
    assert any(d["title"] == "Known limitations" for d in data["docs"])
    assert (await ui.http.get("/ui/palette.json", headers={})).status_code == 200


# ------------------------------------------------------------------------------------------- regressions


async def test_the_source_form_has_one_field_called_path_and_a_separate_sample(ui: Ui) -> None:
    created = await make(ui)
    page = (await ui.get(f"/ui/pipelines/{created['id']}?tab=sources")).text
    assert len(re.findall(r'name="path"', page)) == 1 and 'name="sample"' in page
    base = f"/ui/pipelines/{created['id']}"
    data_dir = ui.api.state.settings.data_dir
    # the folder is read from the Folder field when the sample path is empty (the browser sends only `path`)
    made = await ui.post(f"{base}/sources", data={"type": "folder", "name": "docs", "path": data_dir})
    assert made.status_code == 200 and "Source docs created" in toast_of(made)["message"]


async def test_documentation_links_point_at_pages(ui: Ui) -> None:
    for page in ("overview", "api", "mcp", "known-limitations", "concepts"):
        html = (await ui.get(f"/ui/about/{page}")).text
        assert '.md"' not in html and '.md"' not in html, page
    overview = (await ui.get("/ui/about/overview")).text
    for target in ("concepts", "api", "mcp", "access-control", "operations", "known-limitations"):
        assert f'href="/ui/about/{target}"' in overview
        assert (await ui.get(f"/ui/about/{target}")).status_code == 200


async def test_sync_and_ingest_move_the_address_to_the_jobs_tab(ui: Ui) -> None:
    created = await make(ui)
    base = f"/ui/pipelines/{created['id']}"
    data_dir = ui.api.state.settings.data_dir
    await ui.post(f"{base}/sources", data={"type": "folder", "name": "docs", "path": data_dir})
    source = (await ui.api.get(f"/v1/collections/{created['id']}/sources")).json()["data"][0]
    synced = await ui.post(f"{base}/sources/{source['id']}/sync")
    assert synced.headers["hx-push-url"] == f"{base}?tab=jobs"
    ingested = await ui.post(f"{base}/ingest")
    assert ingested.headers["hx-push-url"] == f"{base}?tab=jobs"


async def test_the_summary_follows_uploads_and_their_documents(ui: Ui) -> None:
    created = await make(ui)
    base = f"/ui/pipelines/{created['id']}"
    empty = (await ui.get(f"{base}/summary")).json()
    assert empty["documents"] == 0 and empty["chunks"] == 0 and empty["document_status"] == {}
    upload = await ui.post(
        f"{base}/documents", files={"file": ("w.md", b"# W\n\nwarranty text about claims")}
    )
    document_id = upload.json()["document_id"]
    await ui.api.state.worker.drain()
    done = (await ui.get(f"{base}/summary", params={"docs": document_id})).json()
    assert done["documents"] == 1 and done["chunks"] >= 1 and done["processing"] == 0
    assert done["document_status"][document_id]["status"] == "ready" and done["jobs_total"] == 1
    page = (await ui.get(base)).text
    assert 'data-live-url="' + base + '/summary"' in page and 'data-live="documents"' in page


async def test_the_retrieve_help_describes_the_saved_mode(ui: Ui) -> None:
    created = await make(ui)
    await ui.api.patch(
        f"/v1/collections/{created['id']}", json={"settings": {"retrieval": {"mode": "vector"}}}
    )
    html = (await ui.hx_get(f"/ui/pipelines/{created['id']}/stage/retrieve")).text
    shown = re.findall(r'data-mode-help="(\w+)"( hidden)?', html)
    assert [(mode, hidden == "") for mode, hidden in shown] == [
        ("hybrid", False),
        ("vector", True),
        ("keyword", False),
    ]


async def test_a_server_error_on_a_page_is_the_branded_error_page(
    ui: Ui, monkeypatch: pytest.MonkeyPatch
) -> None:
    created = await make(ui)
    from atliq_rag.ui import routes

    async def broken(*args: Any, **kwargs: Any) -> Any:
        raise RuntimeError("the database is gone")

    monkeypatch.setattr(routes, "detail_context", broken)
    transport = httpx.ASGITransport(app=ui.api.app, raise_app_exceptions=False)
    async with httpx.AsyncClient(
        transport=transport, base_url="http://test", cookies=ui.http.cookies
    ) as browser:
        response = await browser.get(f"/ui/pipelines/{created['id']}")
    assert response.status_code == 500 and response.headers["content-type"].startswith("text/html")
    assert "unexpected error" in response.text.lower() and "req_" in response.headers["x-request-id"]
    assert not response.text.lstrip().startswith("{")


async def test_queries_are_labelled_utc(ui: Ui) -> None:
    created = await make(ui)
    await ui.api.ingest(created["id"], "warranty.md")
    await ui.api.query(created["id"], "warranty")
    html = (await ui.get("/ui/queries")).text
    assert "Time (UTC)" in html and " UTC<br>" in html


async def test_operator_detail_stays_out_of_the_login_and_keys_pages(api: Api, ui: Ui) -> None:
    anonymous = Ui(api)
    try:
        login = (await anonymous.get("/ui/login")).text
    finally:
        await anonymous.http.aclose()
    assert "UI_USER" not in login and "UI_PASSWORD" not in login
    keys = (await ui.get("/ui/keys")).text
    assert api.state.settings.api_keys_file not in keys and "keys.yaml" not in keys
