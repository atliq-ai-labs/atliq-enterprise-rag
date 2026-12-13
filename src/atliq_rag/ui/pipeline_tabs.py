"""The tabs of a pipeline page: documents, sources and jobs."""

from __future__ import annotations

import json
from typing import Annotated, Any

from fastapi import APIRouter, File, Form, Query, Request, Response, UploadFile
from fastapi.responses import HTMLResponse, JSONResponse
from sqlalchemy import select

from atliq_rag.api import sources as api_sources
from atliq_rag.api.schemas import SourceCreate
from atliq_rag.core.auth import UI_KEY
from atliq_rag.core.errors import ApiError, NotFound, ValidationFailed, plain_error
from atliq_rag.core.pagination import decode_cursor, encode_cursor
from atliq_rag.db import repositories as repo
from atliq_rag.db.models import CollectionRow, DocumentRow
from atliq_rag.ingest.documents import parse_metadata_field
from atliq_rag.ingest.sources import apply_rules, validate_rules
from atliq_rag.state import AppState
from atliq_rag.ui.common import Protected, State, load_pipeline
from atliq_rag.ui.render import fragment, toast_header

__all__ = ["jobs_context", "render_tab", "router"]

router = APIRouter(prefix="/ui/pipelines/{ref}", include_in_schema=False, dependencies=[Protected])
PAGE = 25


# ---------------------------------------------------------------------------------------------- documents


async def documents_context(
    state: AppState, row: CollectionRow, *, status: str | None, q: str | None, cursor: str | None
) -> dict[str, Any]:
    before = decode_cursor(cursor)
    async with state.db.session() as session:
        rows = await repo.list_documents(
            session,
            row.id,
            PAGE,
            status=status or None,
            title_contains=(q or "").strip() or None,
            before_id=before if isinstance(before, str) else None,
        )
        counts = await repo.status_counts(session, row.id)
        sources = {s.id: s.name for s in await repo.list_sources(session, row.id, 100)}
    more = len(rows) > PAGE
    items = rows[:PAGE]
    return {
        "row": row,
        "items": items,
        "status": status or "",
        "q": (q or "").strip(),
        "next_cursor": encode_cursor(items[-1].id) if more and items else None,
        "doc_status": counts,
        "doc_total": sum(counts.values()),
        "source_names": sources,
        "max_upload_mb": state.settings.max_upload_mb,
    }


async def jobs_context(state: AppState, row: CollectionRow) -> dict[str, Any]:
    async with state.db.session() as session:
        jobs = await repo.list_jobs(session, UI_KEY, 40, collection_id=row.id)
        sources = {s.id: s.name for s in await repo.list_sources(session, row.id, 100)}
        names: dict[str, str] = {}
        doc_ids = [j.document_id for j in jobs if j.document_id]
        if doc_ids:
            for doc_id, title in (
                await session.execute(
                    select(DocumentRow.id, DocumentRow.title).where(DocumentRow.id.in_(doc_ids))
                )
            ).all():
                names[doc_id] = title
    visible = jobs[:40]
    return {
        "row": row,
        "jobs": visible,
        "active": any(j.status in ("queued", "running") for j in visible),
        "source_names": sources,
        "document_names": names,
    }


async def sources_context(
    state: AppState,
    row: CollectionRow,
    *,
    form: dict[str, Any] | None = None,
    errors: dict[str, str] | None = None,
) -> dict[str, Any]:
    async with state.db.session() as session:
        sources = await repo.list_sources(session, row.id, 100)
    return {
        "row": row,
        "sources": sources[:100],
        "form": form
        or {
            "type": "folder",
            "name": "",
            "path": state.settings.data_dir,
            "include": "",
            "exclude": "",
            "base_url": "",
            "max_pages": 200,
            "max_depth": 3,
            "delete_missing": False,
            "rules_seed": [],
            "defaults_seed": [],
        },
        "errors": errors or {},
        "data_dir": state.settings.data_dir,
    }


