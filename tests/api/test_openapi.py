"""The OpenAPI document: every endpoint is in it, and real responses match their declared schemas."""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

import httpx
import pytest
from jsonschema import Draft202012Validator
from referencing import Registry, Resource
from referencing.jsonschema import DRAFT202012

from atliq_rag.config import Settings
from atliq_rag.main import create_app
from tests.conftest import EDITOR_KEY, VIEWER_KEY, Api

ROOT = Path(__file__).resolve().parents[2]

EXPECTED = [
    ("get", "/health"),
    ("get", "/v1/version"),
    ("get", "/v1/me"),
    ("get", "/v1/keys"),
    ("post", "/v1/keys/reload"),
    ("post", "/v1/collections"),
    ("get", "/v1/collections"),
    ("get", "/v1/collections/{collection}"),
    ("patch", "/v1/collections/{collection}"),
    ("delete", "/v1/collections/{collection}"),
    ("post", "/v1/collections/{collection}/export"),
    ("post", "/v1/collections/{collection}/documents"),
    ("get", "/v1/collections/{collection}/documents"),
    ("get", "/v1/collections/{collection}/documents/{document}"),
    ("delete", "/v1/collections/{collection}/documents/{document}"),
    ("get", "/v1/collections/{collection}/documents/{document}/chunks"),
    ("post", "/v1/collections/{collection}/documents/{document}/reindex"),
    ("post", "/v1/collections/{collection}/sources"),
    ("get", "/v1/collections/{collection}/sources"),
    ("delete", "/v1/collections/{collection}/sources/{source}"),
    ("post", "/v1/collections/{collection}/sources/{source}/sync"),
    ("get", "/v1/jobs/{job}"),
    ("get", "/v1/jobs"),
    ("post", "/v1/collections/{collection}/query"),
    ("post", "/v1/collections/{collection}/answer"),
    ("get", "/v1/queries"),
    ("post", "/mcp"),
]


def build_document() -> dict[str, Any]:
    return create_app(Settings()).openapi()


def test_every_endpoint_is_in_the_document() -> None:
    document = build_document()
    for method, path in EXPECTED:
        assert method in document["paths"].get(path, {}), (method, path)
    # nothing else of the API is missing: every route that is not UI, static or documentation is documented
    # (``/`` only redirects to the explorer)
    app = create_app(Settings())
    undocumented = []
    for route in app.routes:
        path = getattr(route, "path", "")
        if (
            path == "/"
            or path.startswith(("/ui", "/docs", "/redoc", "/openapi.json"))
            or not hasattr(route, "methods")
        ):
            continue
        for method in route.methods - {"HEAD", "OPTIONS"}:
            if method.lower() not in document["paths"].get(path, {}):
                undocumented.append((method, path))
    assert undocumented == []


def test_the_document_describes_the_api() -> None:
    document = build_document()
    assert document["info"]["title"] == "Atliq Enterprise RAG API" and document["info"]["version"] == "1.0.0"
    assert "Known limitations" in document["info"]["description"]
    assert "HTTPBearer" in document["components"]["securitySchemes"]
    for method, path in EXPECTED:
        operation = document["paths"][path][method]
        assert operation.get("summary") and operation.get("tags"), (method, path)
        if path != "/health":
            assert operation.get("security"), (method, path)


def test_the_committed_document_is_current() -> None:
    committed = ROOT / "openapi" / "openapi.json"
    assert committed.is_file(), "run `make openapi`"
    assert json.loads(committed.read_text(encoding="utf-8")) == json.loads(
        json.dumps(build_document(), sort_keys=True)
    ), "openapi/openapi.json is out of date: run `make openapi`"


# ---------------------------------------------------------------------------------------- responses vs schemas


def _validator(document: dict[str, Any], schema: dict[str, Any]) -> Draft202012Validator:
    registry = Registry().with_resource(
        "urn:openapi",
        Resource.from_contents(
            {**document, "$schema": "https://json-schema.org/draft/2020-12/schema"}, DRAFT202012
        ),
    )
    wrapped = (
        {"$ref": "urn:openapi#/components/schemas/" + schema["$ref"].rsplit("/", 1)[-1]}
        if "$ref" in schema
        else schema
    )
    return Draft202012Validator(wrapped, registry=registry)


def conforms(api: Api, response: httpx.Response, method: str, template: str) -> None:
    document = api.app.openapi()
    declared = document["paths"][template][method]["responses"]
    entry = declared.get(str(response.status_code))
    assert entry is not None, (
        f"{method.upper()} {template} does not declare {response.status_code}: {sorted(declared)}"
    )
    content = entry.get("content", {}).get("application/json")
    if content is None:
        return
    errors = list(_validator(document, content["schema"]).iter_errors(response.json()))
    assert not errors, (
        f"{method.upper()} {template} {response.status_code}: {errors[0].message} at {list(errors[0].path)}"
    )


