"""Folder and crawl sources, metadata rules, sync behaviour and jobs."""

from __future__ import annotations

import functools
import http.server
import shutil
import threading
from collections.abc import Iterator
from pathlib import Path
from typing import Any

import pytest

from tests.conftest import CORPUS, EDITOR_KEY, VIEWER_KEY, Api

pytestmark = pytest.mark.integration


def data_dir(api: Api) -> Path:
    return Path(api.state.settings.data_dir)


async def make_source(api: Api, collection: str, **body: Any) -> dict[str, Any]:
    response = await api.post(f"/v1/collections/{collection}/sources", json=body)
    assert response.status_code == 201, response.text
    return dict(response.json())


async def sync(api: Api, collection: str, source_id: str, key: str = "") -> dict[str, Any]:
    response = await api.post(
        f"/v1/collections/{collection}/sources/{source_id}/sync", **({"key": key} if key else {})
    )
    assert response.status_code == 202, response.text
    await api.state.worker.drain()
    return dict((await api.get(f"/v1/jobs/{response.json()['id']}")).json())


def policies(api: Api) -> Path:
    root = data_dir(api) / "policies"
    (root / "hr").mkdir(parents=True)
    (root / "it").mkdir()
    shutil.copy(CORPUS / "warranty.md", root / "hr" / "warranty.md")
    shutil.copy(CORPUS / "remote-work.md", root / "hr" / "remote-work.md")
    shutil.copy(CORPUS / "it-security.html", root / "it" / "it-security.html")
    (root / "it" / "notes.json").write_text('{"ignored": true}', encoding="utf-8")
    return root


async def test_folder_source_applies_defaults_and_rules(api: Api) -> None:
    await api.create_collection("docs")
    root = policies(api)
    source = await make_source(
        api,
        "docs",
        type="folder",
        name="policies",
        config={"path": str(root)},
        metadata_defaults={"allowed_roles": ["staff"], "owner": "ops"},
        metadata_rules=[
            {"path_regex": r"^/([^/]+)/", "set": {"department": "$1"}},
            {"path_regex": r"\.(md|html)$", "set": {"format": "$1"}},
        ],
    )
    assert source["config"]["include"] == ["*"] and source["last_sync_at"] is None
    job = await sync(api, "docs", source["id"])
    assert job["kind"] == "source_sync" and job["status"] == "succeeded"
    assert (
        job["total"] == 4 and job["processed"] == 4 and job["failed"] == 0
    )  # the .json file is seen and skipped
    documents = {
        d["external_id"]: d for d in (await api.get("/v1/collections/docs/documents")).json()["data"]
    }
    assert sorted(documents) == ["hr/remote-work.md", "hr/warranty.md", "it/it-security.html"]
    warranty = documents["hr/warranty.md"]
    assert warranty["source_id"] == source["id"] and warranty["status"] == "ready"
    assert warranty["metadata"] == {
        "allowed_roles": ["staff"],
        "owner": "ops",
        "department": "hr",
        "format": "md",
    }
    assert documents["it/it-security.html"]["metadata"]["department"] == "it"
    hit = (await api.query("docs", "full-disk encryption laptop", filters={"department": "it"})).json()[
        "results"
    ][0]
    assert hit["metadata"]["source"] == "it/it-security.html" and hit["metadata"]["owner"] == "ops"
    listed = (await api.get("/v1/collections/docs/sources")).json()["data"]
    assert listed[0]["last_sync_at"].endswith("Z")


async def test_sync_skips_unchanged_files_and_replaces_changed_ones(api: Api) -> None:
    await api.create_collection("docs")
    root = policies(api)
    source = await make_source(api, "docs", type="folder", name="policies", config={"path": str(root)})
    await sync(api, "docs", source["id"])
    ids = {
        d["external_id"]: d["id"] for d in (await api.get("/v1/collections/docs/documents")).json()["data"]
    }
    first = (await api.get(f"/v1/collections/docs/documents/{ids['hr/warranty.md']}")).json()
    (root / "hr" / "warranty.md").write_text(
        "# Warranty\n\nWAR-1.2 The warranty period is 36 months.\n", encoding="utf-8"
    )
    job = await sync(api, "docs", source["id"])
    assert job["status"] == "succeeded" and job["failed"] == 0
    after = {d["external_id"]: d for d in (await api.get("/v1/collections/docs/documents")).json()["data"]}
    assert {
        k: v["id"] for k, v in after.items()
    } == ids  # same document ids: replaced in place, nothing duplicated
    assert after["hr/warranty.md"]["content_hash"] != first["content_hash"]
    assert (
        after["hr/remote-work.md"]["updated_at"]
        == (await api.get(f"/v1/collections/docs/documents/{ids['hr/remote-work.md']}")).json()["updated_at"]
    )
    hit = (await api.query("docs", "warranty period months")).json()["results"][0]
    assert "36 months" in hit["text"]


