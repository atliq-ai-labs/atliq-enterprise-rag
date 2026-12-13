# Atliq Enterprise RAG

Atliq Enterprise RAG connects to your documents and answers questions grounded in them, with citations. It ingests uploads,
mounted folders and crawlable sites; splits and embeds them locally; and serves hybrid (vector plus keyword) retrieval with
metadata filters, cited answers, an MCP server and an explorer UI. It ships as one container and a PostgreSQL database,
small enough to run on a laptop.

It is the hosting and interface layer around the retrieval engine of the [Atliq SDK](https://pypi.org/project/atliq-sdk/):
export a pipeline as a project repository and it runs the same engine with the same results.

## Quickstart (five minutes)

You need Docker with Compose.

```bash
cp .env.example .env
make up                      # PostgreSQL with pgvector, migrations, the service on http://localhost:8701
```

1. **Load the example corpus.** Twelve documents of a fictional company, ingested through a folder source:

   ```bash
   KEY=rag-admin-key-0001 make seed-examples
   ```

2. **Upload a document and query it:**

   ```bash
   curl -X POST http://localhost:8701/v1/collections/handbook/documents \
     -H "Authorization: Bearer rag-admin-key-0001" -F "file=@my-policy.pdf"

   curl -X POST http://localhost:8701/v1/collections/handbook/query \
     -H "Authorization: Bearer rag-admin-key-0001" -H "Content-Type: application/json" \
     -d '{"query": "How many days of annual leave do employees get?", "top_k": 3}'
   ```

3. **Open the explorer** at <http://localhost:8701/ui> (the bare address <http://localhost:8701> redirects there; user
   `admin`, password `admin`; change them in `.env`): browse the
   pipeline, try the Search lab and the Answer lab, or press `Ctrl K`.

The development keys in `config/keys.example.yaml` are `rag-admin-key-0001` (admin), `rag-ingest-key-0002` (editor of
`handbook`) and `rag-viewer-key-0003` (viewer of `handbook` and `policies`). Replace them before you expose the service.
More requests are in [`examples/curl.md`](examples/curl.md) and a Python client in
[`examples/python_client.py`](examples/python_client.py).

```python
from atliq.rag import Client

rag = Client(base_url="http://localhost:8701", api_key="rag-admin-key-0001")
result = await rag.query("handbook", "refund window", top_k=3)
answer = await rag.answer("handbook", "How long is the warranty?")
print(answer.answer, [c.citation for c in answer.citations])
```

## What is in it

| | |
|---|---|
| Ingestion | Upload, folder source, crawl source; PDF, DOCX, XLSX, HTML, Markdown, plain text; de-duplication by content hash; replacement in place by `external_id`; background jobs |
| Retrieval | Vector, keyword or hybrid (reciprocal rank fusion) with exact-match metadata filters, applied inside the SQL |
| Answers | Retrieval plus a language model (any OpenAI-compatible endpoint), numbered citations |
| Access | API keys with roles and per-pipeline grants; per-user access through metadata and the filters of a trusted caller |
| MCP | `search` and `list_collections` over Streamable HTTP (protocol revisions 2026-07-28 and 2025-11-25) |
| Export | A complete project repository: spec, code, tests, Dockerfile, compose file and CI |
| Observability | OpenTelemetry `retrieval` and `chat` spans, JSON logs, a query log |
| Explorer | Server-rendered, keyboard-first, light and dark; `/ui` |

## Configuration

Set these in `.env` (see [`.env.example`](.env.example)); the full table is in [docs/operations.md](docs/operations.md).

| Variable | Default | Purpose |
|---|---|---|
| `DATABASE_URL` | none | SQLAlchemy URL of PostgreSQL with pgvector |
| `API_KEYS_FILE` | `/app/config/keys.yaml` | Key definitions: roles and pipeline grants |
| `CRAWL_ALLOW_HOSTS` | empty | Internal hosts, addresses or CIDR ranges that crawl sources may reach (public hosts need no entry) |
| `UI_USER`, `UI_PASSWORD` | `admin`, `admin` | The explorer account |
| `EMBEDDING_MODEL` | `BAAI/bge-small-en-v1.5` | A 384-dimensional fastembed model; `hash` is an offline stand-in for tests and local development |
| `PARSER` | `light` | `light` or `docling` (Docling is optional and not in the standard image; without it the light parser is used) |
| `LLM_MODE`, `LLM_BASE_URL`, `LLM_API_KEY`, `LLM_MODEL` | `stub`, empty | `stub` answers from the first excerpt; `live` calls an OpenAI-compatible endpoint |
| `OTEL_EXPORTER_OTLP_ENDPOINT` | empty | Enables span export |
| `MAX_UPLOAD_MB`, `INGEST_CONCURRENCY`, `LOG_LEVEL` | `25`, `1`, `info` | Limits and logging |
| `BASE_PATH`, `PLATFORM_URL`, `PLATFORM_LOGIN_URL`, `PLATFORM_SESSION_KEY` | empty | Run inside the Atliq AI platform: a path prefix, the switcher, the shared sign-in (see [docs/operations.md](docs/operations.md#inside-the-platform)) |

## Documentation

* [Overview](docs/overview.md) and [concepts](docs/concepts.md)
* [REST API](docs/api.md): the generated reference is at `/docs`, and the document is committed as [`openapi/openapi.json`](openapi/openapi.json)
* [MCP server](docs/mcp.md)
* [Access control](docs/access-control.md)
* [Operations](docs/operations.md)
* [Known limitations](docs/known-limitations.md)
* [Changelog](CHANGELOG.md) and [contributing](CONTRIBUTING.md)

## Development

```bash
uv sync
make test      # unit, API and integration tests (PostgreSQL with pgvector via Testcontainers or RAG_TEST_DATABASE_URL)
make lint      # ruff and mypy
make openapi   # regenerate openapi/openapi.json
```

See [CONTRIBUTING.md](CONTRIBUTING.md). All rights reserved by Atliq AI; see [LICENSE](LICENSE).
