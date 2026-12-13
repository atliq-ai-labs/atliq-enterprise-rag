"""Queries on the service's own tables. Every function takes the session it runs in."""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from datetime import UTC, datetime
from typing import Any

from sqlalchemy import Boolean, delete, func, select, text, update
from sqlalchemy.ext.asyncio import AsyncSession

from atliq_rag.core.auth import ApiKey
from atliq_rag.core.ids import new_id
from atliq_rag.db.models import ChunkRow, CollectionRow, DocumentRow, IngestJobRow, QueryLogRow, SourceRow

__all__ = [
    "claim_next_job",
    "collection_counts",
    "count_collections",
    "create_collection",
    "create_document",
    "create_job",
    "create_source",
    "delete_collection",
    "delete_document",
    "delete_source",
    "document_by_external_id",
    "document_by_hash",
    "get_collection",
    "get_document",
    "get_job",
    "get_source",
    "job_counts",
    "list_chunks",
    "list_collections",
    "list_documents",
    "list_jobs",
    "list_query_log",
    "list_sources",
    "now",
    "recent_query_texts",
    "record_query",
    "requeue_running_jobs",
    "set_document_failed",
    "set_document_processing",
    "status_counts",
    "total_documents_bytes",
    "update_collection",
    "update_job",
    "usage_today",
]


def now() -> datetime:
    return datetime.now(UTC)


# --------------------------------------------------------------------------------------- collections


async def get_collection(session: AsyncSession, ref: str) -> CollectionRow | None:
    """A collection by id or, failing that, by name."""
    row = await session.get(CollectionRow, ref)
    if row is not None:
        return row
    return (
        await session.execute(select(CollectionRow).where(CollectionRow.name == ref))
    ).scalar_one_or_none()


def _granted(stmt: Any, key: ApiKey) -> Any:
    return stmt if key.has_all_pipelines else stmt.where(CollectionRow.name.in_(list(key.pipelines)))


async def list_collections(
    session: AsyncSession, key: ApiKey, limit: int, after_name: str | None = None
) -> list[CollectionRow]:
    """The collections ``key`` is granted, ordered by name; ``limit + 1`` rows."""
    stmt = _granted(select(CollectionRow), key).order_by(CollectionRow.name).limit(limit + 1)
    if after_name is not None:
        stmt = stmt.where(CollectionRow.name > after_name)
    return list((await session.execute(stmt)).scalars())


async def count_collections(session: AsyncSession, key: ApiKey) -> int:
    stmt = _granted(select(func.count()).select_from(CollectionRow), key)
    return int((await session.execute(stmt)).scalar_one())


async def collection_counts(session: AsyncSession, ids: Sequence[str]) -> dict[str, tuple[int, int]]:
    """``{collection_id: (documents, chunks)}``."""
    out = {i: (0, 0) for i in ids}
    if not ids:
        return out
    docs = await session.execute(
        select(DocumentRow.collection_id, func.count())
        .where(DocumentRow.collection_id.in_(ids))
        .group_by(DocumentRow.collection_id)
    )
    for cid, n in docs:
        out[cid] = (int(n), out[cid][1])
    chunks = await session.execute(
        select(ChunkRow.collection_id, func.count())
        .where(ChunkRow.collection_id.in_(ids))
        .group_by(ChunkRow.collection_id)
    )
    for cid, n in chunks:
        out[cid] = (out[cid][0], int(n))
    return out


async def create_collection(
    session: AsyncSession,
    *,
    name: str,
    description: str | None,
    embedding_model: str,
    embedding_dim: int,
    chunk_max_tokens: int,
    chunk_overlap_tokens: int,
    settings: dict[str, Any],
) -> CollectionRow:
    row = CollectionRow(
        id=new_id("col"),
        name=name,
        description=description,
        embedding_model=embedding_model,
        embedding_dim=embedding_dim,
        chunk_max_tokens=chunk_max_tokens,
        chunk_overlap_tokens=chunk_overlap_tokens,
        settings=settings,
    )
    session.add(row)
    await session.flush()
    await session.refresh(row)
    return row


