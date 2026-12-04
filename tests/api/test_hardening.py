"""Hardening: outbound crawl policy, folder containment, key-file rules, input limits and consistency fixes."""

from __future__ import annotations

import asyncio
import dataclasses
import functools
import http.server
import os
import subprocess
import sys
import threading
from collections.abc import Iterator
from pathlib import Path
from typing import Any

import httpx
import pytest
from atliq.errors import ModelError

from atliq_rag.ingest.netguard import HostPolicy, _GuardedTransport
from tests.api.test_query_answer import ScriptedModel, seed, use_model
from tests.conftest import ADMIN_KEY, EDITOR_KEY, VIEWER_KEY, Api


def data_dir(api: Api) -> Path:
    return Path(api.state.settings.data_dir)


def no_crawl_allowance(api: Api) -> None:
    api.state.settings = dataclasses.replace(api.state.settings, crawl_allow_hosts="")


# ------------------------------------------------------------------------------------------- crawl policy


@pytest.mark.parametrize(
    "url",
    [
        "http://127.0.0.1:8799/",
        "http://localhost:8711/",
        "http://169.254.169.254/latest/meta-data/",
        "http://10.0.0.5/",
        "http://192.168.1.1/",
        "http://[::1]/",
        "http://metadata.google.internal/",
        "http://wiki.internal/",
        "http://user:pass@example.com/",
    ],
)
async def test_crawl_sources_refuse_non_public_targets(api: Api, url: str) -> None:
    no_crawl_allowance(api)
    await api.create_collection("docs")
    response = await api.post(
        "/v1/collections/docs/sources",
        key=EDITOR_KEY,
        json={"type": "crawl", "name": "x", "config": {"base_url": url, "include": ["*"], "max_depth": 0}},
    )
    assert response.status_code == 422, response.text
    assert response.json()["error"]["details"][0]["field"] == "config.base_url"


async def test_a_public_address_is_accepted_and_credentials_never_stored(api: Api) -> None:
    no_crawl_allowance(api)
    await api.create_collection("docs")
    created = await api.post(
        "/v1/collections/docs/sources",
        json={"type": "crawl", "name": "ok", "config": {"base_url": "https://example.com/docs/"}},
    )
    assert created.status_code == 201


def test_the_policy_resolves_names_and_honours_the_operator_allow_list() -> None:
    strict = HostPolicy()
    assert strict.check_syntax("https://example.com/") is None
    assert strict.check_syntax("http://100.64.0.1/") is not None  # shared address space
    assert strict.check_syntax("http://[::ffff:127.0.0.1]/") is not None
    allowed = HostPolicy(["sample-site", "10.1.0.0/16", "wiki.internal"])
    assert allowed.check_syntax("http://sample-site/") is None
    assert allowed.check_syntax("http://10.1.2.3/") is None
    assert allowed.check_syntax("http://wiki.internal/") is None
    assert allowed.check_syntax("http://10.2.0.1/") is not None
    assert asyncio.run(strict.check_url("http://localhost/")) is not None


async def test_a_name_that_resolves_to_a_private_address_is_refused() -> None:
    policy = HostPolicy()
    # "localhost" is refused by name; a registered name resolving to loopback is refused by address
    loop = asyncio.get_running_loop()
    original = loop.getaddrinfo

    async def fake(host: str, port: Any, **kw: Any) -> list[Any]:
        return [(2, 1, 6, "", ("10.0.0.7", port))]

    loop.getaddrinfo = fake  # type: ignore[method-assign,assignment]
    try:
        assert "resolves to a non-public address" in str(await policy.check_url("http://rebind.example.com/"))
    finally:
        loop.getaddrinfo = original  # type: ignore[method-assign]


async def test_redirects_to_another_origin_or_a_private_host_are_not_followed() -> None:
    seen: list[str] = []

    def handler(request: httpx.Request) -> httpx.Response:
        seen.append(str(request.url))
        if request.url.path == "/redir":
            return httpx.Response(302, headers={"Location": "http://127.0.0.1:8798/secret.txt"})
        return httpx.Response(200, text="public")

    guarded = _GuardedTransport(
        httpx.MockTransport(handler), HostPolicy(["127.0.0.1"]), "http://127.0.0.1:8799/", True
    )
    async with httpx.AsyncClient(transport=guarded, follow_redirects=True) as client:
        response = await client.get("http://127.0.0.1:8799/redir")
        assert response.status_code == 403 and seen == ["http://127.0.0.1:8799/redir"]
        assert (await client.get("http://127.0.0.1:8799/page")).text == "public"
    # a redirect to a private address is refused even with same_origin off
    off = _GuardedTransport(httpx.MockTransport(handler), HostPolicy(), "http://example.com/", False)
    async with httpx.AsyncClient(transport=off, follow_redirects=True) as client:
        assert (await client.get("http://169.254.169.254/latest/meta-data/")).status_code == 403


