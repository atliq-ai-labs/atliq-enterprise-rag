"""Retrieval and cited answers."""

from __future__ import annotations

from typing import Any

from fastapi import APIRouter

from atliq_rag.api.deps import State, Viewer, load_collection
from atliq_rag.api.schemas import AnswerRequest, AnswerResponse, ErrorResponse, QueryRequest, QueryResponse

__all__ = ["router"]

router = APIRouter(prefix="/v1/collections/{collection}", tags=["query"])

_COMMON: dict[int | str, dict[str, Any]] = {
    401: {"model": ErrorResponse, "description": "Missing or unknown API key (`INVALID_API_KEY`)."},
    404: {
        "model": ErrorResponse,
        "description": "No such collection, or the key is not granted it (`COLLECTION_NOT_FOUND`).",
    },
    422: {"model": ErrorResponse, "description": "Invalid request or filters (`VALIDATION_ERROR`)."},
}


@router.post(
    "/query",
    summary="Retrieve chunks",
    response_model=QueryResponse,
    response_model_exclude_unset=True,
    responses=_COMMON,
)
async def query(collection: str, body: QueryRequest, state: State, key: Viewer) -> QueryResponse:
    """Vector, keyword or hybrid retrieval (reciprocal rank fusion, `k = 60`) with exact-match metadata filters applied inside
    the SQL. Each result carries its `ranks` in the vector and keyword branches and a `citation`
    (`<document_id>#<page>` for paged documents, `<document_id>` otherwise)."""
    row = await load_collection(state, key, collection)
    result = await state.retrieval.query(
        key,
        row,
        query=body.query,
        mode=body.mode,
        top_k=body.top_k,
        filters=body.filters,
        include_text=body.include_text,
    )
    return QueryResponse.model_validate(result)


@router.post(
    "/answer",
    summary="Draft a cited answer",
    response_model=AnswerResponse,
    responses={
        **_COMMON,
        502: {
            "model": ErrorResponse,
            "description": "The language model endpoint failed (`LLM_UNAVAILABLE`).",
        },
    },
)
async def answer(collection: str, body: AnswerRequest, state: State, key: Viewer) -> AnswerResponse:
    """Runs the query pipeline, then asks the language model to answer from the numbered excerpts. `citations` lists only
    markers `[n]` that refer to an excerpt that was sent. With no results the model is not called and the answer is
    `I cannot find this in the indexed documents.`"""
    row = await load_collection(state, key, collection)
    result = await state.retrieval.answer(
        key,
        row,
        question=body.question,
        mode=body.mode,
        top_k=body.top_k,
        filters=body.filters,
        model=body.model,
        instructions=body.instructions,
    )
    return AnswerResponse.model_validate(result)
