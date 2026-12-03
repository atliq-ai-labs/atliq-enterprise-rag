"""The search lab and the answer lab."""

from __future__ import annotations

import json
import re
from typing import Annotated, Any

from fastapi import APIRouter, Form, Query, Request, Response
from fastapi.responses import HTMLResponse
from markupsafe import Markup, escape

from atliq_rag.config import Settings
from atliq_rag.core.auth import UI_KEY
from atliq_rag.core.collection_settings import merge_settings
from atliq_rag.core.errors import ApiError, ValidationFailed
from atliq_rag.db import repositories as repo
from atliq_rag.db.models import CollectionRow
from atliq_rag.state import AppState
from atliq_rag.ui.common import Protected, State, load_pipeline
from atliq_rag.ui.render import fragment, page, templates

__all__ = ["router"]

router = APIRouter(prefix="/ui", include_in_schema=False, dependencies=[Protected])

_MARKER = re.compile(r"\[(\d+(?:\s*,\s*\d+)*)\]")
_TERM = re.compile(r"[\w][\w.-]*", re.UNICODE)


def terms_of(query: str) -> list[str]:
    """The words of a query, for emphasis in the excerpts (stop words of one letter are dropped)."""
    return [t for t in _TERM.findall(query) if len(t) > 1]


def cite_markers(text: str, count: int) -> Markup:
    """The answer with every ``[n]`` that names an excerpt that was sent turned into a citation chip."""

    def chip(match: re.Match[str]) -> str:
        numbers = [int(p) for p in match.group(1).replace(" ", "").split(",")]
        if not all(1 <= n <= count for n in numbers):
            return str(escape(match.group(0)))
        return "".join(
            f'<button type="button" class="au-cite" data-cite="{n}" aria-label="Excerpt {n}">[{n}]</button>'
            for n in numbers
        )

    out, last = [], 0
    for match in _MARKER.finditer(text):
        out.append(str(escape(text[last : match.start()])))
        out.append(chip(match))
        last = match.end()
    out.append(str(escape(text[last:])))
    return Markup("".join(out))


templates.env.filters["cite_markers"] = cite_markers


def filters_from_form(raw: str) -> dict[str, Any]:
    """``[{"key", "op", "values"}]`` (the filter chips) to the API's filter object."""
    try:
        chips = json.loads(raw or "[]")
    except json.JSONDecodeError:
        raise ValidationFailed.field("filters", "The filters could not be read") from None
    out: dict[str, Any] = {}
    for chip in chips if isinstance(chips, list) else []:
        key = str(chip.get("key", "")).strip()
        values = [str(v).strip() for v in chip.get("values", []) if str(v).strip()]
        if not key or not values:
            raise ValidationFailed.field("filters", "Each filter needs a key and a value")
        if key in out:
            raise ValidationFailed.field("filters", f"The key '{key}' is used twice")
        out[key] = values[0] if chip.get("op") == "is" and len(values) == 1 else {"any_of": values}
    return out


async def _lab_context(state: AppState, pipeline: str | None) -> dict[str, Any]:
    async with state.db.session() as session:
        rows = await repo.list_collections(session, UI_KEY, 200)
    selected: CollectionRow | None = next(
        (r for r in rows if r.name == pipeline or r.id == pipeline), rows[0] if rows else None
    )
    defaults = merge_settings(selected.settings if selected else None, None)
    return {"pipelines": rows[:200], "selected": selected, "defaults": defaults}


async def _page(
    request: Request,
    state: AppState,
    kind: str,
    pipeline: str | None,
    q: str | None,
    mode: str | None,
    top_k: int | None,
) -> Response:
    context = await _lab_context(state, pipeline)
    defaults = context["defaults"]["retrieval"]
    return page(
        request,
        f"{kind}.html",
        title="Search lab" if kind == "search" else "Answer lab",
        active=kind,
        q=q or "",
        mode=mode if mode in ("hybrid", "vector", "keyword") else defaults["mode"],
        top_k=top_k or defaults["top_k"],
        **context,
    )


@router.get("/search", response_class=HTMLResponse)
async def search_page(
    request: Request,
    state: State,
    pipeline: str | None = None,
    q: str | None = None,
    mode: str | None = None,
    top_k: int | None = Query(None, ge=1, le=50),
) -> Response:
    return await _page(request, state, "search", pipeline, q, mode, top_k)


@router.get("/answer", response_class=HTMLResponse)
async def answer_page(
    request: Request,
    state: State,
    pipeline: str | None = None,
    q: str | None = None,
    mode: str | None = None,
    top_k: int | None = Query(None, ge=1, le=50),
) -> Response:
    return await _page(request, state, "answer", pipeline, q, mode, top_k)


def _error(
    request: Request, message: str, status: int, field_errors: list[dict[str, str]] | None = None
) -> Response:
    return fragment(
        request,
        "partials/lab_error.html",
        status_code=status,
        message=message,
        field_errors=field_errors or [],
        error_status=status,
    )


async def _prepare(
    state: AppState, collection: str, text: str, mode: str, top_k: str, filters: str
) -> tuple[CollectionRow, dict[str, Any], int]:
    row = await load_pipeline(state, collection)
    try:
        k = int(top_k)
    except ValueError:
        raise ValidationFailed.field("top_k", "top_k must be a whole number") from None
    if not text.strip():
        raise ValidationFailed.field("query", "Type a query first")
    return row, filters_from_form(filters), k


@router.post("/search/run", response_class=HTMLResponse)
async def search_run(
    request: Request,
    state: State,
    collection: Annotated[str, Form()] = "",
    query: Annotated[str, Form()] = "",
    mode: Annotated[str, Form()] = "hybrid",
    top_k: Annotated[str, Form()] = "8",
    filters: Annotated[str, Form()] = "[]",
) -> Response:
    try:
        row, parsed, k = await _prepare(state, collection, query, mode, top_k, filters)
        result = await state.retrieval.query(
            UI_KEY, row, query=query.strip(), mode=mode, top_k=k, filters=parsed or None
        )
    except ApiError as exc:
        return _error(
            request, exc.message, exc.status, exc.details if isinstance(exc.details, list) else None
        )
    return fragment(
        request,
        "partials/search_results.html",
        result=result,
        terms=terms_of(query),
        row=row,
        query=query.strip(),
    )


@router.post("/answer/run", response_class=HTMLResponse)
async def answer_run(
    request: Request,
    state: State,
    collection: Annotated[str, Form()] = "",
    query: Annotated[str, Form()] = "",
    mode: Annotated[str, Form()] = "hybrid",
    top_k: Annotated[str, Form()] = "8",
    filters: Annotated[str, Form()] = "[]",
    instructions: Annotated[str, Form()] = "",
) -> Response:
    try:
        row, parsed, k = await _prepare(state, collection, query, mode, top_k, filters)
        result = await state.retrieval.answer(
            UI_KEY,
            row,
            question=query.strip(),
            mode=mode,
            top_k=k,
            filters=parsed or None,
            instructions=instructions.strip() or None,
        )
    except ApiError as exc:
        return _error(
            request, exc.message, exc.status, exc.details if isinstance(exc.details, list) else None
        )
    refused = result["model"] is None
    return fragment(
        request,
        "partials/answer_result.html",
        result=result,
        terms=terms_of(query),
        refused=refused,
        row=row,
        query=query.strip(),
        count=len(result["retrieved"]),
    )


def lab_settings(settings: Settings) -> dict[str, Any]:
    return {"llm_mode": settings.llm_mode}