async def update_collection(
    session: AsyncSession, row: CollectionRow, *, description: str | None, settings: dict[str, Any] | None
) -> CollectionRow:
    if description is not None:
        row.description = description
    if settings is not None:
        row.settings = settings
    await session.flush()
    return row


async def delete_collection(session: AsyncSession, collection_id: str) -> list[str]:
    """Delete a collection with everything in it; returns the ids of its documents (their files go too)."""
    ids = list(
        (
            await session.execute(select(DocumentRow.id).where(DocumentRow.collection_id == collection_id))
        ).scalars()
    )
    await session.execute(delete(CollectionRow).where(CollectionRow.id == collection_id))
    return ids


# --------------------------------------------------------------------------------------- sources


async def create_source(
    session: AsyncSession,
    *,
    collection_id: str,
    type: str,
    name: str,
    config: dict[str, Any],
    metadata_rules: list[dict[str, Any]],
    metadata_defaults: dict[str, Any],
    delete_missing: bool,
) -> SourceRow:
    row = SourceRow(
        id=new_id("src"),
        collection_id=collection_id,
        type=type,
        name=name,
        config=config,
        metadata_rules=metadata_rules,
        metadata_defaults=metadata_defaults,
        delete_missing=delete_missing,
    )
    session.add(row)
    await session.flush()
    await session.refresh(row)
    return row


async def get_source(session: AsyncSession, collection_id: str, source_id: str) -> SourceRow | None:
    row = await session.get(SourceRow, source_id)
    return row if row is not None and row.collection_id == collection_id else None


async def list_sources(
    session: AsyncSession, collection_id: str, limit: int, after_id: str | None = None
) -> list[SourceRow]:
    stmt = (
        select(SourceRow)
        .where(SourceRow.collection_id == collection_id)
        .order_by(SourceRow.id)
        .limit(limit + 1)
    )
    if after_id is not None:
        stmt = stmt.where(SourceRow.id > after_id)
    return list((await session.execute(stmt)).scalars())


async def delete_source(session: AsyncSession, row: SourceRow) -> None:
    await session.delete(row)


# --------------------------------------------------------------------------------------- documents


async def get_document(session: AsyncSession, collection_id: str, document_id: str) -> DocumentRow | None:
    row = await session.get(DocumentRow, document_id)
    return row if row is not None and row.collection_id == collection_id else None


async def document_by_hash(
    session: AsyncSession, collection_id: str, content_hash: str
) -> DocumentRow | None:
    stmt = select(DocumentRow).where(
        DocumentRow.collection_id == collection_id, DocumentRow.content_hash == content_hash
    )
    return (await session.execute(stmt)).scalar_one_or_none()


async def document_by_external_id(
    session: AsyncSession, collection_id: str, external_id: str
) -> DocumentRow | None:
    stmt = select(DocumentRow).where(
        DocumentRow.collection_id == collection_id, DocumentRow.external_id == external_id
    )
    return (await session.execute(stmt)).scalar_one_or_none()


async def create_document(
    session: AsyncSession,
    *,
    document_id: str,
    collection_id: str,
    source_id: str | None,
    external_id: str | None,
    title: str,
    content_type: str,
    content_hash: str,
    size: int,
    metadata: dict[str, Any],
) -> DocumentRow:
    row = DocumentRow(
        id=document_id,
        collection_id=collection_id,
        source_id=source_id,
        external_id=external_id,
        title=title,
        content_type=content_type,
        content_hash=content_hash,
        bytes=size,
        metadata_=metadata,
        status="processing",
    )
    session.add(row)
    await session.flush()
    await session.refresh(row)
    return row


async def set_document_processing(session: AsyncSession, document_id: str) -> None:
    await session.execute(
        update(DocumentRow)
        .where(DocumentRow.id == document_id)
        .values(status="processing", error=None, updated_at=now())
    )


async def set_document_failed(session: AsyncSession, document_id: str, error: str) -> None:
    await session.execute(
        update(DocumentRow)
        .where(DocumentRow.id == document_id)
        .values(status="failed", error=error[:2000], updated_at=now())
    )


async def delete_document(session: AsyncSession, row: DocumentRow) -> None:
    await session.delete(row)


def _metadata_condition(key: str, value: str) -> Any:
    """``metadata -> key ? value``: equals the string, or a list that contains it (the filter language of 7.1)."""
    return func.coalesce(DocumentRow.metadata_[key].op("?", return_type=Boolean)(value), False)