async def render_tab(
    request: Request, state: AppState, row: CollectionRow, tab: str, context: dict[str, Any]
) -> str:
    """The HTML of one tab panel (a string, so the page template can include it)."""
    if tab == "documents":
        extra = await documents_context(
            state,
            row,
            status=request.query_params.get("status"),
            q=request.query_params.get("q"),
            cursor=None,
        )
        name = "partials/tab_documents.html"
    elif tab == "sources":
        extra = await sources_context(state, row)
        name = "partials/tab_sources.html"
    else:
        extra = await jobs_context(state, row)
        name = "partials/tab_jobs.html"
    response = fragment(request, name, **{**context, **extra})
    return bytes(response.body).decode("utf-8")


@router.get("/tab/{tab}", response_class=HTMLResponse)
async def tab(request: Request, state: State, ref: str, tab: str) -> Response:
    from atliq_rag.ui.routes import detail_context

    row = await load_pipeline(state, ref)
    context = await detail_context(state, row)
    if tab == "documents":
        extra = await documents_context(
            state,
            row,
            status=request.query_params.get("status"),
            q=request.query_params.get("q"),
            cursor=None,
        )
        return fragment(request, "partials/tab_documents.html", **{**context, **extra})
    if tab == "sources":
        return fragment(
            request, "partials/tab_sources.html", **{**context, **await sources_context(state, row)}
        )
    if tab == "jobs":
        return fragment(request, "partials/tab_jobs.html", **{**context, **await jobs_context(state, row)})
    raise NotFound(f"No tab '{tab}'")


@router.get("/documents", response_class=HTMLResponse)
async def documents_rows(
    request: Request,
    state: State,
    ref: str,
    status: str = "",
    q: str = "",
    cursor: str | None = None,
    list_only: Annotated[str | None, Query()] = None,
) -> Response:
    """The table of documents (filters and "load more" swap this)."""
    row = await load_pipeline(state, ref)
    context = await documents_context(
        state, row, status=status if status in ("processing", "ready", "failed") else None, q=q, cursor=cursor
    )
    name = "partials/document_rows.html" if cursor else "partials/document_table.html"
    return fragment(request, name, **context)


@router.post("/documents")
async def upload(
    state: State,
    ref: str,
    file: Annotated[UploadFile, File()],
    metadata: Annotated[str | None, Form()] = None,
) -> Response:
    """One file of the upload zone (sent by script with a progress bar). Answers JSON."""
    row = await load_pipeline(state, ref)
    try:
        parsed = parse_metadata_field(metadata)
        data = await file.read(state.settings.max_upload_bytes + 1)
        outcome = await state.documents.upload(
            UI_KEY,
            row,
            filename=file.filename or "document",
            declared_type=file.content_type,
            data=data,
            metadata=parsed,
        )
    except ApiError as exc:
        detail = (
            "; ".join(d["message"] for d in exc.details)
            if isinstance(exc.details, list) and exc.details
            else ""
        )
        return JSONResponse(
            {"ok": False, "code": exc.code, "message": exc.message + (f" ({detail})" if detail else "")},
            status_code=exc.status,
        )
    return JSONResponse(
        {
            "ok": True,
            "duplicate": outcome.duplicate,
            "document_id": outcome.document.id,
            "status": outcome.document.status,
        },
        status_code=200 if outcome.duplicate else 202,
    )


@router.get("/documents/{document}", response_class=HTMLResponse)
async def document_drawer(request: Request, state: State, ref: str, document: str) -> Response:
    row = await load_pipeline(state, ref)
    async with state.db.session() as session:
        doc = await repo.get_document(session, row.id, document)
        if doc is None:
            raise NotFound(f"No document '{document}'", code="DOCUMENT_NOT_FOUND")
        chunks = await repo.list_chunks(session, doc.id, 40)
    return fragment(
        request, "partials/document_drawer.html", row=row, doc=doc, chunks=chunks[:40], more=len(chunks) > 40
    )


@router.delete("/documents/{document}")
async def delete_document(state: State, ref: str, document: str) -> Response:
    row = await load_pipeline(state, ref)
    async with state.db.session() as session:
        doc = await repo.get_document(session, row.id, document)
    if doc is None:
        raise NotFound(f"No document '{document}'", code="DOCUMENT_NOT_FOUND")
    await state.documents.delete(doc)
    return Response(status_code=200, headers=toast_header(f"Deleted {doc.title}."))


