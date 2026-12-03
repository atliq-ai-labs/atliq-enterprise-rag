"""Authentication, the role matrix, pipeline grants and key management."""

from __future__ import annotations

import pytest

from tests.conftest import (
    ADMIN_KEY,
    EDITOR_KEY,
    SCOPED_ADMIN_KEY,
    SCOPED_VIEWER_KEY,
    VIEWER_KEY,
    Api,
)

pytestmark = pytest.mark.integration


async def test_health_is_the_only_open_path(api: Api) -> None:
    ok = await api.get("/health", key=None)
    assert ok.status_code == 200
    assert ok.json() == {"status": "ok", "version": "1.0.0"}
    assert ok.headers["x-request-id"].startswith("req_")
    for path in ("/v1/version", "/v1/me", "/v1/collections", "/v1/jobs", "/v1/queries", "/v1/keys"):
        response = await api.get(path, key=None)
        assert response.status_code == 401, path
        error = response.json()["error"]
        assert error["code"] == "INVALID_API_KEY"
        assert error["request_id"] == response.headers["x-request-id"]


async def test_unknown_key_and_bad_scheme_are_rejected(api: Api) -> None:
    assert (await api.get("/v1/me", key="nope")).status_code == 401
    response = await api.http.get("/v1/me", headers={"Authorization": f"Basic {ADMIN_KEY}"})
    assert response.status_code == 401


async def test_hashed_and_plain_keys_authenticate(api: Api) -> None:
    hashed = (await api.get("/v1/me", key=ADMIN_KEY)).json()
    assert hashed == {"name": "root", "role": "admin", "pipelines": ["*"]}
    plain = (await api.get("/v1/me", key=EDITOR_KEY)).json()
    assert plain == {"name": "editor-docs", "role": "editor", "pipelines": ["docs", "other"]}
    assert "key" not in plain


async def test_version_reports_model_and_parser(api: Api) -> None:
    body = (await api.get("/v1/version", key=VIEWER_KEY)).json()
    assert body == {"version": "1.0.0", "embedding_model": "hash", "parser": "light"}


async def test_viewer_cannot_upload_or_manage(api: Api) -> None:
    await api.create_collection("docs")
    response = await api.upload("docs", "warranty.md", key=VIEWER_KEY)
    assert response.status_code == 403
    error = response.json()["error"]
    assert error["code"] == "FORBIDDEN"
    assert error["details"]["required_role"] == "editor"
    for method, path, role in (
        ("GET", "/v1/jobs", "editor"),
        ("PATCH", "/v1/collections/docs", "admin"),
        ("DELETE", "/v1/collections/docs", "admin"),
        ("POST", "/v1/collections/docs/export", "admin"),
    ):
        denied = await api.call(method, path, key=VIEWER_KEY, json={} if method == "PATCH" else None)
        assert denied.status_code == 403, (method, path)
        assert denied.json()["error"]["details"]["required_role"] == role


async def test_editor_cannot_create_a_pipeline_or_read_the_query_log(api: Api) -> None:
    created = await api.post("/v1/collections", key=EDITOR_KEY, json={"name": "docs"})
    assert created.status_code == 403
    assert created.json()["error"]["details"]["required_role"] == "admin"
    for path in ("/v1/queries", "/v1/keys"):
        assert (await api.get(path, key=EDITOR_KEY)).status_code == 403
    assert (await api.post("/v1/keys/reload", key=EDITOR_KEY)).status_code == 403


async def test_admin_without_the_star_grant_cannot_create_a_pipeline(api: Api) -> None:
    response = await api.post("/v1/collections", key=SCOPED_ADMIN_KEY, json={"name": "docs"})
    assert response.status_code == 403
    details = response.json()["error"]["details"]
    assert details["required_role"] == "admin" and details["required_grant"] == "*"
    for path in ("/v1/queries", "/v1/keys"):
        assert (await api.get(path, key=SCOPED_ADMIN_KEY)).status_code == 403