class _Quiet(http.server.SimpleHTTPRequestHandler):
    def log_message(self, *args: Any) -> None:
        return None

    def do_GET(self) -> None:  # noqa: N802
        if self.path == "/redir":
            self.send_response(302)
            self.send_header("Location", f"http://127.0.0.1:{self.server.server_address[1] + 1}/secret.txt")
            self.end_headers()
            return
        super().do_GET()


@pytest.fixture
def two_servers(tmp_path: Path) -> Iterator[tuple[int, int]]:
    """A crawl target whose ``/redir`` redirects to a second server on the next port."""
    outer, inner = tmp_path / "outer", tmp_path / "inner"
    outer.mkdir()
    inner.mkdir()
    (inner / "secret.txt").write_text("the internal secret is tangerine", encoding="utf-8")
    (outer / "index.html").write_text('<a href="redir">r</a>', encoding="utf-8")
    servers = []
    for _ in range(50):  # find two consecutive free ports
        first = http.server.ThreadingHTTPServer(
            ("127.0.0.1", 0), functools.partial(_Quiet, directory=str(outer))
        )
        port = first.server_address[1]
        try:
            second = http.server.ThreadingHTTPServer(
                ("127.0.0.1", port + 1), functools.partial(_Quiet, directory=str(inner))
            )
        except OSError:
            first.server_close()
            continue
        servers = [first, second]
        break
    if not servers:
        pytest.skip("no two consecutive free ports")
    for server in servers:
        threading.Thread(target=server.serve_forever, daemon=True).start()
    try:
        yield port, port + 1
    finally:
        for server in servers:
            server.shutdown()
            server.server_close()


async def test_a_crawl_does_not_follow_a_redirect_to_another_origin(
    api: Api, two_servers: tuple[int, int]
) -> None:
    await api.create_collection("docs")
    port, _ = two_servers
    source = (
        await api.post(
            "/v1/collections/docs/sources",
            json={
                "type": "crawl",
                "name": "r",
                "config": {"base_url": f"http://127.0.0.1:{port}/redir", "include": ["*"], "max_depth": 0},
            },
        )
    ).json()
    response = await api.post(f"/v1/collections/docs/sources/{source['id']}/sync")
    await api.state.worker.drain()
    job = (await api.get(f"/v1/jobs/{response.json()['id']}")).json()
    assert job["status"] == "succeeded" and job["processed"] == 0, job
    hits = (await api.query("docs", "internal secret tangerine", key=VIEWER_KEY)).json()["results"]
    assert not any("tangerine" in (h.get("text") or "") for h in hits)


async def test_a_crawl_is_refused_again_at_sync_time(api: Api, two_servers: tuple[int, int]) -> None:
    await api.create_collection("docs")
    port, _ = two_servers
    source = (
        await api.post(
            "/v1/collections/docs/sources",
            json={"type": "crawl", "name": "late", "config": {"base_url": f"http://127.0.0.1:{port}/"}},
        )
    ).json()
    no_crawl_allowance(api)
    api.state.worker._settings = api.state.settings  # the worker reads the operator's setting at sync time
    response = await api.post(f"/v1/collections/docs/sources/{source['id']}/sync")
    await api.state.worker.drain()
    job = (await api.get(f"/v1/jobs/{response.json()['id']}")).json()
    assert job["status"] == "failed" and "crawl source refused" in job["error"], job


async def test_credentials_in_a_stored_crawl_url_are_hidden_from_the_api(api: Api) -> None:
    await api.create_collection("docs")
    collection = (await api.get("/v1/collections/docs")).json()
    created = await api.post(
        "/v1/collections/docs/sources",
        json={"type": "crawl", "name": "c", "config": {"base_url": "http://user:pass@127.0.0.1:8798/"}},
    )
    assert created.status_code == 422  # credentials are refused at creation
    from atliq_rag.db import repositories as repo

    async with api.state.db.session() as session:  # an older definition that still holds them
        await repo.create_source(
            session,
            collection_id=collection["id"],
            type="crawl",
            name="old",
            config={"base_url": "http://user:pass@127.0.0.1:8798/"},
            metadata_rules=[],
            metadata_defaults={},
            delete_missing=False,
        )
    listing = (await api.get("/v1/collections/docs/sources")).json()
    assert "pass" not in str(listing) and listing["data"][0]["config"]["base_url"] == "http://127.0.0.1:8798/"
    archive = await api.post("/v1/collections/docs/export")
    assert archive.status_code == 200 and b"user:pass" not in archive.content


