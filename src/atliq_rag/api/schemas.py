"""Request and response models of the REST API. Timestamps are UTC, ISO-8601 with ``Z``."""

from __future__ import annotations

from datetime import UTC, datetime
from typing import Any, Literal

from pydantic import BaseModel, ConfigDict, Field, model_validator

from atliq_rag.core.errors import plain_error
from atliq_rag.core.text import contains_nul
from atliq_rag.db.models import ChunkRow, CollectionRow, DocumentRow, IngestJobRow, QueryLogRow, SourceRow
from atliq_rag.ingest.sources import redact_config

__all__ = [
    "AnswerRequest",
    "AnswerResponse",
    "ChunkOut",
    "CollectionCreate",
    "CollectionOut",
    "CollectionPatch",
    "DocumentOut",
    "ErrorBody",
    "ErrorResponse",
    "Health",
    "JobOut",
    "KeyInfo",
    "KeyList",
    "KeysReloaded",
    "QueryLogEntry",
    "QueryRequest",
    "QueryResponse",
    "SourceCreate",
    "SourceOut",
    "UploadResult",
    "VersionInfo",
    "iso",
]

Mode = Literal["hybrid", "vector", "keyword"]


def iso(value: datetime | None) -> str | None:
    """``2026-01-31T09:15:02.123Z``."""
    if value is None:
        return None
    return value.astimezone(UTC).strftime("%Y-%m-%dT%H:%M:%S.%f")[:-3] + "Z"


def iso_required(value: datetime) -> str:
    return iso(value) or ""


class _In(BaseModel):
    """A request body. Strings may not hold NUL (U+0000): the database cannot store it, so it is a 422."""

    @model_validator(mode="before")
    @classmethod
    def _no_nul(cls, data: Any) -> Any:
        if contains_nul(data):
            raise ValueError("the NUL character (U+0000) is not allowed")
        return data


class _Out(BaseModel):
    model_config = ConfigDict(extra="forbid")


# ---------------------------------------------------------------------------------------------- errors


class ErrorBody(_Out):
    code: str = Field(examples=["COLLECTION_NOT_FOUND"])
    message: str
    request_id: str
    details: Any | None = None


class ErrorResponse(_Out):
    error: ErrorBody


# ---------------------------------------------------------------------------------------------- system


class Health(_Out):
    status: Literal["ok"]
    version: str


class VersionInfo(_Out):
    version: str
    embedding_model: str
    parser: str


class KeyInfo(_Out):
    name: str
    role: Literal["viewer", "editor", "admin"]
    pipelines: list[str]


class KeyList(_Out):
    data: list[KeyInfo]


class KeysReloaded(_Out):
    reloaded: bool
    keys: int


# ---------------------------------------------------------------------------------------------- collections


class CollectionCreate(_In):
    model_config = ConfigDict(extra="forbid")

    name: str = Field(
        min_length=1,
        max_length=64,
        description="Unique name: letters, digits, `_` and `-`, at most 40 characters.",
    )
    description: str | None = Field(default=None, max_length=1000)
    chunk_max_tokens: int | None = Field(
        default=None, ge=8, description="Default 480; `chunk_max_tokens + 32` must not exceed 512."
    )
    chunk_overlap_tokens: int | None = Field(
        default=None, ge=0, description="Default 64; smaller than the chunk size."
    )
    settings: dict[str, Any] | None = Field(
        default=None,
        description='Retrieval and answer defaults: `{"retrieval": {"mode", "top_k"}, "answer": {"model", "instructions"}}`.',
    )


class CollectionPatch(_In):
    """Only `description` and `settings` can change. Chunk settings and the embedding model are fixed at creation
    (409 `REINDEX_REQUIRED`)."""

    model_config = ConfigDict(extra="allow")

    description: str | None = Field(default=None, max_length=1000)
    settings: dict[str, Any] | None = None


