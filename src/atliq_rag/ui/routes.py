"""The explorer UI (``/ui``): login, pipelines and their detail pages. The other pages are in sibling modules.

Server-rendered Jinja2 with htmx: ``hx-boost`` navigation, partial swaps, ``HX-Trigger`` toasts. The UI calls the same
functions as the REST API, as an ``admin`` key with every grant, so rules and validation are the API's.
"""

from __future__ import annotations

import json
import re
from typing import Annotated, Any

from fastapi import APIRouter, FastAPI, Form, Header, Query, Request, Response
from fastapi.responses import HTMLResponse, RedirectResponse
from fastapi.staticfiles import StaticFiles

from atliq_rag.api import collections as api_collections
from atliq_rag.api.schemas import CollectionCreate, CollectionPatch
from atliq_rag.config import EMBEDDING_INPUT_LIMIT, Settings
from atliq_rag.core.auth import UI_KEY
from atliq_rag.core.collection_settings import merge_settings
from atliq_rag.core.errors import ApiError, ValidationFailed
from atliq_rag.core.platform import COOKIE as PLATFORM_COOKIE
from atliq_rag.db import repositories as repo
from atliq_rag.db.models import CollectionRow, SourceRow
from atliq_rag.export.builder import ExportTooLarge, build_export, preview_export
from atliq_rag.ingest.chunker import DEFAULT_CHUNK_MAX_TOKENS, DEFAULT_CHUNK_OVERLAP_TOKENS
from atliq_rag.state import AppState
from atliq_rag.ui import admin, labs, pipeline_tabs
from atliq_rag.ui.common import (
    Protected,
    State,
    load_pipeline,
    login_redirect,
    platform_login_target,
    signed_in,
)
from atliq_rag.ui.render import UI_DIR, fragment, page, toast_header
from atliq_rag.ui.session import (
    COOKIE,
    LIFETIME_SECONDS,
    LoginRequired,
    check_credentials,
    issue_cookie,
)
from atliq_rag.ui.snippets import STAGES, snippet_for

__all__ = ["mount_ui"]

public = APIRouter(prefix="/ui", include_in_schema=False)
router = APIRouter(prefix="/ui", include_in_schema=False, dependencies=[Protected])


# ---------------------------------------------------------------------------------------------- login


def _safe_next(value: str | None) -> str:
    return value if value and re.fullmatch(r"/ui(/[A-Za-z0-9_./-]*)?", value) else "/ui/pipelines"


def _settings(request: Request) -> Settings:
    settings: Settings = request.app.state.settings
    return settings


@public.get("", response_class=HTMLResponse)
async def root(request: Request) -> Response:
    return RedirectResponse(_settings(request).url("/ui/pipelines"), status_code=303)


@public.get("/login", response_class=HTMLResponse)
async def login_page(request: Request, next: str | None = None) -> Response:
    settings = _settings(request)
    if signed_in(request):
        return RedirectResponse(settings.url(_safe_next(next)), status_code=303)
    if settings.platform_login_url:  # behind the platform one sign-in serves every product
        return RedirectResponse(
            platform_login_target(settings, settings.url(_safe_next(next))), status_code=303
        )
    return page(request, "login.html", title="Sign in", next=_safe_next(next), error=None, username="")


@public.post("/login", response_class=HTMLResponse)
async def login(
    request: Request,
    username: Annotated[str, Form()] = "",
    password: Annotated[str, Form()] = "",
    next: Annotated[str | None, Form()] = None,
) -> Response:
    settings = _settings(request)
    if (
        settings.platform_login_url
    ):  # one sign-in behind the platform (it throttles attempts and signs out everywhere)
        return RedirectResponse(
            platform_login_target(settings, settings.url(_safe_next(next))), status_code=303
        )
    if not check_credentials(settings, username, password):
        return page(
            request,
            "login.html",
            status_code=401,
            title="Sign in",
            next=_safe_next(next),
            error="That user name and password do not match.",
            username=username,
        )
    response = RedirectResponse(settings.url(_safe_next(next)), status_code=303)
    response.set_cookie(
        COOKIE,
        issue_cookie(settings, username),
        max_age=LIFETIME_SECONDS,
        httponly=True,
        samesite="lax",
        secure=request.url.scheme == "https",
        path=settings.cookie_path,
    )
    return response


@router.post("/logout")
async def logout(request: Request) -> Response:
    settings = _settings(request)
    if settings.platform_login_url:  # the shared sign-in ends here too: same origin, same cookie
        response = Response(status_code=204, headers={"HX-Redirect": settings.platform_login_url})
        response.delete_cookie(PLATFORM_COOKIE, path="/")
    else:
        response = Response(status_code=204, headers={"HX-Redirect": settings.url("/ui/login")})
    response.delete_cookie(COOKIE, path=settings.cookie_path)
    return response


