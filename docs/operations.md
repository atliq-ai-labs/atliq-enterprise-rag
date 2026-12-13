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
| `PARSER` | `light` | `light` or `docling`. Docling reads PDF, DOCX and HTML where the `docling` extra is installed; the standard image does not include it, and then the light parser is used (a warning is logged at start-up and the About page says so). A document Docling cannot read is read by the light parser |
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
| `BASE_PATH` | empty | The path prefix the service is served under behind a gateway that strips it (for example `/rag`). Empty when the service runs on its own |
| `PLATFORM_URL` | empty | The platform home as the browser reaches it (`/` or a full URL). When set, every explorer page gets the product switcher and the pipeline page offers "Use in an agent" |
| `PLATFORM_LOGIN_URL` | empty | The platform sign-in address (for example `/login`). When set, an unauthenticated browser is redirected there with `?next=` instead of to the explorer's own sign-in |
| `PLATFORM_SESSION_KEY` | empty | Base64 key of at least 32 bytes that signs the platform session cookie, shared with the platform and AgentBuilder. Without it the cookie is not accepted |
| `BLOBS_DIR`, `DOCS_DIR`, `SESSION_SECRET` | derived | Where originals are stored, where the product documentation is, and the key that signs UI sessions |

### Inside the platform

Behind the Atliq AI gateway the explorer, the API and the MCP endpoint share one origin with the platform home and
AgentBuilder. The gateway forwards `/rag/...` to this service with the `/rag` prefix removed and `X-Forwarded-Prefix:
/rag` set; the service is told its prefix with `BASE_PATH=/rag` and then puts it in every address it produces: links,
form and htmx targets, redirects and `HX-Location` headers, cookie paths, static assets, the command palette, the
OpenAPI `servers` entry and the API reference. Paths are routed as before, without the prefix, so a call made inside the
network (`http://rag:8701/v1/...`) is unchanged.

Signing in happens once, at the platform. Its `atliq_session` cookie is a compact signed token (HS256, issuer
`atliq-platform`, valid for 12 hours) made with the SDK's `PrincipalSigner`. With `PLATFORM_SESSION_KEY` set, a valid
cookie is accepted in addition to what the service accepted before:

* in the explorer, as the explorer account (an `admin` with every grant), with the signed-in user's name in the menu;
* on `/v1/...` and `/mcp` for calls a browser makes, as an admin key named `platform:<user>` with every grant. The query
  log records that name.

A forged, expired, wrongly signed or other-issuer cookie is ignored, and the request is treated as anonymous. A request
that carries a bearer header is always judged by the bearer key alone; the cookie never rescues a wrong key and never
widens a right one.

A browser sends the cookie on every request to the origin, so a state-changing call (`POST`, `PUT`, `PATCH`, `DELETE`)
authenticated by the cookie must prove it was made by a page of this origin: it carries a custom header such as
`X-Requested-By: <anything>`, or its `Origin` equals the host. An `Origin` of another host is refused (403) even with
the header. Explorer actions keep their own CSRF token as well. Bearer-key calls need none of this.

With `PLATFORM_LOGIN_URL` set, opening an explorer page without a session redirects to
`<PLATFORM_LOGIN_URL>?next=<prefixed path>`, and signing out in the explorer clears the shared cookie. The explorer's
own sign-in page and `UI_USER` account keep working when the platform is not configured.

Without `PLATFORM_URL`, `PLATFORM_LOGIN_URL`, `PLATFORM_SESSION_KEY` and `BASE_PATH` nothing above applies and the
service behaves as it does on its own.

The query log page accepts `?pipeline=<name or id>` and `?q=<text>` in the address (and as fields on the page), so a
link from another product can open the queries of one pipeline.

To try the gateway path on its own, run the service with `BASE_PATH=/rag` behind any proxy that strips the prefix:

```nginx
location /rag/ {
    proxy_pass http://127.0.0.1:8701/;          # the trailing slash removes /rag
    proxy_set_header Host $http_host;
    proxy_set_header X-Forwarded-Prefix /rag;
    proxy_buffering off;                          # keeps the server-sent streams flowing
    client_max_body_size 100m;
}
```

The build argument `BAKE_MODEL` (default `true`) controls whether the image downloads the embedding model weights at
build time. A development image that always runs with `EMBEDDING_MODEL=hash` can use `--build-arg BAKE_MODEL=false`.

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
