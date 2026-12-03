"""Collections (pipelines): create, list, get, update, delete and export."""

from __future__ import annotations

import re
from typing import Annotated, Any

from fastapi import APIRouter, Query, Response
from sqlalchemy.exc import IntegrityError

from atliq_rag.api.deps import Admin, AdminAll, State, Viewer, load_collection
from atliq_rag.api.schemas import CollectionCreate, CollectionOut, CollectionPatch, ErrorResponse
from atliq_rag.config import EMBEDDING_DIMENSIONS
from atliq_rag.core.collection_settings import merge_settings
from atliq_rag.core.errors import Conflict, ValidationFailed
from atliq_rag.core.pagination import DEFAULT_LIMIT, MAX_LIMIT, Page, decode_cursor, page_of
from atliq_rag.db import repositories as repo
from atliq_rag.export.builder import build_export
from atliq_rag.ingest.chunker import (
    DEFAULT_CHUNK_MAX_TOKENS,
    DEFAULT_CHUNK_OVERLAP_TOKENS,
    check_chunk_settings,
)

__all__ = ["NAME_PATTERN", "router"]

router = APIRouter(prefix="/v1/collections", tags=["collections"])

NAME_PATTERN = re.compile(r"^[A-Za-z0-9][A-Za-z0-9_-]{0,39}$")
_FIXED_FIELDS = ("chunk_max_tokens", "chunk_overlap_tokens", "embedding_model", "embedding_dim")

_COMMON: dict[int | str, dict[str, Any]] = {
    401: {"model": ErrorResponse, "description": "Missing or unknown API key (`INVALID_API_KEY`)."},
    403: {
        "model": ErrorResponse,
        "description": "The key's role does not allow the operation (`FORBIDDEN`).",
    },
}
_NOT_FOUND: dict[int | str, dict[str, Any]] = {
    404: {
        "model": ErrorResponse,
        "description": "No such collection, or the key is not granted it (`COLLECTION_NOT_FOUND`).",
    }
}


async def _with_counts(state: State, row: object) -> CollectionOut:
    from atliq_rag.db.models import CollectionRow

    assert isinstance(row, CollectionRow)
    async with state.db.session() as session:
        counts = await repo.collection_counts(session, [row.id])
    documents, chunks = counts[row.id]
    return CollectionOut.of(row, documents, chunks)


@router.post(
    "",
    summary="Create a collection",
    status_code=201,
    response_model=CollectionOut,
    responses={
        **_COMMON,
        409: {"model": ErrorResponse, "description": "The name is taken (`COLLECTION_EXISTS`)."},
        422: {"model": ErrorResponse},
    },
)
async def create_collection(body: CollectionCreate, state: State, key: AdminAll) -> CollectionOut:
    """Creates a collection (a pipeline in the console). Needs an admin key with the grant `*`. The chunk settings and
    the embedding model are fixed at creation; `chunk_max_tokens + 32` must not exceed the embedding model's limit of 512."""
    if not NAME_PATTERN.match(body.name) or body.name.startswith("col_"):
        raise ValidationFailed.field(
            "name",
            "The name starts with a letter or digit and holds letters, digits, '_' and '-' (at most 40 characters)",
        )
    max_tokens = body.chunk_max_tokens or DEFAULT_CHUNK_MAX_TOKENS
    overlap = DEFAULT_CHUNK_OVERLAP_TOKENS if body.chunk_overlap_tokens is None else body.chunk_overlap_tokens
    check_chunk_settings(max_tokens, overlap)
    settings = merge_settings(None, body.settings)
    try:
        async with state.db.session() as session:
            if await repo.get_collection(session, body.name) is not None:
                raise Conflict(f"A collection named '{body.name}' already exists", code="COLLECTION_EXISTS")
            row = await repo.create_collection(
                session,
                name=body.name,
                description=body.description,
                embedding_model=state.settings.embedding_model_name,
                embedding_dim=EMBEDDING_DIMENSIONS,
                chunk_max_tokens=max_tokens,
                chunk_overlap_tokens=overlap,
                settings=settings,
            )
    except IntegrityError as exc:
        raise Conflict(f"A collection named '{body.name}' already exists", code="COLLECTION_EXISTS") from exc
    return CollectionOut.of(row, 0, 0)