# ---------------------------------------------------------------------------------------------- pipelines


@router.get("/pipelines", response_class=HTMLResponse)
async def pipelines(request: Request, state: State) -> Response:
    async with state.db.session() as session:
        rows = await repo.list_collections(session, UI_KEY, 200)
        counts = await repo.collection_counts(session, [r.id for r in rows])
        today = await repo.usage_today(session, UI_KEY)
    items: list[dict[str, Any]] = [
        {"row": r, "documents": counts[r.id][0], "chunks": counts[r.id][1]} for r in rows
    ]
    stats = {
        "pipelines": len(items),
        "documents": sum(i["documents"] for i in items),
        "chunks": sum(i["chunks"] for i in items),
        "queries_today": today,
    }
    return page(
        request,
        "pipelines.html",
        title="Pipelines",
        active="pipelines",
        items=items,
        stats=stats,
        form=_new_form_defaults(),
        errors={},
        limit=EMBEDDING_INPUT_LIMIT,
    )


def _new_form_defaults() -> dict[str, Any]:
    return {
        "name": "",
        "description": "",
        "chunk_max_tokens": DEFAULT_CHUNK_MAX_TOKENS,
        "chunk_overlap_tokens": DEFAULT_CHUNK_OVERLAP_TOKENS,
        "mode": "hybrid",
        "top_k": 8,
    }


def _location(request: Request, path: str) -> str:
    """``HX-Location``: navigate like a boosted link (no full page reload)."""
    return json.dumps({"path": _settings(request).url(path), "target": "body", "swap": "innerHTML"})


def _errors(exc: ValidationFailed) -> dict[str, str]:
    out: dict[str, str] = {}
    for detail in exc.details or []:
        out.setdefault(str(detail["field"]).split(".")[-1], detail["message"])
    return out


@router.post("/pipelines", response_class=HTMLResponse)
async def create_pipeline(
    request: Request,
    state: State,
    name: Annotated[str, Form()] = "",
    description: Annotated[str, Form()] = "",
    chunk_max_tokens: Annotated[str, Form()] = "",
    chunk_overlap_tokens: Annotated[str, Form()] = "",
    mode: Annotated[str, Form()] = "hybrid",
    top_k: Annotated[str, Form()] = "8",
) -> Response:
    form = {
        "name": name.strip(),
        "description": description.strip(),
        "chunk_max_tokens": chunk_max_tokens,
        "chunk_overlap_tokens": chunk_overlap_tokens,
        "mode": mode,
        "top_k": top_k,
    }
    try:
        numbers = {}
        for field in ("chunk_max_tokens", "chunk_overlap_tokens", "top_k"):
            try:
                numbers[field] = int(form[field])
            except ValueError:
                raise ValidationFailed.field(field, "Enter a whole number") from None
        body = CollectionCreate(
            name=form["name"],
            description=form["description"] or None,
            chunk_max_tokens=numbers["chunk_max_tokens"],
            chunk_overlap_tokens=numbers["chunk_overlap_tokens"],
            settings={"retrieval": {"mode": mode, "top_k": numbers["top_k"]}},
        )
        created = await api_collections.create_collection(body, state, UI_KEY)
    except ValidationFailed as exc:
        return fragment(
            request,
            "partials/new_pipeline_form.html",
            status_code=422,
            form=form,
            errors=_errors(exc),
            limit=EMBEDDING_INPUT_LIMIT,
        )
    except ApiError as exc:
        errors = {"name": exc.message} if exc.code == "COLLECTION_EXISTS" else {"form": exc.message}
        return fragment(
            request,
            "partials/new_pipeline_form.html",
            status_code=exc.status,
            form=form,
            errors=errors,
            limit=EMBEDDING_INPUT_LIMIT,
        )
    return Response(
        status_code=204, headers={"HX-Location": _location(request, f"/ui/pipelines/{created.id}")}
    )


# ---------------------------------------------------------------------------------------------- detail


async def detail_context(state: AppState, row: CollectionRow) -> dict[str, Any]:
    async with state.db.session() as session:
        counts = await repo.collection_counts(session, [row.id])
        sources = await repo.list_sources(session, row.id, 100)
        statuses = await repo.status_counts(session, row.id)
        jobs = await repo.job_counts(session, row.id)
    return {
        "row": row,
        "documents": counts[row.id][0],
        "chunks": counts[row.id][1],
        "sources": sources[:100],
        "doc_status": statuses,
        "job_counts": jobs,
        "jobs_total": sum(jobs.values()),
        "jobs_active": jobs.get("queued", 0) + jobs.get("running", 0),
        "stages": STAGES,
    }