async def list_documents(
    session: AsyncSession,
    collection_id: str,
    limit: int,
    *,
    status: str | None = None,
    source_id: str | None = None,
    metadata: Mapping[str, str] | None = None,
    title_contains: str | None = None,
    before_id: str | None = None,
) -> list[DocumentRow]:
    """Newest first (ids sort by creation time); ``limit + 1`` rows."""
    stmt = select(DocumentRow).where(DocumentRow.collection_id == collection_id)
    if title_contains:
        escaped = title_contains.replace("!", "!!").replace("%", "!%").replace("_", "!_")
        pattern = f"%{escaped}%"
        stmt = stmt.where(
            DocumentRow.title.ilike(pattern, escape="!") | DocumentRow.external_id.ilike(pattern, escape="!")
        )
    if status:
        stmt = stmt.where(DocumentRow.status == status)
    if source_id:
        stmt = stmt.where(DocumentRow.source_id == source_id)
    for key, value in (metadata or {}).items():
        stmt = stmt.where(_metadata_condition(key, value))
    if before_id is not None:
        stmt = stmt.where(DocumentRow.id < before_id)
    return list((await session.execute(stmt.order_by(DocumentRow.id.desc()).limit(limit + 1))).scalars())


async def list_chunks(
    session: AsyncSession, document_id: str, limit: int, after_ord: int | None = None
) -> list[ChunkRow]:
    stmt = select(ChunkRow).where(ChunkRow.document_id == document_id).order_by(ChunkRow.ord).limit(limit + 1)
    if after_ord is not None:
        stmt = stmt.where(ChunkRow.ord > after_ord)
    return list((await session.execute(stmt)).scalars())


async def job_counts(session: AsyncSession, collection_id: str) -> dict[str, int]:
    """``{status: number of jobs}`` of a collection."""
    rows = await session.execute(
        select(IngestJobRow.status, func.count())
        .where(IngestJobRow.collection_id == collection_id)
        .group_by(IngestJobRow.status)
    )
    return {status: int(n) for status, n in rows}


async def status_counts(session: AsyncSession, collection_id: str) -> dict[str, int]:
    """``{status: number of documents}`` of a collection."""
    rows = await session.execute(
        select(DocumentRow.status, func.count())
        .where(DocumentRow.collection_id == collection_id)
        .group_by(DocumentRow.status)
    )
    return {status: int(n) for status, n in rows}


async def total_documents_bytes(session: AsyncSession, collection_id: str) -> int:
    stmt = select(func.coalesce(func.sum(DocumentRow.bytes), 0)).where(
        DocumentRow.collection_id == collection_id
    )
    return int((await session.execute(stmt)).scalar_one())


# --------------------------------------------------------------------------------------- jobs


async def create_job(
    session: AsyncSession,
    *,
    collection_id: str,
    kind: str,
    created_by: str | None,
    source_id: str | None = None,
    document_id: str | None = None,
    total: int | None = None,
) -> IngestJobRow:
    row = IngestJobRow(
        id=new_id("job"),
        collection_id=collection_id,
        kind=kind,
        source_id=source_id,
        document_id=document_id,
        status="queued",
        created_by=created_by,
        total=total,
    )
    session.add(row)
    await session.flush()
    await session.refresh(row)
    return row


async def get_job(session: AsyncSession, job_id: str) -> IngestJobRow | None:
    return await session.get(IngestJobRow, job_id)


async def list_jobs(
    session: AsyncSession,
    key: ApiKey,
    limit: int,
    *,
    collection_id: str | None = None,
    status: str | None = None,
    kind: str | None = None,
    before_id: str | None = None,
) -> list[IngestJobRow]:
    """Newest first, only jobs of pipelines ``key`` is granted; ``limit + 1`` rows."""
    stmt = select(IngestJobRow)
    if not key.has_all_pipelines:
        stmt = stmt.join(CollectionRow, CollectionRow.id == IngestJobRow.collection_id).where(
            CollectionRow.name.in_(list(key.pipelines))
        )
    if collection_id:
        stmt = stmt.where(IngestJobRow.collection_id == collection_id)
    if status:
        stmt = stmt.where(IngestJobRow.status == status)
    if kind:
        stmt = stmt.where(IngestJobRow.kind == kind)
    if before_id is not None:
        stmt = stmt.where(IngestJobRow.id < before_id)
    return list((await session.execute(stmt.order_by(IngestJobRow.id.desc()).limit(limit + 1))).scalars())


