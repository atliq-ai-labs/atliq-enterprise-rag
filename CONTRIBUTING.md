# Contributing

Thank you for helping to improve Atliq Enterprise RAG. This page explains how to build, test and release it.

## Setup

You need Python 3.12, [uv](https://docs.astral.sh/uv/) and Docker (for PostgreSQL with pgvector).

```bash
uv sync                      # installs the locked dependencies; the Atliq SDK comes from wheels/
docker run -d --name atliq-rag-dev -e POSTGRES_USER=rag -e POSTGRES_PASSWORD=rag -e POSTGRES_DB=rag \
  -p 55433:5432 pgvector/pgvector:pg16
export DATABASE_URL=postgresql+psycopg://rag:rag@localhost:55433/rag EMBEDDING_MODEL=hash
export API_KEYS_FILE=config/keys.example.yaml DATA_DIR=./examples BLOBS_DIR=./.data/blobs
uv run alembic upgrade head
make dev                     # http://127.0.0.1:8701/ui (admin / admin)
```

`EMBEDDING_MODEL=hash` is the offline embedder used by the tests and local development: nothing is downloaded. Use the
default model (`BAAI/bge-small-en-v1.5`) when you evaluate semantic quality.

## Tests

```bash
export RAG_TEST_DATABASE_URL=postgresql://rag:rag@localhost:55433/postgres   # optional
make test
```

* `tests/unit`: filters, chunk settings, fusion, keys, settings, the stub model, the export spec. No database.
* `tests/api`: the HTTP API against real PostgreSQL, with responses checked against the OpenAPI document, MCP over
  Streamable HTTP, the SDK client, spans and logs, and the explorer UI.
* `tests/integration`: ingestion of the example corpus, retrieval quality, the export round trip.

Tests that need PostgreSQL use `RAG_TEST_DATABASE_URL` (a server with pgvector; each session creates a database of its own)
or start a `pgvector/pgvector:pg16` container with Testcontainers. They skip when neither is available.

## Checks

```bash
make lint                    # ruff check, ruff format --check, mypy (strict)
make openapi                 # regenerates openapi/openapi.json: commit it when the API changes
```

CI runs the same checks, the tests, and builds the image for `linux/amd64` and `linux/arm64`.

## Changing the schema

Add an Alembic revision under `migrations/versions/`. The service and the SDK engine share the `collections`, `sources`,
`documents` and `chunks` tables, so changes to them go through the engine's layout first.

## The explorer's design kit

The explorer uses the CSS-only distribution of the Atliq design system. It is vendored in `vendor/atliq-ui-css/` and copied
to `src/atliq_rag/ui/static/atliq-ui/`; `make ui-assets` refreshes both from a sibling checkout. The interface is strictly
black and white: status is text plus a glyph, never a colour.

## Releasing

1. Update `CHANGELOG.md` and the version in `pyproject.toml` and `src/atliq_rag/__init__.py`.
2. `make lint test openapi`, then commit.
3. Tag `vX.Y.Z`. CI builds and publishes the multi-architecture image.

## Style

Python 3.12, type hints everywhere (`mypy --strict`), `ruff` for formatting and linting, JSON logs only, and a test for every
behaviour. Keep the repository free of anything that is not about the product.