@router.get("/pipelines/{ref}", response_class=HTMLResponse)
async def pipeline_detail(request: Request, state: State, ref: str, tab: str = "documents") -> Response:
    row = await load_pipeline(state, ref)
    tab = tab if tab in ("documents", "sources", "jobs") else "documents"
    context = await detail_context(state, row)
    panel = await pipeline_tabs.render_tab(request, state, row, tab, context)
    return page(
        request, "pipeline.html", title=row.name, active="pipelines", tab=tab, tab_html=panel, **context
    )


@router.delete("/pipelines/{ref}")
async def delete_pipeline(
    request: Request, state: State, ref: str, confirm: Annotated[str, Form()] = ""
) -> Response:
    row = await load_pipeline(state, ref)
    if confirm != row.name:
        raise ValidationFailed.field("confirm", f"Type {row.name} to confirm")
    await api_collections.delete_collection(row.id, state, UI_KEY)
    return Response(
        status_code=204,
        headers={"HX-Location": _location(request, "/ui/pipelines"), **toast_header(f"Deleted {row.name}.")},
    )


# ---------------------------------------------------------------------------------------------- stages


async def stage_context(
    request: Request,
    state: State,
    row: CollectionRow,
    stage: str,
    *,
    values: dict[str, Any] | None = None,
    errors: dict[str, str] | None = None,
) -> dict[str, Any]:
    if stage not in {s.key for s in STAGES}:
        raise ApiError(f"No stage '{stage}'", code="NOT_FOUND", status=404)
    async with state.db.session() as session:
        sources: list[SourceRow] = await repo.list_sources(session, row.id, 100)
        counts = await repo.collection_counts(session, [row.id])
    settings = merge_settings(row.settings, None)
    meta = next(s for s in STAGES if s.key == stage)
    return {
        "row": row,
        "stage": meta,
        "stages": STAGES,
        "sources": sources[:100],
        "documents": counts[row.id][0],
        "chunks": counts[row.id][1],
        "settings_view": settings,
        "values": values or {},
        "errors": errors or {},
        "snippet": snippet_for(
            stage, row, sources[:100], state.settings.effective_parser, state.settings.llm_mode
        ),
        "parser": state.settings.effective_parser,
        "llm_mode": state.settings.llm_mode,
        "llm_model": state.settings.llm_model,
        "embedding_limit": EMBEDDING_INPUT_LIMIT,
    }


@router.get("/pipelines/{ref}/stage/{stage}", response_class=HTMLResponse)
async def stage_panel(request: Request, state: State, ref: str, stage: str) -> Response:
    row = await load_pipeline(state, ref)
    return fragment(request, "partials/stage_panel.html", **await stage_context(request, state, row, stage))


@router.patch("/pipelines/{ref}/settings/{stage}", response_class=HTMLResponse)
async def update_settings(
    request: Request,
    state: State,
    ref: str,
    stage: str,
    mode: Annotated[str | None, Form()] = None,
    top_k: Annotated[str | None, Form()] = None,
    model: Annotated[str | None, Form()] = None,
    instructions: Annotated[str | None, Form()] = None,
    x_undo: Annotated[str | None, Header()] = None,
) -> Response:
    row = await load_pipeline(state, ref)
    before = merge_settings(row.settings, None)
    patch: dict[str, Any]
    values: dict[str, Any]
    undo_values: dict[str, Any]
    if stage == "retrieve":
        values = {"mode": mode or before["retrieval"]["mode"], "top_k": top_k or before["retrieval"]["top_k"]}
        undo_values = dict(before["retrieval"])
        try:
            patch = {"retrieval": {"mode": values["mode"], "top_k": int(values["top_k"])}}
        except ValueError:
            return fragment(
                request,
                "partials/stage_panel.html",
                status_code=422,
                **await stage_context(
                    request, state, row, stage, values=values, errors={"top_k": "Enter a whole number"}
                ),
            )
    elif stage == "answer":
        values = {
            "model": (model if model is not None else before["answer"]["model"]).strip(),
            "instructions": instructions if instructions is not None else before["answer"]["instructions"],
        }
        undo_values = dict(before["answer"])
        patch = {"answer": values}
    else:
        raise ValidationFailed.field("stage", "Only the Retrieve and Answer settings can be changed")
    try:
        updated = await api_collections.update_collection(
            row.id, CollectionPatch(settings=patch), state, UI_KEY
        )
    except ValidationFailed as exc:
        return fragment(
            request,
            "partials/stage_panel.html",
            status_code=422,
            **await stage_context(request, state, row, stage, values=values, errors=_errors(exc)),
        )
    fresh = await load_pipeline(state, updated.id)
    undo = {
        "method": "PATCH",
        "url": request.app.state.settings.url(f"/ui/pipelines/{row.id}/settings/{stage}"),
        "values": undo_values,
        "target": "#stage-panel",
    }
    label = "Retrieval" if stage == "retrieve" else "Answer"
    toast = (
        toast_header(f"Restored the previous {label.lower()} settings.")
        if x_undo
        else toast_header(f"{label} settings saved.", "info", undo=undo)
    )
    return fragment(
        request,
        "partials/stage_panel.html",
        headers=toast,
        **await stage_context(request, state, fresh, stage),
    )