async def claim_next_job(session: AsyncSession) -> str | None:
    """Take the oldest queued job (``queued`` to ``running``); ``None`` when there is none."""
    result = await session.execute(
        text(
            "UPDATE ingest_jobs SET status = 'running', started_at = now() WHERE id = ("
            "SELECT id FROM ingest_jobs WHERE status = 'queued' ORDER BY created_at, id "
            "FOR UPDATE SKIP LOCKED LIMIT 1) RETURNING id"
        )
    )
    row = result.first()
    return str(row[0]) if row else None


async def requeue_running_jobs(session: AsyncSession) -> int:
    """Start-up: jobs left ``running`` by a previous process go back to ``queued``."""
    result = await session.execute(
        text("UPDATE ingest_jobs SET status = 'queued', started_at = NULL WHERE status = 'running'")
    )
    return int(result.rowcount or 0)  # type: ignore[attr-defined]


async def update_job(session: AsyncSession, job_id: str, **values: Any) -> None:
    await session.execute(update(IngestJobRow).where(IngestJobRow.id == job_id).values(**values))


# --------------------------------------------------------------------------------------- query log


async def record_query(
    session: AsyncSession,
    *,
    key: ApiKey,
    collection_id: str | None,
    kind: str,
    query: str | None,
    mode: str | None,
    filters: dict[str, Any] | None,
    top_k: int | None,
    result_count: int | None,
    latency_ms: int | None,
    error: str | None = None,
) -> None:
    session.add(
        QueryLogRow(
            key_name=key.name,
            role=key.role,
            collection_id=collection_id,
            kind=kind,
            query=query,
            mode=mode,
            filters=filters or None,
            top_k=top_k,
            result_count=result_count,
            latency_ms=latency_ms,
            error=error,
        )
    )


async def list_query_log(
    session: AsyncSession,
    limit: int,
    *,
    collection_id: str | None = None,
    kind: str | None = None,
    before_id: int | None = None,
    text_contains: str | None = None,
) -> list[QueryLogRow]:
    stmt = select(QueryLogRow)
    if collection_id:
        stmt = stmt.where(QueryLogRow.collection_id == collection_id)
    if kind:
        stmt = stmt.where(QueryLogRow.kind == kind)
    if text_contains:
        stmt = stmt.where(QueryLogRow.query.icontains(text_contains, autoescape=True))
    if before_id is not None:
        stmt = stmt.where(QueryLogRow.id < before_id)
    return list((await session.execute(stmt.order_by(QueryLogRow.id.desc()).limit(limit + 1))).scalars())


async def recent_query_texts(session: AsyncSession, collection_id: str, limit: int) -> list[str]:
    """Distinct recent query texts of a collection, newest first (no results, no key names)."""
    stmt = (
        select(QueryLogRow.query, func.max(QueryLogRow.id).label("last"))
        .where(
            QueryLogRow.collection_id == collection_id,
            QueryLogRow.query.is_not(None),
            QueryLogRow.error.is_(None),
        )
        .group_by(QueryLogRow.query)
        .order_by(text("last DESC"))
        .limit(limit)
    )
    return [str(q) for q, _ in (await session.execute(stmt)).all() if q]


async def usage_today(session: AsyncSession, key: ApiKey) -> int:
    """Queries logged since midnight UTC, over the collections ``key`` is granted (the UI's stat grid)."""
    midnight = now().replace(hour=0, minute=0, second=0, microsecond=0)
    stmt = select(func.count()).select_from(QueryLogRow).where(QueryLogRow.ts >= midnight)
    if not key.has_all_pipelines:
        ids = select(CollectionRow.id).where(CollectionRow.name.in_(list(key.pipelines)))
        stmt = stmt.where(QueryLogRow.collection_id.in_(ids))
    return int((await session.execute(stmt)).scalar_one())
