"""Export: the project renders, its tests pass, it holds no keys, and it answers like the hosted collection."""

from __future__ import annotations

import io
import json
import os
import subprocess
import sys
import textwrap
import uuid
import zipfile
from pathlib import Path
from typing import Any

import pytest
import yaml

from tests.conftest import (
    ADMIN_KEY,
    CORPUS,
    EDITOR_KEY,
    SCOPED_ADMIN_KEY,
    SCOPED_VIEWER_KEY,
    VIEWER_KEY,
    Api,
)

pytestmark = pytest.mark.integration

QUESTIONS = json.loads(
    (Path(__file__).resolve().parents[2] / "examples" / "questions.json").read_text(encoding="utf-8")
)


async def corpus_collection(api: Api, name: str = "handbook") -> None:
    await api.create_collection(name, description="Northwind Outfitters handbook")
    source = (
        await api.post(
            f"/v1/collections/{name}/sources",
            json={
                "type": "folder",
                "name": "corpus",
                "config": {"path": str(CORPUS), "exclude": ["index.html"]},
                "metadata_defaults": {"allowed_roles": ["staff", "public"]},
                "metadata_rules": [{"path_regex": r"\.([a-z]+)$", "set": {"format": "$1"}}],
            },
        )
    ).json()
    await api.post(f"/v1/collections/{name}/sources/{source['id']}/sync")
    await api.state.worker.drain()


@pytest.fixture
async def corpus_api(api: Api, tmp_path: Path) -> Api:
    # folder sources must sit under the data directory: point the data directory at the examples folder
    object.__setattr__(api.state.settings, "data_dir", str(CORPUS.parent))
    await corpus_collection(api)
    return api


async def export(api: Api, name: str = "handbook", **params: str) -> zipfile.ZipFile:
    response = await api.post(f"/v1/collections/{name}/export", params=params)
    assert response.status_code == 200, response.text
    assert response.headers["content-type"] == "application/zip"
    assert f"{name}-pipeline.zip" in response.headers["content-disposition"]
    return zipfile.ZipFile(io.BytesIO(response.content))


async def test_the_export_contains_the_project_and_no_secrets(corpus_api: Api) -> None:
    for question in QUESTIONS[:3]:
        await corpus_api.query("handbook", question["question"])
    await corpus_api.query("handbook", QUESTIONS[0]["question"])  # a repeated text appears once
    archive = await export(corpus_api, include_documents="true", include_queries="true")
    names = set(archive.namelist())
    package = next(n.split("/")[1] for n in names if n.startswith("src/") and n.endswith("/pipeline.py"))
    for expected in (
        "spec/pipeline.yaml",
        f"src/{package}/pipeline.py",
        f"src/{package}/hooks.py",
        f"src/{package}/settings.py",
        f"src/{package}/ingest.py",
        f"src/{package}/serve.py",
        "Dockerfile",
        "compose.yml",
        ".env.example",
        "Makefile",
        ".github/workflows/ci.yml",
        "README.md",
        "tests/queries.jsonl",
    ):
        assert expected in names, expected
    spec = yaml.safe_load(archive.read("spec/pipeline.yaml"))
    body = spec["spec"]
    assert spec["metadata"]["name"] == "handbook"
    assert body["chunker"] == {"type": "structure", "max_tokens": 480, "overlap": 64}
    assert body["embedder"] == {"type": "hash", "dimensions": 384}
    assert body["index"] == {"type": "pgvector", "collection": "handbook"}
    assert body["retriever"]["mode"] == "hybrid" and body["retriever"]["top_k"] == 8
    assert body["sources"][0]["name"] == "corpus" and body["sources"][0]["config"]["path"] == "./data/corpus"
    assert body["sources"][0]["metadata_defaults"] == {"allowed_roles": ["staff", "public"]}
    assert body["metadata_rules"] == [{"path_regex": r"\.([a-z]+)$", "set": {"format": "$1"}}]
    assert sum(1 for n in names if n.startswith("data/corpus/")) == 11
    queries = [json.loads(line) for line in archive.read("tests/queries.jsonl").decode().splitlines()]
    assert [q["query"] for q in queries] == [
        QUESTIONS[0]["question"],
        QUESTIONS[2]["question"],
        QUESTIONS[1]["question"],
    ]
    assert all(set(q) == {"query"} for q in queries)  # texts only: no results, no key names
    # nothing secret: not the API keys, not their digests, not the model endpoint's key, not the database URL
    secrets = [
        ADMIN_KEY,
        EDITOR_KEY,
        VIEWER_KEY,
        SCOPED_ADMIN_KEY,
        SCOPED_VIEWER_KEY,
        "secret-password",
        "rag:rag@",
    ]
    secrets += [
        line.split(":")[-1].strip().strip('"')
        for line in open(corpus_api.state.settings.api_keys_file, encoding="utf-8")
        if "key_sha256" in line
    ]
    for name in names:
        if name.startswith("data/"):
            continue
        text = archive.read(name).decode("utf-8", errors="ignore")
        for secret in secrets:
            assert secret not in text, (name, secret)