async def test_delete_missing_removes_documents_that_a_sync_did_not_see(api: Api) -> None:
    await api.create_collection("docs")
    root = policies(api)
    keep = await make_source(
        api, "docs", type="folder", name="keep", config={"path": str(root)}, delete_missing=False
    )
    await sync(api, "docs", keep["id"])
    (root / "hr" / "remote-work.md").unlink()
    await sync(api, "docs", keep["id"])
    assert (
        len((await api.get("/v1/collections/docs/documents")).json()["data"]) == 3
    )  # kept: delete_missing is false

    other = await api.create_collection("tidy")
    source = await make_source(
        api, "tidy", type="folder", name="policies", config={"path": str(root)}, delete_missing=True
    )
    await sync(api, "tidy", source["id"])
    assert len((await api.get(f"/v1/collections/{other['id']}/documents")).json()["data"]) == 2
    (root / "it" / "it-security.html").unlink()
    await sync(api, "tidy", source["id"])
    left = (await api.get(f"/v1/collections/{other['id']}/documents")).json()["data"]
    assert [d["external_id"] for d in left] == ["hr/warranty.md"]
    assert (await api.state.blobs.read(left[0]["id"])) is not None


async def test_include_and_exclude_globs(api: Api) -> None:
    await api.create_collection("docs")
    root = policies(api)
    source = await make_source(
        api,
        "docs",
        type="folder",
        name="only-md",
        config={"path": str(root), "include": ["*.md"], "exclude": ["*remote*"]},
    )
    await sync(api, "docs", source["id"])
    assert [d["external_id"] for d in (await api.get("/v1/collections/docs/documents")).json()["data"]] == [
        "hr/warranty.md"
    ]


async def test_a_missing_folder_fails_the_job_with_a_reason(api: Api) -> None:
    await api.create_collection("docs")
    source = await make_source(
        api, "docs", type="folder", name="gone", config={"path": str(data_dir(api) / "nowhere")}
    )
    job = await sync(api, "docs", source["id"])
    assert job["status"] == "failed" and "not a directory" in job["error"]


async def test_source_validation(api: Api) -> None:
    await api.create_collection("docs")
    base = {"type": "folder", "name": "s", "config": {"path": str(data_dir(api))}}
    outside = await api.post(
        "/v1/collections/docs/sources", json={**base, "config": {"path": str(data_dir(api).parent)}}
    )
    assert outside.status_code == 422 and outside.json()["error"]["details"][0]["field"] == "config.path"
    traversal = await api.post(
        "/v1/collections/docs/sources", json={**base, "config": {"path": str(data_dir(api) / ".." / "etc")}}
    )
    assert traversal.status_code == 422
    bad_regex = await api.post(
        "/v1/collections/docs/sources",
        json={**base, "metadata_rules": [{"path_regex": "(", "set": {"a": "b"}}]},
    )
    assert bad_regex.status_code == 422 and "metadata_rules[0].path_regex" in bad_regex.text
    bad_defaults = await api.post(
        "/v1/collections/docs/sources", json={**base, "metadata_defaults": {"a": {"b": 1}}}
    )
    assert bad_defaults.status_code == 422
    bad_type = await api.post("/v1/collections/docs/sources", json={**base, "type": "ftp"})
    assert bad_type.status_code == 422
    bad_crawl = await api.post(
        "/v1/collections/docs/sources", json={"type": "crawl", "name": "c", "config": {"base_url": "ftp://x"}}
    )
    assert bad_crawl.status_code == 422
    unknown = await api.post(
        "/v1/collections/docs/sources", json={**base, "config": {"path": str(data_dir(api)), "depth": 3}}
    )
    assert unknown.status_code == 422
    ok = await api.post("/v1/collections/docs/sources", json=base)
    assert ok.status_code == 201
    duplicate = await api.post("/v1/collections/docs/sources", json=base)
    assert duplicate.status_code == 409 and duplicate.json()["error"]["code"] == "SOURCE_EXISTS"