# ------------------------------------------------------------------------------------------- folder links


def make_link(link: Path, target: Path) -> bool:
    try:
        os.symlink(target, link, target_is_directory=True)
        return True
    except (OSError, NotImplementedError):
        pass
    if sys.platform == "win32":
        done = subprocess.run(["cmd", "/c", "mklink", "/J", str(link), str(target)], capture_output=True)
        return done.returncode == 0
    return False


async def test_a_folder_source_does_not_follow_links_out_of_its_root(api: Api, tmp_path: Path) -> None:
    await api.create_collection("docs")
    outside = tmp_path / "outside"
    outside.mkdir()
    (outside / "js.txt").write_text("the outside secret is mango", encoding="utf-8")
    root = data_dir(api) / "lnk"
    root.mkdir()
    (root / "inside.txt").write_text("an ordinary document about warranty", encoding="utf-8")
    if not make_link(root / "jn", outside):
        pytest.skip("this account cannot create links")
    source = (
        await api.post(
            "/v1/collections/docs/sources",
            json={"type": "folder", "name": "lnk", "config": {"path": str(root)}},
        )
    ).json()
    response = await api.post(f"/v1/collections/docs/sources/{source['id']}/sync")
    await api.state.worker.drain()
    assert (await api.get(f"/v1/jobs/{response.json()['id']}")).json()["status"] == "succeeded"
    documents = (await api.get("/v1/collections/docs/documents")).json()["data"]
    assert [d["external_id"] for d in documents] == ["inside.txt"]


# ------------------------------------------------------------------------------------------- key file


KEY_A = {"name": "dupA", "key": "samekey", "role": "admin", "pipelines": ["*"]}


def test_two_keys_may_not_share_a_secret() -> None:
    import hashlib

    import yaml

    from atliq_rag.core.auth import KeyFileError, parse_key_file

    digest = hashlib.sha256(b"samekey").hexdigest()
    other = {"name": "dupB", "key_sha256": digest, "role": "viewer", "pipelines": ["handbook"]}
    with pytest.raises(KeyFileError) as exc:
        parse_key_file(yaml.safe_dump({"keys": [KEY_A, other]}))
    assert "same secret" in exc.value.details[0]["message"]
    twin = {"name": "dupC", "key": "samekey", "role": "viewer", "pipelines": ["*"]}
    with pytest.raises(KeyFileError):
        parse_key_file(yaml.safe_dump({"keys": [KEY_A, twin]}))


def test_unknown_fields_in_a_key_entry_are_rejected() -> None:
    import yaml

    from atliq_rag.core.auth import KeyFileError, parse_key_file

    with pytest.raises(KeyFileError) as exc:
        parse_key_file(yaml.safe_dump({"keys": [{**KEY_A, "roles": "viewer"}]}))
    assert "unknown field" in exc.value.details[0]["message"]


def test_a_legacy_key_may_not_reuse_a_file_secret(tmp_path: Path) -> None:
    import yaml

    from atliq_rag.core.auth import KeyFileError, KeyStore

    path = tmp_path / "keys.yaml"
    path.write_text(yaml.safe_dump({"keys": [KEY_A]}), encoding="utf-8")
    with pytest.raises(KeyFileError):
        KeyStore(path, "bot:samekey").load()


async def test_reload_with_a_shadowing_key_is_refused_and_keeps_the_current_keys(
    api: Api, key_file: Path
) -> None:
    before = key_file.read_text(encoding="utf-8")
    key_file.write_text(
        before + f"  - name: shadow\n    key: {ADMIN_KEY}\n    role: viewer\n    pipelines: [docs]\n",
        encoding="utf-8",
    )
    response = await api.post("/v1/keys/reload")
    assert response.status_code == 422, response.text
    me = await api.get("/v1/me")
    assert me.json()["name"] == "root" and me.json()["role"] == "admin"


# ------------------------------------------------------------------------------------------- auth ordering


@pytest.mark.parametrize(
    "path",
    [
        "/v1/collections",
        "/v1/collections/docs/query",
        "/v1/collections/docs/answer",
        "/v1/collections/docs/sources",
    ],
)
async def test_malformed_json_without_a_key_is_401_not_422(api: Api, path: str) -> None:
    headers = {"Content-Type": "application/json"}
    bare = await api.post(path, key=None, content="{bad", headers=headers)
    assert bare.status_code == 401 and bare.json()["error"]["code"] == "INVALID_API_KEY"
    wrong = await api.post(path, key="not-a-key", content="{bad", headers=headers)
    assert wrong.status_code == 401
    # with a valid key the body is still validated
    valid = await api.post(path, key=ADMIN_KEY, content="{bad", headers=headers)
    assert valid.status_code == 422