async def test_export_without_documents_explains_where_to_put_them(corpus_api: Api) -> None:
    archive = await export(corpus_api)
    names = set(archive.namelist())
    assert "data/README.md" in names and not any(n.startswith("data/corpus/") for n in names)
    spec = yaml.safe_load(archive.read("spec/pipeline.yaml"))
    assert spec["spec"]["sources"][0]["config"]["path"] == "./data/corpus"


async def test_the_export_limit_is_enforced(corpus_api: Api) -> None:
    object.__setattr__(corpus_api.state.settings, "export_max_document_mb", 0)
    too_large = await corpus_api.post("/v1/collections/handbook/export", params={"include_documents": "true"})
    assert too_large.status_code == 413 and too_large.json()["error"]["code"] == "EXPORT_TOO_LARGE"
    assert (
        await corpus_api.post("/v1/collections/handbook/export")
    ).status_code == 200  # without documents it is small


async def test_uploaded_documents_are_exported_under_uploads(api: Api) -> None:
    await api.create_collection("docs")
    await api.ingest("docs", "warranty.md", external_id="legal/warranty.md")
    await api.ingest("docs", "returns-policy.pdf")
    archive = await export(api, "docs", include_documents="true")
    names = archive.namelist()
    assert (
        "data/uploads/legal/warranty.md" in names
        and "data/uploads/Northwind-Outfitters-Returns-Policy.pdf" in names
    ), [n for n in names if n.startswith("data")]
    spec = yaml.safe_load(archive.read("spec/pipeline.yaml"))
    assert [s["name"] for s in spec["spec"]["sources"]] == ["uploads"]
    assert (await api.post("/v1/collections/docs/export", key=VIEWER_KEY)).status_code == 403


def _run(
    args: list[str], cwd: Path, env: dict[str, str], timeout: int = 300
) -> subprocess.CompletedProcess[str]:
    return subprocess.run(args, cwd=cwd, env=env, capture_output=True, text=True, timeout=timeout)


async def test_the_exported_project_passes_its_tests_and_returns_the_same_results(
    corpus_api: Api, tmp_path: Path, pg_admin_url: str
) -> None:
    import psycopg

    archive = await export(corpus_api, include_documents="true", include_queries="true")
    project = tmp_path / "project"
    archive.extractall(project)
    package = next(p.parent.name for p in (project / "src").glob("*/pipeline.py"))
    env = {**os.environ, "PYTHONPATH": str(project / "src"), "PYTHONIOENCODING": "utf-8"}
    for variable in ("DATABASE_URL", "ATLIQ_RAG_DSN"):
        env.pop(variable, None)

    # 1. the generated tests (offline: in-memory index, hash embedder)
    tests = _run([sys.executable, "-m", "pytest", "-q", "-p", "no:cacheprovider", "tests"], project, env)
    assert tests.returncode == 0, tests.stdout[-2000:] + tests.stderr[-2000:]

    # 2. ingest the exported documents into a database of its own and query it with the project's code
    name = f"rag_export_{uuid.uuid4().hex[:8]}"
    with psycopg.connect(pg_admin_url, autocommit=True) as conn:
        conn.execute(f'CREATE DATABASE "{name}"')
    try:
        dsn = pg_admin_url.rsplit("/", 1)[0] + "/" + name
        env["DATABASE_URL"] = dsn
        driver = project / "run_project.py"
        driver.write_text(
            textwrap.dedent(
                f"""
                import asyncio, json, sys
                if sys.platform == "win32":
                    asyncio.set_event_loop_policy(asyncio.WindowsSelectorEventLoopPolicy())
                from {package}.pipeline import pipeline
                QUESTIONS = json.load(open(sys.argv[1], encoding="utf-8"))

                async def main():
                    async with pipeline:
                        report = await pipeline.ingest_sources()
                        out = {{"documents": report.documents, "failed": len(report.failed), "answers": {{}}}}
                        for q in QUESTIONS:
                            result = await pipeline.query(q["question"], top_k=5)
                            out["answers"][q["id"]] = [[h.metadata.get("source"), h.section, h.text] for h in result.hits]
                    print("RESULT" + json.dumps(out))

                asyncio.run(main())
                """
            ),
            encoding="utf-8",
        )
        questions_file = tmp_path / "questions.json"
        questions_file.write_text(json.dumps(QUESTIONS), encoding="utf-8")
        ran = _run([sys.executable, str(driver), str(questions_file)], project, env)
        assert ran.returncode == 0, ran.stdout[-2000:] + ran.stderr[-3000:]
        exported: dict[str, Any] = json.loads(
            next(line for line in ran.stdout.splitlines() if line.startswith("RESULT"))[6:]
        )
    finally:
        with psycopg.connect(pg_admin_url, autocommit=True) as conn:
            conn.execute(f'DROP DATABASE IF EXISTS "{name}" WITH (FORCE)')
    assert exported["documents"] == 11 and exported["failed"] == 0

    # 3. the hosted collection returns the same ranked chunks
    for question in QUESTIONS:
        hosted = (await corpus_api.query("handbook", question["question"], top_k=5)).json()["results"]
        hosted_view = [[h["metadata"].get("source"), h["section"], h["text"]] for h in hosted]
        assert exported["answers"][question["id"]] == hosted_view, question["id"]
