# Overview

Atliq Enterprise RAG connects to your documents and answers questions grounded in them, with citations. It ships as one
container and a PostgreSQL database, small enough to run on a developer laptop.

## What it does

| Capability | Summary |
|---|---|
| Collections | Named, isolated document sets, each with its own chunking settings. The console calls them *pipelines*. |
| Ingestion | Upload, folder source and crawl source; PDF, DOCX, XLSX, HTML, Markdown and plain text; de-duplication by content hash; background jobs. |
| Chunking | Structure-aware, token-bounded chunks that know their page and section. Spreadsheet rows become row chunks. |
| Embeddings | A local ONNX model (`BAAI/bge-small-en-v1.5`, 384 dimensions). No data leaves the container for indexing. |
| Retrieval | Vector, keyword or hybrid search (reciprocal rank fusion) with exact-match metadata filters. |
| Answers | Retrieval followed by a language model call, with numbered citations. |
| MCP | A `search` tool and a `list_collections` tool over Streamable HTTP. |
| Pipelines in code | Export a collection as a project repository, or customize hosted pipelines from your own code with the Atliq SDK. |
| Observability | OpenTelemetry `retrieval` and `chat` spans, JSON logs and a query log. |

## Where to start

1. Run it: `make up`, then open `http://localhost:8701/ui` and sign in with the account from `.env`.
2. Create a pipeline, drop a few documents in, and open the **Search lab**.
3. Call the API (`/docs` is the reference) or connect an agent through MCP (`/mcp`).

## The pieces

```text
 Developers and agents ---- REST /v1, MCP /mcp ----+
 Administrators -------------- explorer /ui -------+--> atliq-rag (:8701) ---- PostgreSQL 16 with pgvector
                                                   |        |
                    document sources <-------------+        +--> language model (OpenAI-compatible, optional)
                    (uploads, folders, crawled sites)       +--> OTLP collector (optional)
```

The service is the hosting and interface layer around the retrieval engine of the Atliq SDK (`atliq.rag`). The same
engine runs in an exported project, so the results of an export match the hosted collection.

## Documentation

* [Concepts](concepts.md): collections, documents, chunks, metadata, jobs.
* [REST API](api.md): endpoints, errors, pagination.
* [MCP server](mcp.md): the tools and the protocol revisions.
* [Access control](access-control.md): keys, roles, grants and per-user filters.
* [Operations](operations.md): configuration, deployment, observability.
* [Known limitations](known-limitations.md): what the product does not do.
