"""Shared fixtures.

Tests that need PostgreSQL with pgvector use ``RAG_TEST_DATABASE_URL`` (an admin URL of a running server, for
example ``postgresql://rag:rag@localhost:55433/postgres``; each session creates a database of its own in it), or
start a ``pgvector/pgvector:pg16`` container with Testcontainers. They skip when neither is possible.
"""

from __future__ import annotations

import asyncio
import hashlib
import json
import os
import sys
import uuid
from collections.abc import AsyncIterator, Iterator
from pathlib import Path
from typing import Any

import httpx
import pytest

if sys.platform == "win32":  # psycopg's async mode needs the selector event loop
    asyncio.set_event_loop_policy(asyncio.WindowsSelectorEventLoopPolicy())

from atliq_rag.config import Settings  # noqa: E402
from atliq_rag.core.auth import KeyStore  # noqa: E402
from atliq_rag.main import create_app  # noqa: E402

ROOT = Path(__file__).resolve().parents[1]
CORPUS = ROOT / "examples" / "corpus"
PGVECTOR_IMAGE = "pgvector/pgvector:pg16"

ADMIN_KEY = "test-admin-key"
EDITOR_KEY = "test-editor-key"
VIEWER_KEY = "test-viewer-key"
SCOPED_ADMIN_KEY = "test-scoped-admin-key"
SCOPED_VIEWER_KEY = "test-scoped-viewer-key"


def _sha(key: str) -> str:
    return hashlib.sha256(key.encode()).hexdigest()


KEY_FILE = f"""
keys:
  - name: root
    key_sha256: "{_sha(ADMIN_KEY)}"
    role: admin
    pipelines: ["*"]
  - name: editor-docs
    key: {EDITOR_KEY}
    role: editor
    pipelines: ["docs", "other"]
  - name: viewer-all
    key_sha256: "{_sha(VIEWER_KEY)}"
    role: viewer
    pipelines: ["*"]
  - name: admin-docs
    key: {SCOPED_ADMIN_KEY}
    role: admin
    pipelines: ["docs"]
  - name: viewer-docs
    key: {SCOPED_VIEWER_KEY}
    role: viewer
    pipelines: ["docs"]
"""


def pytest_configure(config: pytest.Config) -> None:
    config.addinivalue_line("markers", "integration: needs PostgreSQL with pgvector")


# ------------------------------------------------------------------------------------------- the database


@pytest.fixture(scope="session")
def pg_admin_url() -> Iterator[str]:
    """The admin URL of a PostgreSQL server with pgvector (libpq form, database ``postgres``)."""
    explicit = os.environ.get("RAG_TEST_DATABASE_URL")
    if explicit:
        yield explicit.replace("postgresql+psycopg://", "postgresql://")
        return
    try:
        from testcontainers.postgres import PostgresContainer

        container = PostgresContainer(
            PGVECTOR_IMAGE, username="rag", password="rag", dbname="postgres", driver=None
        )
        container.start()
    except Exception as exc:  # no Docker, or the image is not available locally
        pytest.skip(f"no PostgreSQL with pgvector available: {type(exc).__name__}: {str(exc)[:120]}")
    try:
        yield container.get_connection_url().replace("postgresql+psycopg2://", "postgresql://")
    finally:
        container.stop()


@pytest.fixture(scope="session")
def database_url(pg_admin_url: str) -> Iterator[str]:
    """A fresh, migrated database for the test session (SQLAlchemy URL)."""
    import psycopg
    from alembic import command
    from alembic.config import Config

    name = f"rag_test_{uuid.uuid4().hex[:10]}"
    with psycopg.connect(pg_admin_url, autocommit=True) as conn:
        conn.execute(f'CREATE DATABASE "{name}"')
    base = pg_admin_url.rsplit("/", 1)[0]
    url = f"{base}/{name}"
    cfg = Config(str(ROOT / "alembic.ini"))
    cfg.set_main_option("script_location", str(ROOT / "migrations"))
    cfg.set_main_option("sqlalchemy.url", url.replace("postgresql://", "postgresql+psycopg://"))
    command.upgrade(cfg, "head")
    try:
        yield url.replace("postgresql://", "postgresql+psycopg://")
    finally:
        with psycopg.connect(pg_admin_url, autocommit=True) as conn:
            conn.execute(f'DROP DATABASE IF EXISTS "{name}" WITH (FORCE)')


@pytest.fixture
def clean_database(database_url: str) -> str:
    import psycopg

    with psycopg.connect(
        database_url.replace("postgresql+psycopg://", "postgresql://"), autocommit=True
    ) as conn:
        conn.execute("TRUNCATE collections, query_log, ingest_jobs RESTART IDENTITY CASCADE")
    return database_url


