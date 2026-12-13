"""Export a collection as a project repository (10.2).

The service builds the pipeline spec document from the collection (chunker, embedder, index, retriever, answer
defaults, metadata rules and sources) and renders the project with the SDK's ``render_pipeline_project``. The
project runs the same engine with the same settings, so ingesting its ``data/`` folder and querying it returns
the same ranked chunks as the hosted collection. API keys and the model endpoint's key are never exported.
"""

from __future__ import annotations

import re
from dataclasses import dataclass, field
from pathlib import PurePosixPath
from typing import Any

from atliq.errors import ConfigurationError
from atliq.export import ProjectFiles, render_pipeline_project
from sqlalchemy import select

from atliq_rag.core.collection_settings import merge_settings
from atliq_rag.core.errors import ApiError, ValidationFailed
from atliq_rag.db import repositories as repo
from atliq_rag.db.models import CollectionRow, DocumentRow, SourceRow
from atliq_rag.ingest.embedder import embedder_spec
from atliq_rag.ingest.parsers import DOCX, HTML, MARKDOWN, PDF, PLAIN, XLSX
from atliq_rag.ingest.sources import redact_config
from atliq_rag.state import AppState

__all__ = ["ExportArchive", "build_export", "build_spec", "preview_export"]

MAX_QUERIES = 20
_EXTENSION = {PDF: ".pdf", DOCX: ".docx", XLSX: ".xlsx", HTML: ".html", MARKDOWN: ".md", PLAIN: ".txt"}
_UNSAFE = re.compile(r"[^A-Za-z0-9._ \-/]+")


class ExportTooLarge(ApiError):
    status = 413
    code = "EXPORT_TOO_LARGE"


@dataclass
class ExportArchive:
    files: ProjectFiles
    spec: dict[str, Any]
    document_count: int = 0
    document_bytes: int = 0
    paths: dict[str, str] = field(default_factory=dict)
    document_sizes: dict[str, int] = field(default_factory=dict)

    @property
    def zip_bytes(self) -> bytes:
        return self.files.to_zip_bytes()


def _safe_path(value: str) -> str:
    """A relative path inside ``data/``: no traversal, no odd characters."""
    parts = [p for p in PurePosixPath(value.replace("\\", "/")).parts if p not in ("/", "", ".", "..")]
    cleaned = "/".join(_UNSAFE.sub("_", p).strip() or "_" for p in parts)
    return cleaned or "document"


def _document_paths(documents: list[DocumentRow], sources: dict[str, SourceRow]) -> dict[str, str]:
    """``{document id: path under data/}``: documents of a source sit in ``data/<source>/<relative path>`` (the
    path the source's metadata rules were evaluated against), the others in ``data/uploads/``."""
    taken: set[str] = set()
    out: dict[str, str] = {}
    for doc in sorted(documents, key=lambda d: d.id):
        source = sources.get(doc.source_id) if doc.source_id else None
        base = _safe_path(doc.external_id) if doc.external_id else _safe_path(doc.title).replace(" ", "-")
        if "." not in PurePosixPath(base).name:
            base += _EXTENSION.get(doc.content_type, "")
        path = f"{source.name}/{base}" if source else f"uploads/{base}"
        candidate, n = path, 1
        while candidate.lower() in taken:
            n += 1
            stem = PurePosixPath(path)
            candidate = str(stem.with_name(f"{stem.stem}-{n}{stem.suffix}"))
        taken.add(candidate.lower())
        out[doc.id] = candidate
    return out


def build_spec(
    row: CollectionRow, sources: list[SourceRow], *, parser: str, include_documents: bool, has_uploads: bool
) -> dict[str, Any]:
    """The pipeline spec document of a collection."""
    settings = merge_settings(row.settings, None)
    retrieval = settings["retrieval"]
    spec_sources: list[dict[str, Any]] = []
    rules: list[dict[str, Any]] = []
    for source in sources:
        entry: dict[str, Any] = {"name": source.name, "metadata_defaults": dict(source.metadata_defaults)}
        if source.delete_missing:
            entry["delete_missing"] = True
        if source.type == "crawl":
            # a crawl source is exported as a crawl with its config (never with credentials)
            entry["type"], entry["config"] = "crawl", redact_config("crawl", source.config)
            spec_sources.append(entry)
            if include_documents:
                # the crawled files travel with the project as a folder snapshot next to the live source
                spec_sources.append(
                    {
                        "type": "folder",
                        "name": f"{source.name}-snapshot",
                        "config": {"path": f"./data/{source.name}", "include": ["*"], "exclude": []},
                        "metadata_defaults": dict(source.metadata_defaults),
                    }
                )
        else:
            # folder documents are exported to data/<source>/; the project reads them from there
            entry["type"] = "folder"
            entry["config"] = {
                "path": f"./data/{source.name}",
                "include": list(source.config.get("include") or ["*"]),
                "exclude": list(source.config.get("exclude") or []),
            }
            spec_sources.append(entry)
        rules.extend(dict(r) for r in source.metadata_rules)
    if include_documents and has_uploads:
        spec_sources.append(
            {
                "type": "folder",
                "name": "uploads",
                "config": {"path": "./data/uploads"},
                "metadata_defaults": {},
            }
        )
    if not spec_sources:
        spec_sources.append(
            {
                "type": "folder",
                "name": "data",
                "config": {"path": "./data", "exclude": ["README.md"]},
                "metadata_defaults": {},
            }
        )
    body: dict[str, Any] = {
        "chunker": {
            "type": "structure",
            "max_tokens": row.chunk_max_tokens,
            "overlap": row.chunk_overlap_tokens,
        },
        "embedder": embedder_spec(row.embedding_model),
        "index": {"type": "pgvector", "collection": row.name},
        "retriever": {
            "type": "hybrid",
            "mode": retrieval["mode"],
            "top_k": retrieval["top_k"],
            "fusion": {"type": "rrf", "k": 60},
        },
        "rerank": {"type": "none"},
        "answer": {
            "model": "default",
            "instructions": settings["answer"]["instructions"],
            "citations": "numbered",
        },
        "metadata_rules": rules,
        "sources": spec_sources,
    }
    if parser == "docling":
        body["parser"] = {"type": "docling"}
    return {
        "apiVersion": "atliq.rag/v1",
        "kind": "Pipeline",
        "metadata": {"name": row.name, "description": row.description or ""},
        "spec": body,
    }