async def test_roles_and_deleting_a_source(api: Api) -> None:
    await api.create_collection("docs")
    root = policies(api)
    forbidden = await api.post(
        "/v1/collections/docs/sources",
        key=VIEWER_KEY,
        json={"type": "folder", "name": "s", "config": {"path": str(root)}},
    )
    assert forbidden.status_code == 403
    assert (await api.get("/v1/collections/docs/sources", key=VIEWER_KEY)).status_code == 403
    source = (
        await api.post(
            "/v1/collections/docs/sources",
            key=EDITOR_KEY,
            json={"type": "folder", "name": "s", "config": {"path": str(root)}},
        )
    ).json()
    await sync(api, "docs", source["id"], key=EDITOR_KEY)
    assert (
        await api.delete(f"/v1/collections/docs/sources/{source['id']}", key=EDITOR_KEY)
    ).status_code == 204
    documents = (await api.get("/v1/collections/docs/documents")).json()["data"]
    assert len(documents) == 3 and all(d["source_id"] is None for d in documents)  # documents stay
    gone = await api.post(f"/v1/collections/docs/sources/{source['id']}/sync")
    assert gone.status_code == 404 and gone.json()["error"]["code"] == "SOURCE_NOT_FOUND"


# ------------------------------------------------------------------------------------------- crawl


class _Quiet(http.server.SimpleHTTPRequestHandler):
    def log_message(self, *args: Any) -> None:
        return None


@pytest.fixture
def site(tmp_path: Path) -> Iterator[str]:
    """The example corpus served over HTTP, with a robots.txt that keeps crawlers out of /private/."""
    root = tmp_path / "site"
    shutil.copytree(CORPUS, root)
    (root / "private").mkdir()
    (root / "private" / "secret.md").write_text(
        "# Secret\n\nThe vault code is hidden here.\n", encoding="utf-8"
    )
    (root / "robots.txt").write_text("User-agent: *\nDisallow: /private/\n", encoding="utf-8")
    index = (
        (root / "index.html")
        .read_text(encoding="utf-8")
        .replace("</ul>", '<li><a href="private/secret.md">Secret</a></li></ul>')
    )
    (root / "index.html").write_text(index, encoding="utf-8")
    handler = functools.partial(_Quiet, directory=str(root))
    server = http.server.ThreadingHTTPServer(("127.0.0.1", 0), handler)
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    try:
        yield f"http://127.0.0.1:{server.server_address[1]}"
    finally:
        server.shutdown()
        server.server_close()


async def test_crawl_source_ingests_every_linked_document_and_honours_robots(api: Api, site: str) -> None:
    await api.create_collection("docs")
    source = await make_source(
        api,
        "docs",
        type="crawl",
        name="site",
        config={"base_url": site + "/", "max_pages": 50, "max_depth": 2},
        metadata_rules=[
            {"path_regex": r"\.(pdf|docx|xlsx|md|html|txt)$", "set": {"format": "$1"}},
            {"path_regex": r"^/(handbook|warranty)\b", "set": {"team": "$1"}},
        ],
        metadata_defaults={"origin": "site"},
    )
    assert source["config"] == {
        "base_url": site + "/",
        "max_pages": 50,
        "max_depth": 2,
        "same_origin": True,
        "include": [],
    }
    job = await sync(api, "docs", source["id"])
    assert job["status"] == "succeeded" and job["failed"] == 0, job
    documents = (await api.get("/v1/collections/docs/documents", params={"limit": 50})).json()["data"]
    paths = sorted(d["external_id"] for d in documents)
    assert len(documents) == 12 and {d["status"] for d in documents} == {"ready"}
    assert (
        "/handbook.pdf" in paths and "/parts-catalog.xlsx" in paths and "/" in paths
    )  # the index page itself, too
    assert not any("private" in p for p in paths)  # robots.txt
    by_path = {d["external_id"]: d for d in documents}
    assert by_path["/handbook.pdf"]["metadata"] == {"origin": "site", "format": "pdf", "team": "handbook"}
    assert by_path["/warranty.md"]["metadata"]["team"] == "warranty"
    assert "team" not in by_path["/remote-work.md"]["metadata"]
    # a second sync changes nothing
    again = await sync(api, "docs", source["id"])
    assert again["status"] == "succeeded"
    assert len((await api.get("/v1/collections/docs/documents", params={"limit": 50})).json()["data"]) == 12
    hit = (await api.query("docs", "WAR-3.4 claim requirements")).json()["results"][0]
    assert hit["metadata"]["source"] == "/warranty.md"