@router.post("/documents/{document}/reindex", response_class=HTMLResponse)
async def reindex(request: Request, state: State, ref: str, document: str) -> Response:
    row = await load_pipeline(state, ref)
    async with state.db.session() as session:
        doc = await repo.get_document(session, row.id, document)
    if doc is None:
        raise NotFound(f"No document '{document}'", code="DOCUMENT_NOT_FOUND")
    await state.documents.reindex(UI_KEY, row, doc)
    async with state.db.session() as session:
        fresh = await repo.get_document(session, row.id, document)
        sources = {s.id: s.name for s in await repo.list_sources(session, row.id, 100)}
    return fragment(
        request,
        "partials/document_row.html",
        headers=toast_header(f"Reindexing {doc.title}."),
        row=row,
        d=fresh,
        source_names=sources,
    )


# ---------------------------------------------------------------------------------------------- sources


def _lines(value: str) -> list[str]:
    return [part.strip() for chunk in value.splitlines() for part in chunk.split(",") if part.strip()]


@router.get("/sources", response_class=HTMLResponse)
async def sources_tab(request: Request, state: State, ref: str) -> Response:
    row = await load_pipeline(state, ref)
    return fragment(request, "partials/source_list.html", **await sources_context(state, row))


@router.post("/sources", response_class=HTMLResponse)
async def create_source(
    request: Request,
    state: State,
    ref: str,
    type: Annotated[str, Form()] = "folder",
    name: Annotated[str, Form()] = "",
    path: Annotated[str, Form()] = "",
    include: Annotated[str, Form()] = "",
    exclude: Annotated[str, Form()] = "",
    base_url: Annotated[str, Form()] = "",
    max_pages: Annotated[str, Form()] = "200",
    max_depth: Annotated[str, Form()] = "3",
    same_origin: Annotated[str | None, Form()] = "on",
    delete_missing: Annotated[str | None, Form()] = None,
    rules: Annotated[str, Form()] = "[]",
    defaults: Annotated[str, Form()] = "{}",
) -> Response:
    row = await load_pipeline(state, ref)
    try:
        rule_list = json.loads(rules or "[]")
        default_map = json.loads(defaults or "{}")
    except json.JSONDecodeError:
        rule_list, default_map = [], {}
    form: dict[str, Any] = {
        "type": type,
        "name": name.strip(),
        "path": path,
        "include": include,
        "exclude": exclude,
        "base_url": base_url,
        "max_pages": max_pages,
        "max_depth": max_depth,
        "same_origin": same_origin is not None,
        "delete_missing": delete_missing is not None,
        "rules": rule_list,
        "rules_seed": [
            [r.get("path_regex", ""), k, v]
            for r in rule_list
            if isinstance(r, dict)
            for k, v in (r.get("set") or {}).items()
        ],
        "defaults_seed": [[k, ", ".join(v) if isinstance(v, list) else v] for k, v in default_map.items()],
    }
    try:
        if type == "folder":
            config: dict[str, Any] = {
                "path": path.strip(),
                "include": _lines(include) or ["*"],
                "exclude": _lines(exclude),
            }
        else:
            try:
                config = {
                    "base_url": base_url.strip(),
                    "max_pages": int(max_pages),
                    "max_depth": int(max_depth),
                    "same_origin": same_origin is not None,
                    "include": _lines(include),
                }
            except ValueError:
                raise ValidationFailed.field("config.max_pages", "Enter whole numbers") from None
        normalized = {
            k: ([x.strip() for x in v.split(",") if x.strip()] if isinstance(v, str) and "," in v else v)
            for k, v in default_map.items()
        }
        body = SourceCreate(
            type=type,
            name=name.strip(),
            config=config,
            metadata_rules=rule_list,
            metadata_defaults=normalized,
            delete_missing=delete_missing is not None,
        )
        await api_sources.create_source(ref, body, state, UI_KEY)
    except (ValidationFailed, ApiError) as exc:
        errors: dict[str, str] = {}
        if isinstance(exc.details, list):
            for detail in exc.details:
                errors.setdefault(
                    str(detail["field"]).replace("config.", "").split("[")[0].split(".")[0], detail["message"]
                )
        else:
            errors["form"] = exc.message
        if exc.code == "SOURCE_EXISTS":
            errors = {"name": exc.message}
        context = await sources_context(state, row, form=form, errors=errors or {"form": exc.message})
        return fragment(request, "partials/source_list.html", status_code=422, open_form=True, **context)
    context = await sources_context(state, row)
    return fragment(
        request,
        "partials/source_list.html",
        headers=toast_header(f"Source {name.strip()} created."),
        **context,
    )


