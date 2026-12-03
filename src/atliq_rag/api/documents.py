"""Documents: upload, list, get, delete, chunks and reindex."""

from __future__ import annotations

from typing import Annotated, Any

from fastapi import APIRouter, File, Form, Query, Request, Response, UploadFile
from fastapi.responses import JSONResponse

from atliq_rag.api.deps import Editor, State, Viewer, load_collection
from atliq_rag.api.schemas import ChunkOut, DocumentOut, ErrorResponse, JobOut, UploadResult
from atliq_rag.core.errors import NotFound, PayloadTooLarge
from atliq_rag.core.pagination import DEFAULT_LIMIT, MAX_LIMIT, Page, decode_cursor, page_of
from atliq_rag.db import repositories as repo
from atliq_rag.db.models import DocumentRow
from atliq_rag.ingest.documents import parse_metadata_field
from atliq_rag.state import AppState

__all__ = ["router"]

router = APIRouter(prefix="/v1/collections/{collection}", tags=["documents"])

_COMMON: dict[int | str, dict[str, Any]] = {
    401: {"model": ErrorResponse, "description": "Missing or unknown API key (`INVALID_API_KEY`)."},
    403: {
        "model": ErrorResponse,
        "description": "The key's role does not allow the operation (`FORBIDDEN`).",
    },
    404: {
        "model": ErrorResponse,
        "description": "No such collection or document (`COLLECTION_NOT_FOUND`, `DOCUMENT_NOT_FOUND`).",
    },
}


async def _document(state: AppState, collection_id: str, document_id: str) -> DocumentRow:
    async with state.db.session() as session:
        row = await repo.get_document(session, collection_id, document_id)
    if row is None:
        raise NotFound(f"No document '{document_id}'", code="DOCUMENT_NOT_FOUND")
    return row


@router.post(
    "/documents",
    summary="Upload a document",
    status_code=202,
    response_model=UploadResult,
    responses={
        **_COMMON,
        200: {
            "model": UploadResult,
            "description": "The same file is already in the collection: `duplicate` is true and nothing is re-indexed.",
        },
        413: {
            "model": ErrorResponse,
            "description": "The file is larger than `MAX_UPLOAD_MB` (`PAYLOAD_TOO_LARGE`).",
        },
        415: {
            "model": ErrorResponse,
            "description": "The file type is not supported (`UNSUPPORTED_MEDIA_TYPE`).",
        },
        422: {"model": ErrorResponse},
    },
)
async def upload_document(
    collection: str,
    state: State,
    key: Editor,
    file: Annotated[UploadFile, File(description="PDF, DOCX, XLSX, HTML, Markdown or plain text.")],
    metadata: Annotated[
        str | None, Form(description="A JSON object string. Values are strings or lists of strings.")
    ] = None,
    title: Annotated[str | None, Form()] = None,
    external_id: Annotated[
        str | None,
        Form(
            description="A stable id from the source. A changed file with the same external_id replaces the document in place."
        ),
    ] = None,
) -> Response:
    """Stores the file and queues an ingestion job (202 with `{document, job}`). An identical file (the same SHA-256) returns
    200 with the existing document and `"duplicate": true`."""
    row = await load_collection(state, key, collection)
    parsed = parse_metadata_field(metadata)
    limit = state.settings.max_upload_bytes
    data = await file.read(limit + 1)
    if len(data) > limit:
        raise PayloadTooLarge(
            f"The file is larger than the upload limit of {state.settings.max_upload_mb} MB"
        )
    outcome = await state.documents.upload(
        key,
        row,
        filename=file.filename or "document",
        declared_type=file.content_type,
        data=data,
        title=title.strip() if title and title.strip() else None,
        external_id=external_id,
        metadata=parsed,
    )
    result = UploadResult(
        document=DocumentOut.of(outcome.document),
        job=JobOut.of(outcome.job) if outcome.job else None,
        duplicate=outcome.duplicate,
    )
    return JSONResponse(result.model_dump(mode="json"), status_code=200 if outcome.duplicate else 202)


@router.get("/documents", summary="List documents", response_model=Page[DocumentOut], responses=_COMMON)
async def list_documents(
    collection: str,
    request: Request,
    state: State,
    key: Viewer,
    status: Annotated[str | None, Query(pattern="^(processing|ready|failed)$")] = None,
    source_id: str | None = None,
    limit: Annotated[int, Query(ge=1, le=MAX_LIMIT)] = DEFAULT_LIMIT,
    cursor: str | None = None,
) -> Page[DocumentOut]:
    """Newest first. Metadata filters are query parameters named `filter.<key>=<value>` (the field equals the value, or is a
    list that contains it)."""
    row = await load_collection(state, key, collection)
    metadata = {
        k[len("filter.") :]: v
        for k, v in request.query_params.multi_items()
        if k.startswith("filter.") and len(k) > 7
    }
    before = decode_cursor(cursor)
    async with state.db.session() as session:
        rows = await repo.list_documents(
            session,
            row.id,
            limit,
            status=status,
            source_id=source_id,
            metadata=metadata,
            before_id=before if isinstance(before, str) else None,
        )
    page, next_cursor = page_of(rows, limit, lambda r: r.id)
    return Page[DocumentOut](data=[DocumentOut.of(r) for r in page], next_cursor=next_cursor)


@router.get("/documents/{document}", summary="Get a document", response_model=DocumentOut, responses=_COMMON)
async def get_document(collection: str, document: str, state: State, key: Viewer) -> DocumentOut:
    row = await load_collection(state, key, collection)
    return DocumentOut.of(await _document(state, row.id, document))


@router.delete("/documents/{document}", summary="Delete a document", status_code=204, responses=_COMMON)
async def delete_document(collection: str, document: str, state: State, key: Editor) -> Response:
    """Deletes the document, its chunks and its stored file."""
    row = await load_collection(state, key, collection)
    await state.documents.delete(await _document(state, row.id, document))
    return Response(status_code=204)


@router.get(
    "/documents/{document}/chunks",
    summary="A document's chunks",
    response_model=Page[ChunkOut],
    responses=_COMMON,
)
async def list_chunks(
    collection: str,
    document: str,
    state: State,
    key: Viewer,
    limit: Annotated[int, Query(ge=1, le=MAX_LIMIT)] = DEFAULT_LIMIT,
    cursor: str | None = None,
) -> Page[ChunkOut]:
    """The document's chunks in order."""
    row = await load_collection(state, key, collection)
    doc = await _document(state, row.id, document)
    after = decode_cursor(cursor)
    async with state.db.session() as session:
        rows = await repo.list_chunks(session, doc.id, limit, after if isinstance(after, int) else None)
    page, next_cursor = page_of(rows, limit, lambda r: r.ord)
    return Page[ChunkOut](data=[ChunkOut.of(r) for r in page], next_cursor=next_cursor)


@router.post(
    "/documents/{document}/reindex",
    summary="Re-chunk and re-embed a document",
    status_code=202,
    response_model=JobOut,
    responses=_COMMON,
)
async def reindex_document(collection: str, document: str, state: State, key: Editor) -> JobOut:
    """Re-chunks and re-embeds the stored file; returns the ingestion job."""
    row = await load_collection(state, key, collection)
    doc = await _document(state, row.id, document)
    return JobOut.of(await state.documents.reindex(key, row, doc))
