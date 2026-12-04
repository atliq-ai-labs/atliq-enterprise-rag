"""Ingestion jobs and the query log."""

from __future__ import annotations

from typing import Annotated, Any, Literal

from fastapi import APIRouter, Query

from atliq_rag.api.deps import AdminAll, Editor, State
from atliq_rag.api.schemas import ErrorResponse, JobOut, QueryLogEntry
from atliq_rag.core.errors import NotFound
from atliq_rag.core.pagination import DEFAULT_LIMIT, MAX_LIMIT, Page, decode_cursor, page_of
from atliq_rag.db import repositories as repo
from atliq_rag.db.models import CollectionRow

__all__ = ["router"]

router = APIRouter()

_COMMON: dict[int | str, dict[str, Any]] = {
    401: {"model": ErrorResponse, "description": "Missing or unknown API key (`INVALID_API_KEY`)."},
    403: {
        "model": ErrorResponse,
        "description": "The key's role does not allow the operation (`FORBIDDEN`).",
    },
}


@router.get(
    "/v1/jobs/{job}",
    tags=["jobs"],
    summary="Get a job",
    response_model=JobOut,
    responses={
        **_COMMON,
        404: {
            "model": ErrorResponse,
            "description": "No such job, or its collection is not granted (`JOB_NOT_FOUND`).",
        },
    },
)
async def get_job(job: str, state: State, key: Editor) -> JobOut:
    """Status and counts of an ingestion job (`queued`, `running`, `succeeded`, `failed`). Jobs of ungranted collections
    are not visible."""
    async with state.db.session() as session:
        row = await repo.get_job(session, job)
        collection = await session.get(CollectionRow, row.collection_id) if row else None
    if row is None or collection is None or not key.grants(collection.name):
        raise NotFound(f"No job '{job}'", code="JOB_NOT_FOUND")
    return JobOut.of(row)


@router.get("/v1/jobs", tags=["jobs"], summary="List jobs", response_model=Page[JobOut], responses=_COMMON)
async def list_jobs(
    state: State,
    key: Editor,
    collection_id: str | None = None,
    status: Literal["queued", "running", "succeeded", "failed"] | None = None,
    kind: Literal["document", "source_sync", "reindex"] | None = None,
    limit: Annotated[int, Query(ge=1, le=MAX_LIMIT)] = DEFAULT_LIMIT,
    cursor: str | None = None,
) -> Page[JobOut]:
    """Jobs of the collections the key is granted, newest first."""
    before = decode_cursor(cursor)
    async with state.db.session() as session:
        rows = await repo.list_jobs(
            session,
            key,
            limit,
            collection_id=collection_id,
            status=status,
            kind=kind,
            before_id=before if isinstance(before, str) else None,
        )
    page, next_cursor = page_of(rows, limit, lambda r: r.id)
    return Page[JobOut](data=[JobOut.of(r) for r in page], next_cursor=next_cursor)


@router.get(
    "/v1/queries",
    tags=["query"],
    summary="The query log",
    response_model=Page[QueryLogEntry],
    responses=_COMMON,
)
async def list_queries(
    state: State,
    key: AdminAll,
    collection_id: str | None = None,
    kind: Literal["query", "answer", "mcp"] | None = None,
    limit: Annotated[int, Query(ge=1, le=MAX_LIMIT)] = DEFAULT_LIMIT,
    cursor: str | None = None,
) -> Page[QueryLogEntry]:
    """Recent queries, answers and MCP calls with latency, key name, role and filters, newest first. Needs an admin key with
    the grant `*`."""
    before = decode_cursor(cursor)
    async with state.db.session() as session:
        rows = await repo.list_query_log(
            session,
            limit,
            collection_id=collection_id,
            kind=kind,
            before_id=before if isinstance(before, int) else None,
        )
    page, next_cursor = page_of(rows, limit, lambda r: r.id)
    return Page[QueryLogEntry](data=[QueryLogEntry.of(r) for r in page], next_cursor=next_cursor)