async def test_editor_can_upload_and_read_jobs(api: Api) -> None:
    await api.create_collection("docs")
    response = await api.upload("docs", "warranty.md", key=EDITOR_KEY)
    assert response.status_code == 202
    assert (await api.get("/v1/jobs", key=EDITOR_KEY)).status_code == 200


async def test_grants_hide_collections_everywhere(api: Api) -> None:
    await api.create_collection("docs")
    await api.create_collection("secret")
    listed = (await api.get("/v1/collections", key=SCOPED_VIEWER_KEY)).json()
    assert [c["name"] for c in listed["data"]] == ["docs"]
    secret_id = (await api.get("/v1/collections/secret")).json()["id"]
    for method, path in (
        ("GET", f"/v1/collections/{secret_id}"),
        ("POST", f"/v1/collections/{secret_id}/query"),
        ("GET", f"/v1/collections/{secret_id}/documents"),
    ):
        response = await api.call(
            method, path, key=SCOPED_VIEWER_KEY, json={"query": "x"} if method == "POST" else None
        )
        assert response.status_code == 404, (method, path)
        assert response.json()["error"]["code"] == "COLLECTION_NOT_FOUND"
    # the same answer as for a collection that does not exist
    missing = await api.get("/v1/collections/col_missing", key=SCOPED_VIEWER_KEY)
    assert missing.json()["error"]["code"] == "COLLECTION_NOT_FOUND"


async def test_jobs_and_queries_of_ungranted_pipelines_are_invisible(api: Api) -> None:
    await api.create_collection("docs")
    await api.create_collection("other")
    await api.ingest("other", "warranty.md")
    job_id = (await api.get("/v1/jobs")).json()["data"][0]["id"]
    # editor-docs is granted docs and other: pick a key that only sees docs
    assert (await api.get(f"/v1/jobs/{job_id}", key=EDITOR_KEY)).status_code == 200
    assert (await api.get(f"/v1/jobs/{job_id}", key=SCOPED_ADMIN_KEY)).status_code == 404
    jobs = (await api.get("/v1/jobs", key=SCOPED_ADMIN_KEY)).json()["data"]
    assert jobs == []
    await api.query("other", "warranty")
    log = (await api.get("/v1/queries")).json()["data"]
    assert any(entry["key_name"] == "root" for entry in log)


async def test_reload_keeps_the_old_keys_when_the_file_is_invalid(api: Api) -> None:
    path = api.app.state.rag.settings.api_keys_file
    original = open(path, encoding="utf-8").read()
    try:
        with open(path, "w", encoding="utf-8") as handle:
            handle.write("keys:\n  - name: broken\n    role: wizard\n    pipelines: []\n")
        response = await api.post("/v1/keys/reload")
        assert response.status_code == 422
        error = response.json()["error"]
        assert error["code"] == "VALIDATION_ERROR" and error["details"]
        assert (await api.get("/v1/me", key=EDITOR_KEY)).status_code == 200  # the old keys are still in place
        with open(path, "w", encoding="utf-8") as handle:
            handle.write(
                original + "  - name: extra\n    key: extra-key\n    role: viewer\n    pipelines: ['*']\n"
            )
        reloaded = await api.post("/v1/keys/reload")
        assert reloaded.status_code == 200 and reloaded.json()["keys"] == 6
        assert (await api.get("/v1/me", key="extra-key")).status_code == 200
    finally:
        with open(path, "w", encoding="utf-8") as handle:
            handle.write(original)
        await api.post("/v1/keys/reload")


async def test_keys_listing_never_contains_secrets(api: Api) -> None:
    response = await api.get("/v1/keys")
    assert response.status_code == 200
    names = [k["name"] for k in response.json()["data"]]
    assert names == ["root", "editor-docs", "viewer-all", "admin-docs", "viewer-docs"]
    text = response.text
    for secret in (ADMIN_KEY, EDITOR_KEY, VIEWER_KEY, SCOPED_ADMIN_KEY, SCOPED_VIEWER_KEY):
        assert secret not in text
    assert "key_sha256" not in text