@router.get("", summary="List collections", response_model=Page[CollectionOut], responses=_COMMON)
async def list_collections(
    state: State,
    key: Viewer,
    limit: Annotated[int, Query(ge=1, le=MAX_LIMIT)] = DEFAULT_LIMIT,
    cursor: str | None = None,
) -> Page[CollectionOut]:
    """The collections the key is granted, with document and chunk counts, ordered by name."""
    after = decode_cursor(cursor)
    async with state.db.session() as session:
        rows = await repo.list_collections(session, key, limit, after if isinstance(after, str) else None)
        counts = await repo.collection_counts(session, [r.id for r in rows[:limit]])
    page, next_cursor = page_of(rows, limit, lambda r: r.name)
    return Page[CollectionOut](
        data=[CollectionOut.of(r, *counts[r.id]) for r in page], next_cursor=next_cursor
    )


@router.get(
    "/{collection}",
    summary="Get a collection",
    response_model=CollectionOut,
    responses={**_COMMON, **_NOT_FOUND},
)
async def get_collection(collection: str, state: State, key: Viewer) -> CollectionOut:
    """A collection (by id, or by name) with its counts of documents and chunks."""
    return await _with_counts(state, await load_collection(state, key, collection))


@router.patch(
    "/{collection}",
    summary="Update description and settings",
    response_model=CollectionOut,
    responses={
        **_COMMON,
        **_NOT_FOUND,
        409: {
            "model": ErrorResponse,
            "description": "Chunk settings and the embedding model are fixed (`REINDEX_REQUIRED`).",
        },
        422: {"model": ErrorResponse},
    },
)
async def update_collection(
    collection: str, body: CollectionPatch, state: State, key: Admin
) -> CollectionOut:
    """Changes `description` and the retrieval and answer defaults in `settings` (a partial document is merged).
    Changing chunk settings or the embedding model needs a new collection and returns 409 `REINDEX_REQUIRED`."""
    row = await load_collection(state, key, collection)
    extra = dict(body.model_extra or {})
    for field in _FIXED_FIELDS:
        if field in extra:
            if extra[field] != getattr(row, field):
                raise Conflict(
                    f"{field} cannot be changed after creation: create a new collection and ingest the documents again",
                    code="REINDEX_REQUIRED",
                    details={"field": field},
                )
            del extra[field]
    if extra:
        raise ValidationFailed(
            "Unknown fields",
            [{"field": name, "message": "only description and settings can be updated"} for name in extra],
        )
    settings = merge_settings(row.settings, body.settings) if body.settings is not None else None
    async with state.db.session() as session:
        stored = await repo.get_collection(session, row.id)
        assert stored is not None
        stored = await repo.update_collection(
            session, stored, description=body.description, settings=settings
        )
    return await _with_counts(state, stored)


@router.delete(
    "/{collection}",
    summary="Delete a collection",
    status_code=204,
    responses={**_COMMON, **_NOT_FOUND},
)
async def delete_collection(collection: str, state: State, key: Admin) -> Response:
    """Deletes the collection with its documents, chunks, sources and jobs."""
    row = await load_collection(state, key, collection)
    async with state.db.session() as session:
        document_ids = await repo.delete_collection(session, row.id)
    state.pipelines.forget(row.id)
    await state.blobs.delete_many(document_ids)
    return Response(status_code=204)


@router.post(
    "/{collection}/export",
    summary="Export as a project",
    response_class=Response,
    responses={
        200: {
            "description": "A zip of a complete project repository.",
            "content": {"application/zip": {"schema": {"type": "string", "format": "binary"}}},
        },
        **_COMMON,
        **_NOT_FOUND,
        413: {
            "model": ErrorResponse,
            "description": "The documents are larger than `EXPORT_MAX_DOCUMENT_MB` (`EXPORT_TOO_LARGE`).",
        },
    },
)
async def export_collection(
    collection: str,
    state: State,
    key: Admin,
    include_documents: bool = False,
    include_queries: bool = False,
) -> Response:
    """Renders the pipeline as a project (spec, code, tests, Dockerfile, compose file, CI) with the SDK's renderer.
    `include_documents` adds the stored originals under `data/`; `include_queries` adds up to 20 recent query texts to
    `tests/queries.jsonl`. API keys and the model endpoint's key are never exported."""
    row = await load_collection(state, key, collection)
    archive = await build_export(
        state, row, include_documents=include_documents, include_queries=include_queries
    )
    return Response(
        content=archive.zip_bytes,
        media_type="application/zip",
        headers={"Content-Disposition": f'attachment; filename="{row.name}-pipeline.zip"'},
    )
