# Operations

## Running it

```bash
cp .env.example .env
make up            # docker compose up -d --build: PostgreSQL with pgvector, the service, migrations
make logs
make seed-examples # a collection `handbook` with the example corpus, and three sample queries
make down
```

The container runs `alembic upgrade head` before it starts Uvicorn. The service listens on `8701`, the database on `5433`
of the host. The compose file keeps both within memory limits (768 MB and 512 MB).

For local development without Docker for the service itself:

```bash
uv sync
export DATABASE_URL=postgresql+psycopg://rag:rag@localhost:5433/rag
export EMBEDDING_MODEL=hash          # the offline stand-in: no model download
export API_KEYS_FILE=config/keys.example.yaml DATA_DIR=./examples BLOBS_DIR=./.data/blobs
uv run alembic upgrade head
uv run python -m atliq_rag.main --host 127.0.0.1 --port 8701
```

On Windows psycopg's async mode needs the selector event loop; `python -m atliq_rag.main` and the tests set it.

## Configuration

| Variable | Default | Purpose |
|---|---|---|
| `DATABASE_URL` | none | SQLAlchemy URL of PostgreSQL with the `vector` extension |
| `API_KEYS_FILE` | `/app/config/keys.yaml` | Key definitions |
| `API_KEYS` | empty | Development keys: `name:key,name:key`, each an admin key with every grant |
| `UI_USER`, `UI_PASSWORD` | `admin`, `admin` | The explorer account |
| `EMBEDDING_MODEL` | `BAAI/bge-small-en-v1.5` | A 384-dimensional fastembed model. `hash` is an offline stand-in for tests and local development |
| `PARSER` | `light` | `light` or `docling` (the `docling` extra) |
| `MAX_UPLOAD_MB` | `25` | Upload limit |
| `EXPORT_MAX_DOCUMENT_MB` | `100` | Size cap for exports that include documents |
| `CRAWL_ALLOW_HOSTS` | empty | Hosts, addresses or CIDR ranges that crawl sources may reach although they are not public |
| `INGEST_CONCURRENCY` | `1` | Concurrent ingestion tasks |
| `LLM_MODE` | `stub` | `stub` (a deterministic answer from the first excerpt) or `live` |
| `LLM_BASE_URL`, `LLM_API_KEY`, `LLM_MODEL` | empty, empty, `default` | An OpenAI-compatible `/chat/completions` endpoint |
| `OTEL_EXPORTER_OTLP_ENDPOINT` | empty | Enables span export over OTLP/HTTP |
| `OTEL_CAPTURE_CONTENT` | `false` | Record query text and excerpts in spans |
| `LOG_LEVEL` | `info` | Log level |
| `DATA_DIR` | `/data` | Folder sources must lie under it; originals are kept in `<DATA_DIR>/blobs` |
| `BLOBS_DIR`, `DOCS_DIR`, `SESSION_SECRET` | derived | Where originals are stored, where the product documentation is, and the key that signs UI sessions |

### Embedding models

The default model is fastembed's `BAAI/bge-small-en-v1.5`; its weights are baked into the image at build time. A
collection remembers the model it was indexed with, and the service refuses to query or ingest into it under another
(`409 EMBEDDING_MODEL_MISMATCH`). `EMBEDDING_MODEL=hash` selects the SDK's offline hash embedder (384 dimensions). It
needs no download and gives repeatable results, but it only matches shared words: use it for tests and local runs, not
for judging semantic quality. To switch a deployment, create a new collection under the new setting and ingest again.

### Language model

With `LLM_MODE=live` the answer call goes to `${LLM_BASE_URL}/chat/completions` with `LLM_API_KEY` and the model
`LLM_MODEL` (or the request's `model`). Errors from the endpoint are `502 LLM_UNAVAILABLE`. The key is never logged,
exported or shown in the console.

## Data

Everything lives in PostgreSQL (`collections`, `sources`, `documents`, `chunks`, `ingest_jobs`, `query_log`) plus the
originals in `<DATA_DIR>/blobs/<doc_id>`: back up both. The embedding dimension, 384, is fixed in version 1.

## Observability

* **Logs** are JSON, one object per line on stdout. Request lines carry `ts, level, request_id, method, path, status,
  duration_ms, key_name`.
* **Health**: `GET /health` returns `{"status":"ok","version":"1.0.0"}` after a database check.
* **Traces**: with `OTEL_EXPORTER_OTLP_ENDPOINT` set the service exports `retrieval {collection}` spans
  (`gen_ai.operation.name`, `gen_ai.data_source.id`, `gen_ai.retrieval.top_k`) with child spans `embed` and `db.query`, and
  `chat {model}` for the language model call. Incoming `traceparent` headers (and the `_meta` of MCP calls) are honoured.
  Query text and excerpts are recorded only with `OTEL_CAPTURE_CONTENT=true`. The OpenTelemetry GenAI conventions are
  still in development.
* **Query log**: every query, answer and MCP call writes a row (`GET /v1/queries`, the Queries page).

## Export

`POST /v1/collections/{c}/export` renders a project repository with the SDK's renderer: `spec/pipeline.yaml`, the code,
tests, a Dockerfile, a compose file, a Makefile and CI. With `include_documents` the stored originals are written under
`data/` (documents of a source in `data/<source>/`, uploads in `data/uploads/`). A folder source is exported as a folder
source over its files; a crawl source is always exported as a crawl source with its configuration (credentials are
never part of it), and with documents its crawled files are added as a `<name>-snapshot` folder source so the project
also runs offline. Ingesting that project and querying it returns the same ranked
chunks as the hosted collection. Metadata supplied per upload that a path rule cannot express (for example lists) is not
part of the export. API keys and the model endpoint's key are never exported.

## Security notes

* Put the service behind TLS. The UI session cookie is `HttpOnly` and `SameSite=Lax`, and is marked `Secure` over HTTPS.
* A crawl source fetches URLs for an editor, so the service refuses loopback, private, link-local and other non-public
  addresses (cloud metadata endpoints included), names that resolve to them, URLs with embedded credentials, and
  redirects to another origin while `same_origin` is on. List internal hosts that a crawl must reach, as host names,
  addresses or CIDR ranges, in `CRAWL_ALLOW_HOSTS` (for example `sample-site`). Restrict network egress as well:
  the check happens before each request, not at the socket.
* A folder source skips files reached through links whose target lies outside the source's folder.
* The Swagger UI at `/docs` loads its assets from a public CDN; the explorer itself uses only vendored files.