# ------------------------------------------------------------------------------------------- the service


@pytest.fixture
def key_file(tmp_path: Path) -> Path:
    path = tmp_path / "keys.yaml"
    path.write_text(KEY_FILE, encoding="utf-8")
    return path


@pytest.fixture
def settings(tmp_path: Path, clean_database: str, key_file: Path) -> Settings:
    data = tmp_path / "data"
    (data / "blobs").mkdir(parents=True)
    return Settings.from_env(
        {
            "DATABASE_URL": clean_database,
            "API_KEYS_FILE": str(key_file),
            "EMBEDDING_MODEL": "hash",
            "CRAWL_ALLOW_HOSTS": "127.0.0.1",
            "DATA_DIR": str(data),
            "DOCS_DIR": str(ROOT / "docs"),
            "UI_USER": "admin",
            "UI_PASSWORD": "secret-password",
        }
    )


class Api:
    """An HTTP client bound to the application, with the test keys."""

    def __init__(self, app: Any, http: httpx.AsyncClient) -> None:
        self.app = app
        self.http = http

    @property
    def state(self) -> Any:
        return self.app.state.rag

    @staticmethod
    def bearer(key: str) -> dict[str, str]:
        return {"Authorization": f"Bearer {key}"}

    async def call(self, method: str, path: str, key: str | None = ADMIN_KEY, **kw: Any) -> httpx.Response:
        headers = {**self.bearer(key), **kw.pop("headers", {})} if key else kw.pop("headers", {})
        return await self.http.request(method, path, headers=headers, **kw)

    async def get(self, path: str, key: str | None = ADMIN_KEY, **kw: Any) -> httpx.Response:
        return await self.call("GET", path, key, **kw)

    async def post(self, path: str, key: str | None = ADMIN_KEY, **kw: Any) -> httpx.Response:
        return await self.call("POST", path, key, **kw)

    async def patch(self, path: str, key: str | None = ADMIN_KEY, **kw: Any) -> httpx.Response:
        return await self.call("PATCH", path, key, **kw)

    async def delete(self, path: str, key: str | None = ADMIN_KEY, **kw: Any) -> httpx.Response:
        return await self.call("DELETE", path, key, **kw)

    async def create_collection(
        self, name: str = "docs", key: str = ADMIN_KEY, **body: Any
    ) -> dict[str, Any]:
        response = await self.post("/v1/collections", key, json={"name": name, **body})
        assert response.status_code == 201, response.text
        return dict(response.json())

    async def upload(
        self,
        collection: str,
        filename: str,
        content: bytes | None = None,
        key: str = ADMIN_KEY,
        metadata: dict[str, Any] | None = None,
        external_id: str | None = None,
        title: str | None = None,
    ) -> httpx.Response:
        data = content if content is not None else (CORPUS / filename).read_bytes()
        fields: dict[str, str] = {}
        if metadata is not None:
            fields["metadata"] = json.dumps(metadata)
        if external_id is not None:
            fields["external_id"] = external_id
        if title is not None:
            fields["title"] = title
        return await self.post(
            f"/v1/collections/{collection}/documents",
            key,
            files={"file": (filename, data)},
            data=fields or None,
        )

    async def ingest(self, collection: str, filename: str, **kw: Any) -> dict[str, Any]:
        """Upload and wait for the ingestion to finish."""
        response = await self.upload(collection, filename, **kw)
        assert response.status_code in (200, 202), response.text
        await self.state.worker.drain()
        return dict(response.json())

    async def query(self, collection: str, query: str, key: str = ADMIN_KEY, **body: Any) -> httpx.Response:
        return await self.post(f"/v1/collections/{collection}/query", key, json={"query": query, **body})


@pytest.fixture
async def api(settings: Settings) -> AsyncIterator[Api]:
    """The application, started. Its lifespan runs in one task of its own: the MCP transport's task group must be
    entered and left by the same task, which fixture setup and teardown are not."""
    app = create_app(settings, keys=KeyStore(settings.api_keys_file))
    started, stop = asyncio.Event(), asyncio.Event()

    async def run() -> None:
        async with app.router.lifespan_context(app):
            started.set()
            await stop.wait()

    task = asyncio.create_task(run())
    waiter = asyncio.create_task(started.wait())
    await asyncio.wait({task, waiter}, return_when=asyncio.FIRST_COMPLETED)
    if task.done():
        task.result()
    try:
        transport = httpx.ASGITransport(app=app)
        async with httpx.AsyncClient(transport=transport, base_url="http://test", timeout=30) as http:
            yield Api(app, http)
    finally:
        stop.set()
        await task