class CollectionOut(_Out):
    id: str
    name: str
    description: str | None
    embedding_model: str
    embedding_dim: int
    chunk_max_tokens: int
    chunk_overlap_tokens: int
    settings: dict[str, Any]
    documents: int
    chunks: int
    created_at: str

    @classmethod
    def of(cls, row: CollectionRow, documents: int, chunks: int) -> CollectionOut:
        return cls(
            id=row.id,
            name=row.name,
            description=row.description,
            embedding_model=row.embedding_model,
            embedding_dim=row.embedding_dim,
            chunk_max_tokens=row.chunk_max_tokens,
            chunk_overlap_tokens=row.chunk_overlap_tokens,
            settings=dict(row.settings),
            documents=documents,
            chunks=chunks,
            created_at=iso_required(row.created_at),
        )


# ---------------------------------------------------------------------------------------------- documents and jobs


class DocumentOut(_Out):
    id: str
    collection_id: str
    source_id: str | None
    external_id: str | None
    title: str
    content_type: str
    content_hash: str
    bytes: int
    page_count: int | None
    metadata: dict[str, Any]
    status: Literal["processing", "ready", "failed"]
    error: str | None
    created_at: str
    updated_at: str

    @classmethod
    def of(cls, row: DocumentRow) -> DocumentOut:
        return cls(
            id=row.id,
            collection_id=row.collection_id,
            source_id=row.source_id,
            external_id=row.external_id,
            title=row.title,
            content_type=row.content_type,
            content_hash=row.content_hash,
            bytes=row.bytes,
            page_count=row.page_count,
            metadata=dict(row.metadata_),
            status=row.status,
            error=plain_error(row.error),
            created_at=iso_required(row.created_at),
            updated_at=iso_required(row.updated_at),
        )


class ChunkOut(_Out):
    id: str
    collection_id: str
    document_id: str
    ord: int
    text: str
    token_count: int
    page: int | None
    section: str | None
    metadata: dict[str, Any]

    @classmethod
    def of(cls, row: ChunkRow) -> ChunkOut:
        return cls(
            id=row.id,
            collection_id=row.collection_id,
            document_id=row.document_id,
            ord=row.ord,
            text=row.text,
            token_count=row.token_count,
            page=row.page,
            section=row.section,
            metadata=dict(row.metadata_),
        )


class JobOut(_Out):
    id: str
    collection_id: str
    kind: Literal["document", "source_sync", "reindex"]
    source_id: str | None
    document_id: str | None
    status: Literal["queued", "running", "succeeded", "failed"]
    created_by: str | None
    total: int | None
    processed: int
    failed: int
    error: str | None
    created_at: str
    started_at: str | None
    finished_at: str | None

    @classmethod
    def of(cls, row: IngestJobRow) -> JobOut:
        return cls(
            id=row.id,
            collection_id=row.collection_id,
            kind=row.kind,
            source_id=row.source_id,
            document_id=row.document_id,
            status=row.status,
            created_by=row.created_by,
            total=row.total,
            processed=row.processed,
            failed=row.failed,
            error=plain_error(row.error),
            created_at=iso_required(row.created_at),
            started_at=iso(row.started_at),
            finished_at=iso(row.finished_at),
        )


class UploadResult(_Out):
    document: DocumentOut
    job: JobOut | None = Field(description="The ingestion job; null when the file was a duplicate.")
    duplicate: bool


# ---------------------------------------------------------------------------------------------- sources


class SourceCreate(_In):
    model_config = ConfigDict(extra="forbid")

    type: Literal["folder", "crawl"]
    name: str = Field(min_length=1, max_length=64)
    config: dict[str, Any] = Field(
        description=(
            "folder: `{path, include[], exclude[]}` (the path must be under `/data`). "
            "crawl: `{base_url, max_pages (200), max_depth (3), same_origin (true), include[]}`."
        )
    )
    metadata_rules: list[dict[str, Any]] = Field(
        default_factory=list,
        description='`[{"path_regex": "...", "set": {"key": "value or $1"}}]`, evaluated against the item path.',
    )
    metadata_defaults: dict[str, Any] = Field(default_factory=dict)
    delete_missing: bool = False