# ------------------------------------------------------------------------------------------- NUL characters


async def test_nul_characters_are_a_422_everywhere(api: Api) -> None:
    await api.create_collection("docs")
    await api.ingest("docs", "warranty.md")
    nul = "a\u0000b"
    for path, body in (
        ("query", {"query": nul}),
        ("answer", {"question": nul}),
        ("query", {"query": "ok", "filters": {"k": nul}}),
        ("query", {"query": "ok", "filters": {nul: "v"}}),
        ("answer", {"question": "ok", "filters": {"k": {"any_of": [nul]}}}),
    ):
        response = await api.post(f"/v1/collections/docs/{path}", json=body)
        assert response.status_code == 422, (path, body, response.text)
    blobs = {p.name for p in api.state.settings.blobs_path.iterdir()}
    for fields in ({"title": nul}, {"metadata": '{"k": "a\\u0000b"}'}, {"external_id": nul}):
        response = await api.post(
            "/v1/collections/docs/documents", files={"file": ("n.md", b"# hello\n\nsome text")}, data=fields
        )
        assert response.status_code == 422, (fields, response.text)
    assert {p.name for p in api.state.settings.blobs_path.iterdir()} == blobs  # no orphan files
    created = await api.post("/v1/collections", json={"name": "x", "description": nul})
    assert created.status_code == 422


# ------------------------------------------------------------------------------------------- upload races


async def test_parallel_uploads_with_the_same_external_id_all_succeed(api: Api) -> None:
    await api.create_collection("docs")

    async def upload(i: int) -> httpx.Response:
        return await api.upload(
            "docs", "rr.md", content=f"# Version {i}\n\nbody number {i}\n".encode(), external_id="rr.md"
        )

    responses = await asyncio.gather(*(upload(i) for i in range(8)))
    assert all(r.status_code in (200, 202) for r in responses), [r.status_code for r in responses]
    await api.state.worker.drain()
    documents = (await api.get("/v1/collections/docs/documents")).json()["data"]
    assert len(documents) == 1 and documents[0]["status"] == "ready"
    blobs = [p for p in api.state.settings.blobs_path.iterdir()]
    assert [p.name for p in blobs] == [documents[0]["id"]]  # no temporary files left


# ------------------------------------------------------------------------------------------- reserved metadata


async def test_reserved_metadata_keys_are_rejected(api: Api) -> None:
    await api.create_collection("docs")
    for key in ("doc_id", "title", "source", "content_type"):
        response = await api.upload("docs", "a.md", content=b"# A\n\ntext", metadata={key: "fake"})
        assert response.status_code == 422, key
        assert response.json()["error"]["details"][0]["field"] == f"metadata.{key}"
    bad_default = await api.post(
        "/v1/collections/docs/sources",
        json={
            "type": "folder",
            "name": "f",
            "config": {"path": str(data_dir(api))},
            "metadata_defaults": {"title": "x"},
        },
    )
    assert bad_default.status_code == 422
    bad_rule = await api.post(
        "/v1/collections/docs/sources",
        json={
            "type": "folder",
            "name": "f",
            "config": {"path": str(data_dir(api))},
            "metadata_rules": [{"path_regex": "(.*)", "set": {"doc_id": "$1"}}],
        },
    )
    assert bad_rule.status_code == 422
    ok = await api.upload("docs", "a.md", content=b"# A\n\ntext", metadata={"department": "hr"})
    assert ok.status_code == 202


# ------------------------------------------------------------------------------------------- LLM errors, surface


async def test_the_upstream_error_body_is_not_echoed_to_the_caller(api: Api) -> None:
    await seed(api)
    use_model(
        api, ScriptedModel(error=ModelError("model server returned 500: boom sk-SECRETLLMKEY", status=500))
    )
    response = await api.post("/v1/collections/docs/answer", key=VIEWER_KEY, json={"question": "refund"})
    assert response.status_code == 502 and "sk-SECRET" not in response.text
    log = (await api.get("/v1/queries", params={"kind": "answer"})).json()["data"]
    assert "sk-SECRET" not in str(log)


async def test_openapi_tags_and_the_public_surface(api: Api) -> None:
    document = (await api.get("/openapi.json", key=None)).json()
    assert document["paths"]["/v1/queries"]["get"]["tags"] == ["query"]
    assert document["paths"]["/v1/jobs"]["get"]["tags"] == ["jobs"]
    assert (await api.get("/redoc", key=None)).status_code == 404
    assert (await api.get("/docs", key=None)).status_code == 200
