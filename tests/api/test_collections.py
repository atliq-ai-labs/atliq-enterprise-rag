"""Collections: creation rules, settings, patching and deletion."""

from __future__ import annotations

import pytest

from tests.conftest import Api

pytestmark = pytest.mark.integration


async def test_create_get_list_and_delete(api: Api) -> None:
    created = await api.create_collection("docs", description="Handbook")
    assert created["id"].startswith("col_")
    assert created["embedding_model"] == "hash" and created["embedding_dim"] == 384
    assert created["chunk_max_tokens"] == 480 and created["chunk_overlap_tokens"] == 64
    assert created["settings"] == {
        "retrieval": {"mode": "hybrid", "top_k": 8},
        "answer": {"model": "default", "instructions": ""},
    }
    assert created["documents"] == 0 and created["chunks"] == 0
    assert created["created_at"].endswith("Z")

    fetched = (await api.get(f"/v1/collections/{created['id']}")).json()
    assert fetched["name"] == "docs"
    by_name = (await api.get("/v1/collections/docs")).json()
    assert by_name["id"] == created["id"]

    await api.ingest("docs", "warranty.md")
    counted = (await api.get("/v1/collections/docs")).json()
    assert counted["documents"] == 1 and counted["chunks"] >= 3

    listed = (await api.get("/v1/collections")).json()
    assert listed["next_cursor"] is None and [c["name"] for c in listed["data"]] == ["docs"]

    assert (await api.delete("/v1/collections/docs")).status_code == 204
    assert (await api.get("/v1/collections/docs")).status_code == 404
    assert (await api.get("/v1/jobs")).json()["data"] == []


async def test_names_are_unique_and_validated(api: Api) -> None:
    await api.create_collection("docs")
    duplicate = await api.post("/v1/collections", json={"name": "docs"})
    assert duplicate.status_code == 409 and duplicate.json()["error"]["code"] == "COLLECTION_EXISTS"
    for bad in ("", "has space", "-leading", "x" * 41, "col_prefixed"):
        response = await api.post("/v1/collections", json={"name": bad})
        assert response.status_code == 422, bad
        assert response.json()["error"]["code"] == "VALIDATION_ERROR"


async def test_chunk_settings_are_validated(api: Api) -> None:
    ok = await api.post(
        "/v1/collections", json={"name": "limit", "chunk_max_tokens": 480, "chunk_overlap_tokens": 0}
    )
    assert ok.status_code == 201
    too_big = await api.post("/v1/collections", json={"name": "big", "chunk_max_tokens": 481})
    assert too_big.status_code == 422
    assert too_big.json()["error"]["details"][0]["field"] == "chunk_max_tokens"
    overlap = await api.post(
        "/v1/collections", json={"name": "overlap", "chunk_max_tokens": 100, "chunk_overlap_tokens": 100}
    )
    assert overlap.status_code == 422
    assert overlap.json()["error"]["details"][0]["field"] == "chunk_overlap_tokens"


async def test_settings_are_validated_and_merged(api: Api) -> None:
    created = await api.create_collection("docs", settings={"retrieval": {"top_k": 3}})
    assert created["settings"]["retrieval"] == {"mode": "hybrid", "top_k": 3}
    for bad in (
        {"retrieval": {"top_k": 51}},
        {"retrieval": {"mode": "fuzzy"}},
        {"colour": {}},
        {"answer": {"model": ""}},
    ):
        response = await api.post("/v1/collections", json={"name": "bad", "settings": bad})
        assert response.status_code == 422, bad


async def test_patch_changes_description_and_settings(api: Api) -> None:
    created = await api.create_collection("docs")
    patched = await api.patch(
        f"/v1/collections/{created['id']}",
        json={
            "description": "New",
            "settings": {"retrieval": {"mode": "keyword"}, "answer": {"instructions": "Be brief."}},
        },
    )
    assert patched.status_code == 200
    body = patched.json()
    assert body["description"] == "New"
    assert body["settings"]["retrieval"] == {"mode": "keyword", "top_k": 8}
    assert body["settings"]["answer"] == {"model": "default", "instructions": "Be brief."}


async def test_chunk_settings_cannot_change(api: Api) -> None:
    created = await api.create_collection("docs")
    for body in ({"chunk_max_tokens": 200}, {"chunk_overlap_tokens": 10}, {"embedding_model": "other"}):
        response = await api.patch(f"/v1/collections/{created['id']}", json=body)
        assert response.status_code == 409, body
        assert response.json()["error"]["code"] == "REINDEX_REQUIRED"
    same = await api.patch(f"/v1/collections/{created['id']}", json={"chunk_max_tokens": 480})
    assert same.status_code == 200
    unknown = await api.patch(f"/v1/collections/{created['id']}", json={"colour": "red"})
    assert unknown.status_code == 422


async def test_retrieval_defaults_apply_to_a_query_that_omits_them(api: Api) -> None:
    created = await api.create_collection("docs", settings={"retrieval": {"mode": "vector", "top_k": 2}})
    await api.ingest("docs", "handbook.pdf")
    first = (await api.query("docs", "annual leave days")).json()
    assert first["mode"] == "vector" and len(first["results"]) == 2
    await api.patch(
        f"/v1/collections/{created['id']}", json={"settings": {"retrieval": {"mode": "keyword", "top_k": 1}}}
    )
    second = (await api.query("docs", "annual leave days")).json()
    assert second["mode"] == "keyword" and len(second["results"]) == 1
    override = (await api.query("docs", "annual leave days", mode="hybrid", top_k=4)).json()
    assert override["mode"] == "hybrid" and len(override["results"]) == 4


async def test_pagination(api: Api) -> None:
    for name in ("a1", "a2", "a3"):
        await api.create_collection(name)
    first = (await api.get("/v1/collections", params={"limit": 2})).json()
    assert [c["name"] for c in first["data"]] == ["a1", "a2"] and first["next_cursor"]
    second = (await api.get("/v1/collections", params={"limit": 2, "cursor": first["next_cursor"]})).json()
    assert [c["name"] for c in second["data"]] == ["a3"] and second["next_cursor"] is None
    assert (await api.get("/v1/collections", params={"limit": 201})).status_code == 422
    assert (await api.get("/v1/collections", params={"cursor": "!!"})).status_code == 422


async def test_validation_errors_use_the_standard_shape(api: Api) -> None:
    response = await api.post("/v1/collections", json={"nom": "x"})
    assert response.status_code == 422
    error = response.json()["error"]
    assert error["code"] == "VALIDATION_ERROR" and error["request_id"]
    assert {d["field"] for d in error["details"]} >= {"name", "nom"}
    assert all("message" in d for d in error["details"])
    missing = await api.get("/v1/nothing-here")
    assert missing.status_code == 404 and missing.json()["error"]["code"] == "NOT_FOUND"
