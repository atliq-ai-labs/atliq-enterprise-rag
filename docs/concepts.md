# Concepts

## Collections and pipelines

The API resource is the **collection**. The console shows the same object as a **pipeline**: its documents and sources,
and its eight stages (sources, parse, chunk, metadata, embed, index, retrieve, answer) with their settings. Both words
name one thing.

A collection fixes two choices when it is created: the **chunk settings** (`chunk_max_tokens`, default 480, and
`chunk_overlap_tokens`, default 64) and the **embedding model**. `chunk_max_tokens + 32` must not exceed the embedding
model's limit of 512 tokens. Changing either later needs a new collection (`409 REINDEX_REQUIRED`). The retrieval and
answer defaults can be edited at any time.

## Documents

A document is one uploaded or synced file. Its identity is the SHA-256 of its bytes:

* Uploading a file that is already in the collection returns `200` with `"duplicate": true`. Nothing is re-indexed.
* Uploading a changed file with the same `external_id` **replaces the document in place**: same `doc_id`, the old chunks
  are deleted and new ones created.
* A document is `processing`, `ready` or `failed` (with an `error`). A failure never stops the other documents.

Supported types are PDF, DOCX, XLSX, HTML, Markdown and plain text. The original of every document is kept so that it
can be re-indexed (`POST .../reindex`) and exported.

## Chunks

Chunks follow the headings of a document: the heading path (`Section > Subsection`) is stored in `section` and is part of
what gets embedded. Consecutive blocks under one heading are packed up to `chunk_max_tokens`, with an overlap when a
section spans several chunks. A table stays whole if it fits, otherwise it is split by rows with its header repeated.
In a spreadsheet the first non-empty row of each sheet is the header and every later row becomes one chunk of its own:
`Header: value; Header: value`, with `sheet` and `row` in the metadata. A chunk's `page` is the page of its first block
(PDF only).

## Metadata

Metadata values are strings or lists of strings (`{"allowed_roles": ["staff", "public"]}`). Numbers and dates are stored
in their string form; any other value is rejected with `422`. Every chunk carries its document's metadata plus the system
keys `doc_id`, `title`, `source` (the document's `external_id`) and `content_type`.

## Sources

A source is a recurring definition of where documents come from:

| Type | Configuration |
|---|---|
| `folder` | `{path, include[], exclude[]}`. The path must be under `/data`. |
| `crawl` | `{base_url, max_pages (200), max_depth (3), same_origin (true), include[]}`. Follows same-origin links, honours `robots.txt`, sends a fixed user agent. |

`metadata_defaults` apply to every document of a source. `metadata_rules` is a list of
`{"path_regex": "...", "set": {"key": "value or $1"}}` evaluated against the item path (the relative path of a file, the
URL path of a crawled page), where `$1` and `$2` are capture groups. A sync skips items whose content hash is unchanged
and, with `delete_missing`, deletes the documents of the source that it did not see.

## Jobs

Ingestion runs in the service process. `INGEST_CONCURRENCY` worker tasks take queued jobs oldest first. A job is `queued`,
`running`, `succeeded` or `failed`, and reports `total`, `processed` and `failed`. Jobs left running by a stopped process
are queued again at the next start.

## Retrieval

`n = max(50, 4 * top_k)` candidates are fetched by each branch:

* **vector**: the nearest chunks by cosine distance;
* **keyword**: `websearch_to_tsquery('english', ...)` over the chunk text and section, ranked by `ts_rank_cd`. Every word
  of the query must appear in a chunk (it is an AND), which is what makes exact identifiers like `HB-4.2` reliable;
* **hybrid**: reciprocal rank fusion, `score = sum(1 / (60 + rank))`, ties broken by the vector score and then by chunk order.

Each result carries its `ranks` in the branches that returned it. There is no reranking stage.

## Filters

`filters` is an object of metadata keys to conditions, all of which must hold:

| Condition | Example | Matches a chunk when |
|---|---|---|
| a string | `{"doc_type": "policy"}` | the field equals the string, or is a list containing it |
| `{"any_of": [...]}` | `{"allowed_roles": {"any_of": ["traveller", "public"]}}` | the field equals one of the strings, or is a list containing at least one |
| `{"in": [...]}` | `{"region": {"in": ["south", "west"]}}` | the same as `any_of` |

Lists hold 1 to 100 strings. Matching is exact and case-sensitive. Any other shape is rejected with `422`. Filters are
applied inside the retrieval query, so excluded chunks never reach ranking or the language model.

## Answers

`POST .../answer` retrieves, then asks the language model to answer using only the numbered excerpts, citing them as
`[1]`. After generation the service keeps only the markers that refer to an excerpt that was sent. With no retrieval
results the model is not called and the answer is `I cannot find this in the indexed documents.`