@router.post("/sources/test-rule", response_class=HTMLResponse)
async def test_rule(
    request: Request, ref: str, sample: Annotated[str, Form()] = "", rules: Annotated[str, Form()] = "[]"
) -> Response:
    path = sample
    try:
        parsed = validate_rules(json.loads(rules or "[]"))
        found = apply_rules(parsed, path.strip()) if parsed else {}
        error = None
    except (ValidationFailed, json.JSONDecodeError) as exc:
        found, error = {}, (exc.message if isinstance(exc, ValidationFailed) else "The rules are not valid")
        if isinstance(exc, ValidationFailed) and exc.details:
            error = exc.details[0]["message"]
    return fragment(
        request,
        "partials/rule_result.html",
        found=found,
        error=error,
        path=path.strip(),
        has_rules=bool(rules and rules != "[]"),
    )


@router.post("/sources/{source}/sync", response_class=HTMLResponse)
async def sync_source(request: Request, state: State, ref: str, source: str) -> Response:
    from atliq_rag.ui.routes import detail_context

    row = await load_pipeline(state, ref)
    await api_sources.sync_source(ref, source, state, UI_KEY)
    context = await detail_context(state, row)
    return fragment(
        request,
        "partials/tab_jobs.html",
        headers={
            **toast_header("Sync queued."),
            "HX-Push-Url": request.app.state.settings.url(f"/ui/pipelines/{row.id}?tab=jobs"),
        },
        **{**context, **await jobs_context(state, row)},
    )


@router.delete("/sources/{source}", response_class=HTMLResponse)
async def delete_source(request: Request, state: State, ref: str, source: str) -> Response:
    row = await load_pipeline(state, ref)
    await api_sources.delete_source(ref, source, state, UI_KEY)
    return fragment(
        request,
        "partials/source_list.html",
        headers=toast_header("Source deleted. Its documents stay in the pipeline."),
        **await sources_context(state, row),
    )


# ---------------------------------------------------------------------------------------------- jobs


@router.get("/summary")
async def summary(state: State, ref: str, docs: str = "") -> Response:
    """The counts the page header, stage rail and tab badges show, and the status of the documents named in
    ``docs`` (comma separated ids, at most 50): the page polls this to stay current."""
    row = await load_pipeline(state, ref)
    ids = [d for d in docs.split(",") if d][:50]
    async with state.db.session() as session:
        statuses = await repo.status_counts(session, row.id)
        counts = await repo.collection_counts(session, [row.id])
        jobs = await repo.job_counts(session, row.id)
        sources = await repo.list_sources(session, row.id, 100)
        found = []
        for document_id in ids:
            document = await repo.get_document(session, row.id, document_id)
            if document is not None:
                found.append(document)
    return JSONResponse(
        {
            "documents": counts[row.id][0],
            "chunks": counts[row.id][1],
            "failed": statuses.get("failed", 0),
            "processing": statuses.get("processing", 0),
            "sources": len(sources),
            "jobs_total": sum(jobs.values()),
            "jobs_active": jobs.get("queued", 0) + jobs.get("running", 0),
            "document_status": {d.id: {"status": d.status, "error": plain_error(d.error)} for d in found},
        },
        headers={"Cache-Control": "no-store"},
    )


@router.get("/jobs", response_class=HTMLResponse)
async def jobs_table(request: Request, state: State, ref: str) -> Response:
    row = await load_pipeline(state, ref)
    return fragment(request, "partials/job_table.html", **await jobs_context(state, row))