class SourceOut(_Out):
    id: str
    collection_id: str
    type: Literal["folder", "crawl"]
    name: str
    config: dict[str, Any]
    metadata_rules: list[dict[str, Any]]
    metadata_defaults: dict[str, Any]
    delete_missing: bool
    last_sync_at: str | None
    created_at: str

    @classmethod
    def of(cls, row: SourceRow) -> SourceOut:
        return cls(
            id=row.id,
            collection_id=row.collection_id,
            type=row.type,
            name=row.name,
            config=redact_config(row.type, row.config),
            metadata_rules=list(row.metadata_rules),
            metadata_defaults=dict(row.metadata_defaults),
            delete_missing=row.delete_missing,
            last_sync_at=iso(row.last_sync_at),
            created_at=iso_required(row.created_at),
        )


# ---------------------------------------------------------------------------------------------- query and answer


class QueryRequest(_In):
    model_config = ConfigDict(extra="forbid")

    query: str = Field(min_length=1, max_length=4000)
    mode: Mode | None = Field(
        default=None, description="Default: the collection's retrieval setting (`hybrid`)."
    )
    top_k: int | None = Field(
        default=None, ge=1, le=50, description="Default: the collection's retrieval setting (8)."
    )
    filters: dict[str, Any] | None = Field(
        default=None,
        description='Metadata filters: `{"key": "value"}`, `{"key": {"any_of": [...]}}` or `{"key": {"in": [...]}}`; all must hold.',
    )
    include_text: bool = True


class QueryResultItem(_Out):
    chunk_id: str
    document_id: str
    title: str | None
    page: int | None
    section: str | None
    text: str | None = None
    score: float
    ranks: dict[str, int]
    metadata: dict[str, Any]
    citation: str


class QueryResponse(_Out):
    query: str
    mode: Mode
    results: list[QueryResultItem]
    took_ms: int


class AnswerRequest(_In):
    model_config = ConfigDict(extra="forbid")

    question: str = Field(min_length=1, max_length=4000)
    top_k: int | None = Field(default=None, ge=1, le=50)
    mode: Mode | None = None
    filters: dict[str, Any] | None = None
    model: str | None = Field(
        default=None,
        max_length=200,
        description="Default: the collection's answer setting, then `LLM_MODEL`.",
    )
    instructions: str | None = Field(default=None, max_length=4000, description="Added to the system prompt.")


class CitationOut(_Out):
    marker: str = Field(examples=["[1]"])
    chunk_id: str
    document_id: str
    title: str | None
    page: int | None
    citation: str


class UsageOut(_Out):
    prompt_tokens: int
    completion_tokens: int


class AnswerResponse(_Out):
    answer: str
    citations: list[CitationOut]
    retrieved: list[QueryResultItem]
    model: str | None = Field(description="Null when retrieval found nothing and the model was not called.")
    usage: UsageOut
    took_ms: int


# ---------------------------------------------------------------------------------------------- query log


class QueryLogEntry(_Out):
    id: int
    ts: str
    key_name: str | None
    role: str | None
    collection_id: str | None
    kind: Literal["query", "answer", "mcp"]
    query: str | None
    mode: str | None
    filters: dict[str, Any] | None
    top_k: int | None
    result_count: int | None
    latency_ms: int | None
    error: str | None

    @classmethod
    def of(cls, row: QueryLogRow) -> QueryLogEntry:
        return cls(
            id=row.id,
            ts=iso_required(row.ts),
            key_name=row.key_name,
            role=row.role,
            collection_id=row.collection_id,
            kind=row.kind,
            query=row.query,
            mode=row.mode,
            filters=row.filters,
            top_k=row.top_k,
            result_count=row.result_count,
            latency_ms=row.latency_ms,
            error=plain_error(row.error),
        )