@pytest.mark.integration
async def test_responses_match_the_declared_schemas(api: Api) -> None:
    pairs: list[tuple[httpx.Response, str, str]] = []

    async def check(
        method: str, path: str, template: str, key: str | None = "test-admin-key", **kw: Any
    ) -> httpx.Response:
        response = await api.call(method.upper(), path, key=key, **kw)
        pairs.append((response, method, template))
        return response

    await check("get", "/health", "/health", key=None)
    await check("get", "/v1/version", "/v1/version")
    await check("get", "/v1/me", "/v1/me")
    await check("get", "/v1/keys", "/v1/keys")
    await check("post", "/v1/keys/reload", "/v1/keys/reload")
    created = await check("post", "/v1/collections", "/v1/collections", json={"name": "docs"})
    cid = created.json()["id"]
    await check("get", "/v1/collections", "/v1/collections")
    await check("get", f"/v1/collections/{cid}", "/v1/collections/{collection}")
    await check("patch", f"/v1/collections/{cid}", "/v1/collections/{collection}", json={"description": "d"})
    upload = await check(
        "post",
        f"/v1/collections/{cid}/documents",
        "/v1/collections/{collection}/documents",
        files={"file": ("a.md", b"# A\n\nwarranty text")},
    )
    await api.state.worker.drain()
    await check(
        "post",
        f"/v1/collections/{cid}/documents",
        "/v1/collections/{collection}/documents",
        files={"file": ("a.md", b"# A\n\nwarranty text")},
    )
    did = upload.json()["document"]["id"]
    await check("get", f"/v1/collections/{cid}/documents", "/v1/collections/{collection}/documents")
    await check(
        "get", f"/v1/collections/{cid}/documents/{did}", "/v1/collections/{collection}/documents/{document}"
    )
    await check(
        "get",
        f"/v1/collections/{cid}/documents/{did}/chunks",
        "/v1/collections/{collection}/documents/{document}/chunks",
    )
    reindex = await check(
        "post",
        f"/v1/collections/{cid}/documents/{did}/reindex",
        "/v1/collections/{collection}/documents/{document}/reindex",
    )
    await api.state.worker.drain()
    await check("get", f"/v1/jobs/{reindex.json()['id']}", "/v1/jobs/{job}")
    await check("get", "/v1/jobs", "/v1/jobs")
    data_dir = api.state.settings.data_dir
    source = await check(
        "post",
        f"/v1/collections/{cid}/sources",
        "/v1/collections/{collection}/sources",
        json={"type": "folder", "name": "s", "config": {"path": data_dir}},
    )
    await check("get", f"/v1/collections/{cid}/sources", "/v1/collections/{collection}/sources")
    sync = await check(
        "post",
        f"/v1/collections/{cid}/sources/{source.json()['id']}/sync",
        "/v1/collections/{collection}/sources/{source}/sync",
    )
    await api.state.worker.drain()
    assert sync.status_code == 202
    await check(
        "post",
        f"/v1/collections/{cid}/query",
        "/v1/collections/{collection}/query",
        json={"query": "warranty"},
    )
    await check(
        "post",
        f"/v1/collections/{cid}/query",
        "/v1/collections/{collection}/query",
        json={"query": "warranty", "include_text": False},
    )
    await check(
        "post",
        f"/v1/collections/{cid}/answer",
        "/v1/collections/{collection}/answer",
        json={"question": "warranty"},
    )
    await check(
        "post",
        f"/v1/collections/{cid}/answer",
        "/v1/collections/{collection}/answer",
        json={"question": "warranty", "filters": {"x": "y"}},
    )
    await check("get", "/v1/queries", "/v1/queries")
    # errors
    await check("get", "/v1/me", "/v1/me", key=None)
    await check(
        "post",
        f"/v1/collections/{cid}/documents",
        "/v1/collections/{collection}/documents",
        key=VIEWER_KEY,
        files={"file": ("a.md", b"x")},
    )
    await check("get", "/v1/collections/col_none", "/v1/collections/{collection}")
    await check("post", "/v1/collections", "/v1/collections", json={"name": "bad name"})
    await check("post", "/v1/collections", "/v1/collections", key=EDITOR_KEY, json={"name": "x"})
    await check(
        "post",
        f"/v1/collections/{cid}/documents",
        "/v1/collections/{collection}/documents",
        files={"file": ("a.png", b"x")},
    )
    await check("get", "/v1/jobs/job_none", "/v1/jobs/{job}")
    await check(
        "get",
        f"/v1/collections/{cid}/documents/doc_none",
        "/v1/collections/{collection}/documents/{document}",
    )
    await check(
        "delete",
        f"/v1/collections/{cid}/sources/{source.json()['id']}",
        "/v1/collections/{collection}/sources/{source}",
    )
    await check(
        "delete",
        f"/v1/collections/{cid}/documents/{did}",
        "/v1/collections/{collection}/documents/{document}",
    )
    await check("delete", f"/v1/collections/{cid}", "/v1/collections/{collection}")
    assert len(pairs) > 30
    for response, method, template in pairs:
        conforms(api, response, method, template)
