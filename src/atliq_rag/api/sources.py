"""Sources: folder and crawl definitions and their sync jobs."""

from __future__ import annotations

from typing import Annotated, Any

from fastapi import APIRouter, Query, Response
from sqlalchemy.exc import IntegrityError

from atliq_rag.api.collections import NAME_PATTERN
from atliq_rag.api.deps import Editor, State, load_collection
from atliq_rag.api.schemas import ErrorResponse, JobOut, SourceCreate, SourceOut
from atliq_rag.core.errors import Conflict, NotFound, ValidationFailed
from atliq_rag.core.pagination import DEFAULT_LIMIT, MAX_LIMIT, Page, decode_cursor, page_of
from atliq_rag.db import repositories as repo
from atliq_rag.db.models import SourceRow
from atliq_rag.ingest.sources import validate_defaults, validate_rules, validate_source_config
from atliq_rag.state import AppState

__all__ = ["router"]

router = APIRouter(prefix="/v1/collections/{collection}/sources", tags=["sources"])

_COMMON: dict[int | str, dict[str, Any]] = {
    401: {"model": ErrorResponse, "description": "Missing or unknown API key (`INVALID_API_KEY`)."},
    403: {
        "model": ErrorResponse,
        "description": "The key's role does not allow the operation (`FORBIDDEN`).",
    },
    404: {
        "model": ErrorResponse,
        "description": "No such collection or source (`COLLECTION_NOT_FOUND`, `SOURCE_NOT_FOUND`).",
    },
}


async def _source(state: AppState, collection_id: str, source_id: str) -> SourceRow:
    async with state.db.session() as session:
        row = await repo.get_source(session, collection_id, source_id)
    if row is None:
        raise NotFound(f"No source '{source_id}'", code="SOURCE_NOT_FOUND")
    return row


@router.post(
    "",
    summary="Create a source",
    status_code=201,
    response_model=SourceOut,
    responses={
        **_COMMON,
        409: {"model": ErrorResponse, "description": "The name is taken (`SOURCE_EXISTS`)."},
        422: {"model": ErrorResponse},
    },
)
async def create_source(collection: str, body: SourceCreate, state: State, key: Editor) -> SourceOut:
    """Defines where documents come from: a `folder` under `/data` or a `crawl` of a site. `metadata_defaults` apply to every
    document and `metadata_rules` are evaluated against each item's path (`$1` refers to a capture group)."""
    row = await load_collection(state, key, collection)
    if not NAME_PATTERN.match(body.name):
        raise ValidationFailed.field(
            "name", "The name holds letters, digits, '_' and '-' (at most 40 characters)"
        )
    config = validate_source_config(
        body.type, body.config, state.settings.data_dir, state.settings.crawl_allow_hosts
    )
    rules = validate_rules(body.metadata_rules)
    defaults = validate_defaults(body.metadata_defaults)
    try:
        async with state.db.session() as session:
            created = await repo.create_source(
                session,
                collection_id=row.id,
                type=body.type,
                name=body.name,
                config=config,
                metadata_rules=rules,
                metadata_defaults=defaults,
                delete_missing=body.delete_missing,
            )
    except IntegrityError as exc:
        raise Conflict(
            f"A source named '{body.name}' already exists in this collection", code="SOURCE_EXISTS"
        ) from exc
    return SourceOut.of(created)


@router.get("", summary="List sources", response_model=Page[SourceOut], responses=_COMMON)
async def list_sources(
    collection: str,
    state: State,
    key: Editor,
    limit: Annotated[int, Query(ge=1, le=MAX_LIMIT)] = DEFAULT_LIMIT,
    cursor: str | None = None,
) -> Page[SourceOut]:
    row = await load_collection(state, key, collection)
    after = decode_cursor(cursor)
    async with state.db.session() as session:
        rows = await repo.list_sources(session, row.id, limit, after if isinstance(after, str) else None)
    page, next_cursor = page_of(rows, limit, lambda r: r.id)
    return Page[SourceOut](data=[SourceOut.of(r) for r in page], next_cursor=next_cursor)


@router.delete("/{source}", summary="Delete a source", status_code=204, responses=_COMMON)
async def delete_source(collection: str, source: str, state: State, key: Editor) -> Response:
    """Deletes the source definition. Its documents stay in the collection (they lose their link to the source)."""
    row = await load_collection(state, key, collection)
    found = await _source(state, row.id, source)
    async with state.db.session() as session:
        stored = await session.get(SourceRow, found.id)
        if stored is not None:
            await repo.delete_source(session, stored)
    return Response(status_code=204)


@router.post(
    "/{source}/sync", summary="Sync a source", status_code=202, response_model=JobOut, responses=_COMMON
)
async def sync_source(collection: str, source: str, state: State, key: Editor) -> JobOut:
    """Queues a `source_sync` job: new and changed items are ingested, unchanged ones skipped, and with `delete_missing` the
    documents the sync did not see are deleted."""
    row = await load_collection(state, key, collection)
    found = await _source(state, row.id, source)
    async with state.db.session() as session:
        job = await repo.create_job(
            session, collection_id=row.id, kind="source_sync", created_by=key.name, source_id=found.id
        )
    state.worker.wake()
    return JobOut.of(job)