# ---------------------------------------------------------------------------------------------- ingestion and export


@router.post("/pipelines/{ref}/ingest", response_class=HTMLResponse)
async def run_ingestion(request: Request, state: State, ref: str) -> Response:
    row = await load_pipeline(state, ref)
    async with state.db.session() as session:
        sources = await repo.list_sources(session, row.id, 100)
        jobs = [
            await repo.create_job(
                session, collection_id=row.id, kind="source_sync", created_by=UI_KEY.name, source_id=s.id
            )
            for s in sources[:100]
        ]
    state.worker.wake()
    message = (
        f"Queued {len(jobs)} sync job{'s' if len(jobs) != 1 else ''}."
        if jobs
        else "This pipeline has no sources to sync. Add one, or upload documents."
    )
    context = {**await detail_context(state, row), **await pipeline_tabs.jobs_context(state, row)}
    return fragment(
        request,
        "partials/tab_jobs.html",
        headers={
            **toast_header(message, "info" if jobs else "note"),
            "HX-Push-Url": _settings(request).url(f"/ui/pipelines/{row.id}?tab=jobs"),
        },
        **context,
    )


@router.get("/pipelines/{ref}/export", response_class=HTMLResponse)
async def export_dialog(request: Request, state: State, ref: str) -> Response:
    row = await load_pipeline(state, ref)
    return fragment(
        request, "partials/export_dialog.html", row=row, **await _export_files(state, row, False, False)
    )


@router.get("/pipelines/{ref}/export/files", response_class=HTMLResponse)
async def export_files(
    request: Request,
    state: State,
    ref: str,
    include_documents: Annotated[str | None, Query()] = None,
    include_queries: Annotated[str | None, Query()] = None,
) -> Response:
    row = await load_pipeline(state, ref)
    context = await _export_files(state, row, bool(include_documents), bool(include_queries))
    return fragment(request, "partials/export_files.html", row=row, **context)


async def _export_files(
    state: AppState, row: CollectionRow, documents: bool, queries: bool
) -> dict[str, Any]:
    try:
        files = await preview_export(state, row, include_documents=documents, include_queries=queries)
    except ExportTooLarge as exc:
        return {"files": [], "error": exc.message, "include_documents": documents, "include_queries": queries}
    except ApiError as exc:
        return {"files": [], "error": exc.message, "include_documents": documents, "include_queries": queries}
    return {"files": files, "error": None, "include_documents": documents, "include_queries": queries}


@router.get("/pipelines/{ref}/export.zip")
async def export_zip(
    state: State,
    ref: str,
    include_documents: Annotated[str | None, Query()] = None,
    include_queries: Annotated[str | None, Query()] = None,
) -> Response:
    row = await load_pipeline(state, ref)
    archive = await build_export(
        state, row, include_documents=bool(include_documents), include_queries=bool(include_queries)
    )
    return Response(
        archive.zip_bytes,
        media_type="application/zip",
        headers={"Content-Disposition": f'attachment; filename="{row.name}-pipeline.zip"'},
    )


# ---------------------------------------------------------------------------------------------- mounting


def mount_ui(app: FastAPI) -> None:
    @app.get("/", include_in_schema=False)
    async def root(request: Request) -> RedirectResponse:
        """The service address opened in a browser leads to the explorer; the API lives under ``/v1``."""
        return RedirectResponse(_settings(request).url("/ui"), status_code=303)

    app.mount("/ui/static", StaticFiles(directory=str(UI_DIR / "static")), name="ui-static")
    for module_router in (pipeline_tabs.router, labs.router, admin.router, router, public):
        app.include_router(module_router)
    app.add_exception_handler(LoginRequired, login_redirect)  # type: ignore[arg-type]