async def _load(
    state: AppState, row: CollectionRow, with_queries: bool
) -> tuple[list[SourceRow], list[DocumentRow], list[str]]:
    async with state.db.session() as session:
        sources = list(
            (
                await session.execute(
                    select(SourceRow).where(SourceRow.collection_id == row.id).order_by(SourceRow.name)
                )
            ).scalars()
        )
        documents = list(
            (
                await session.execute(
                    select(DocumentRow)
                    .where(DocumentRow.collection_id == row.id, DocumentRow.status == "ready")
                    .order_by(DocumentRow.id)
                )
            ).scalars()
        )
        queries = await repo.recent_query_texts(session, row.id, MAX_QUERIES) if with_queries else []
    return sources, documents, queries


async def _build(
    state: AppState,
    row: CollectionRow,
    *,
    include_documents: bool,
    include_queries: bool,
    read_documents: bool,
) -> ExportArchive:
    sources, documents, queries = await _load(state, row, include_queries)
    by_id = {s.id: s for s in sources}
    total = sum(d.bytes for d in documents) if include_documents else 0
    if include_documents and total > state.settings.export_max_document_bytes:
        raise ExportTooLarge(
            f"The documents of '{row.name}' add up to {total // (1024 * 1024)} MB, over the export limit of "
            f"{state.settings.export_max_document_mb} MB. Export without documents, or raise EXPORT_MAX_DOCUMENT_MB.",
            details={"bytes": total, "limit_bytes": state.settings.export_max_document_bytes},
        )
    paths = _document_paths(documents, by_id) if include_documents else {}
    has_uploads = any(d.source_id is None or d.source_id not in by_id for d in documents)
    spec = build_spec(
        row,
        sources,
        parser=state.settings.effective_parser,
        include_documents=include_documents,
        has_uploads=has_uploads,
    )
    stored: dict[str, bytes | str] = {}
    sizes: dict[str, int] = {}
    if include_documents:
        for doc in documents:
            data = await state.blobs.read(doc.id) if read_documents else b""
            if data is None:
                continue  # the original is gone: the project is exported without it
            stored[paths[doc.id]] = data
            sizes[paths[doc.id]] = doc.bytes
    settings: dict[str, Any] = {"documents": stored}
    if include_queries:
        settings["queries"] = queries
    try:
        files = render_pipeline_project(spec, settings)
    except ConfigurationError as exc:
        raise ValidationFailed(f"The collection cannot be exported: {exc}") from exc
    return ExportArchive(
        files, spec, document_count=len(stored), document_bytes=total, paths=paths, document_sizes=sizes
    )


async def build_export(
    state: AppState, row: CollectionRow, *, include_documents: bool = False, include_queries: bool = False
) -> ExportArchive:
    """The project for ``row``. Raises 413 ``EXPORT_TOO_LARGE`` when the documents exceed ``EXPORT_MAX_DOCUMENT_MB``."""
    return await _build(
        state, row, include_documents=include_documents, include_queries=include_queries, read_documents=True
    )


async def preview_export(
    state: AppState, row: CollectionRow, *, include_documents: bool = False, include_queries: bool = False
) -> list[tuple[str, int]]:
    """The files an export would contain, with sizes (documents are listed by their stored size)."""
    archive = await _build(
        state, row, include_documents=include_documents, include_queries=include_queries, read_documents=False
    )
    stored = {PurePosixPath("data", path).as_posix(): size for path, size in archive.document_sizes.items()}
    return [(path, stored.get(path, len(archive.files[path]))) for path in archive.files.paths()]
