# REST API

The base path is `/v1`. The generated reference is served at `/docs` (Swagger UI) and `/openapi.json`, and the same
document is committed as `openapi/openapi.json`. Everything is JSON unless stated.

## Authentication

Send `Authorization: Bearer <api key>`. `/health` is the only unauthenticated API path. See
[Access control](access-control.md) for roles and pipeline grants.

## Errors

```json
{ "error": { "code": "COLLECTION_NOT_FOUND", "message": "No collection 'col_01H...'", "request_id": "req_01H..." } }
```

The status follows the error (400, 401, 403, 404, 409, 413, 415, 422, 502, 503) and codes are upper snake case. A
validation failure is `422` with `VALIDATION_ERROR` and `details: [{field, message}]`; a refusal by role is `403
FORBIDDEN` with `details: {required_role}`. Every response carries `X-Request-Id`.

## Pagination

List endpoints take `limit` (default 50, at most 200) and `cursor`, and return `{ "data": [...], "next_cursor": "..." | null }`.

## Identifiers and time

Identifiers are prefixed ULIDs: `col_`, `doc_`, `chk_`, `src_`, `job_`. Timestamps are UTC ISO-8601 with `Z`.
A collection path segment accepts the collection's id or its name.

## Endpoints

| Method and path | Purpose |
|---|---|
| `GET /health`, `GET /v1/version` | Health (checks the database) and the version, embedding model and parser |
| `GET /v1/me` | The calling key's name, role and grants |
| `GET /v1/keys`, `POST /v1/keys/reload` | List key definitions without secrets; reload the key file |
| `POST /v1/collections` | Create `{name, description?, chunk_max_tokens?, chunk_overlap_tokens?, settings?}` |
| `GET /v1/collections`, `GET /v1/collections/{c}`, `DELETE /v1/collections/{c}` | List, get (with `documents` and `chunks` counts), delete with all content |
| `PATCH /v1/collections/{c}` | Update `description` and `settings` |
| `POST /v1/collections/{c}/export` | A project zip (`include_documents`, `include_queries`) |
| `POST /v1/collections/{c}/documents` | Upload (multipart: `file`, `metadata` as a JSON string, `title`, `external_id`) |
| `GET /v1/collections/{c}/documents` | List (`status`, `source_id`, `filter.<key>=<value>`) |
| `GET`, `DELETE /v1/collections/{c}/documents/{d}` | Get, delete |
| `GET /v1/collections/{c}/documents/{d}/chunks` | The document's chunks in order |
| `POST /v1/collections/{c}/documents/{d}/reindex` | Re-chunk and re-embed the stored file; returns a job |
| `POST /v1/collections/{c}/sources` | Create `{type, name, config, metadata_rules?, metadata_defaults?, delete_missing?}` |
| `GET /v1/collections/{c}/sources`, `DELETE .../{s}` | List, delete |
| `POST /v1/collections/{c}/sources/{s}/sync` | Enqueue a sync; returns a job |
| `GET /v1/jobs/{id}`, `GET /v1/jobs` | A job; the list (`collection_id`, `status`, `kind`) |
| `POST /v1/collections/{c}/query` | Retrieval |
| `POST /v1/collections/{c}/answer` | A cited answer |
| `GET /v1/queries` | The query log (admin with the grant `*`) |
| `POST /mcp` | MCP over Streamable HTTP (see [MCP server](mcp.md)) |

## Upload

```bash
curl -X POST http://localhost:8701/v1/collections/handbook/documents \
  -H "Authorization: Bearer $KEY" \
  -F "file=@policy.pdf" \
  -F 'metadata={"allowed_roles": ["staff", "public"], "doc_type": "policy"}' \
  -F "external_id=policies/policy.pdf"
```

A new file answers `202` with `{document, job, duplicate: false}`. An identical file answers `200` with the existing
document and `"duplicate": true`. A file over `MAX_UPLOAD_MB` is `413`, an unsupported type `415`.

## Query

```json
{ "query": "refund window for annual plans", "mode": "hybrid", "top_k": 8,
  "filters": {"allowed_roles": {"any_of": ["traveller", "public"]}}, "include_text": true }
```

`mode` is `hybrid` (default), `vector` or `keyword`; `top_k` is 1 to 50 (default 8). The collection's retrieval settings
apply to what you leave out. The response is `{query, mode, results, took_ms}`; each result has `chunk_id`,
`document_id`, `title`, `page`, `section`, `text`, `score`, `ranks`, `metadata` and `citation` (`<document_id>#<page>`
for paged documents, `<document_id>` otherwise).

## Answer

`{question, top_k?, mode?, filters?, model?, instructions?}` returns `{answer, citations, retrieved, model, usage, took_ms}`.
`citations` holds `{marker: "[1]", chunk_id, document_id, title, page, citation}` for the markers that name an excerpt that
was sent. A failing language model endpoint is `502 LLM_UNAVAILABLE`.

## Limitations

See [Known limitations](known-limitations.md): filters are equality and any-of only, there is no reranking stage, and no
end-user authentication.
