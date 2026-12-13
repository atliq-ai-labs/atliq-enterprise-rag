# Changelog

All notable changes are listed here. The project follows [semantic versioning](https://semver.org).

## Unreleased

### Added

- Platform mode, switched on by configuration (`BASE_PATH`, `PLATFORM_URL`, `PLATFORM_LOGIN_URL`,
  `PLATFORM_SESSION_KEY`; all empty by default, and then nothing changes):
  - every address the service emits honours a base path, so the explorer, the API, the API reference and the MCP
    endpoint work behind a gateway that serves them under a prefix such as `/rag`;
  - the platform's shared sign-in cookie is accepted for the explorer, `/v1` and `/mcp`, with a custom-header or
    same-origin rule for state-changing calls made with it, and unauthenticated browsers are sent to the platform
    sign-in;
  - a product switcher in the top bar of every explorer page, a "Use in an agent" button on the pipeline page, and
    the platform's products in the command palette.
- The Queries page filters by `pipeline` and `q` (text contained in the query), also from the address.
- `BAKE_MODEL` build argument of the image (default `true`) to skip downloading the embedding model for development.

### Changed

- `GET /` redirects to the explorer (`/ui`) instead of answering with a JSON 404. The API paths are unchanged.
- `PARSER=docling` takes effect only where the `docling` package is installed; otherwise the light parser is used, with
  a start-up warning and a note on the About page, instead of every upload failing with an install hint. With Docling
  enabled, only PDF, DOCX and HTML go to it (Markdown, text and spreadsheets stay with the light parser), and a
  document Docling cannot read is read by the light parser. `/v1/version` and exports report the parser in use.
- A failure that would tell the reader to install a package is shown as a plain sentence; the detail stays in the log.

### Security

- Crawl sources refuse loopback, private, link-local and other non-public addresses, internal host names, credentials in
  the URL and redirects to another origin; `CRAWL_ALLOW_HOSTS` lists the internal hosts an operator allows. The check
  runs at creation and again before each request of a sync.
- Folder sources skip files that links or junctions lead out of the source's folder.
- Two API keys cannot share a secret, and unknown fields in a key entry are rejected, at start-up and on reload.
- A model endpoint's error text is logged, not returned to the caller.

### Fixed

- Malformed JSON without a valid key answers 401 before 422. NUL characters in request text answer 422.
- Parallel uploads with the same `external_id` replace the document one after the other instead of failing.
- Reserved metadata keys (`doc_id`, `title`, `source`, `content_type`) are rejected on upload and in source rules.
- Crawl sources are exported as crawl sources (with `include_documents` the crawled files are added as a snapshot
  folder source) and never with credentials. `/redoc` is gone; `GET /v1/queries` has one tag.
- Explorer: folder sources can be created, the pipeline page follows ingestion without a reload, drawers trap focus and
  return it, the source dialog scrolls, documentation links work, long text wraps, the Retrieve help follows the chosen
  mode, server errors use the error page, and the Sync button updates the address.

## 1.0.0 - 2025-11-18

The first stable release.

### Added

- **Answers.** `POST /v1/collections/{c}/answer` retrieves excerpts and asks a language model to answer from them with
  numbered citations. Markers that refer to no excerpt are dropped from `citations`; with no results the model is not
  called. A deterministic `stub` mode serves tests and offline use.
- **Roles and pipeline grants.** API keys live in a key file with a role (`viewer`, `editor`, `admin`) and a list of
  pipeline grants. Hashed keys, atomic reload, and `GET /v1/me`, `GET /v1/keys`, `POST /v1/keys/reload`.
- **Export to code.** `POST /v1/collections/{c}/export` renders a project repository that runs the same engine and returns
  the same ranked chunks as the hosted collection.
- **Explorer UI** with the search and answer labs, a stage strip with the equivalent SDK code, live ingestion progress,
  a command palette and light and dark themes.
- Query log (`GET /v1/queries`), OpenTelemetry `retrieval` and `chat` spans, JSON logs.
- Documentation, `docs/known-limitations.md` and an OpenAPI document that covers every endpoint.

### Changed

- Filters accept `any_of` and `in` conditions besides plain strings, and match list-valued metadata.
- Retrieval runs on the Atliq SDK engine; the service keeps HTTP, jobs, persistence, authentication and the UI.

## 0.9.0 - 2025-10-21

### Added

- XLSX support: every row after the header of a sheet becomes a row chunk, with the sheet and row in the metadata.
- The `docling` extra for layout- and table-aware parsing.

### Fixed

- A document that failed to parse no longer stops the rest of its ingestion job.

## 0.8.0 - 2025-09-23

### Added

- MCP server: `POST /mcp` over Streamable HTTP with the `search` and `list_collections` tools.
- Trace context from the `traceparent` header continues the caller's trace.

## 0.6.0 - 2025-08-12

### Added

- Crawl source: follows same-origin links, honours `robots.txt`, applies metadata rules to URL paths.
- `delete_missing` on sources, and skipping of unchanged content.

## 0.4.0 - 2025-06-24

### Added

- Folder source with include and exclude patterns, metadata defaults and path rules.
- Background ingestion jobs with progress, and re-queueing of interrupted jobs at start-up.
- Replacement in place: a changed file with the same `external_id` keeps its document id.

## 0.2.0 - 2025-04-29

### Added

- Metadata filters applied inside the retrieval query.
- Reciprocal rank fusion of vector and keyword results in hybrid mode.

## 0.1.0 - 2025-03-18

### Added

- Initial release: collections, document upload with de-duplication by content hash, structure-aware chunking, local
  embeddings, and hybrid search over PostgreSQL with pgvector.
