"""The application: ``atliq_rag.main:app`` (Uvicorn), ``python -m atliq_rag.main --dump-openapi``."""

from __future__ import annotations

import argparse
import asyncio
import json
import logging
import sys
from collections.abc import AsyncIterator
from contextlib import AsyncExitStack, asynccontextmanager
from typing import Any

from fastapi import FastAPI, Request
from fastapi.exceptions import RequestValidationError
from fastapi.responses import HTMLResponse, JSONResponse, Response
from starlette.exceptions import HTTPException as StarletteHTTPException

from atliq_rag import __version__
from atliq_rag.api import collections, documents, jobs, query, sources, system
from atliq_rag.api.middleware import BasePathMiddleware, RequestContextMiddleware
from atliq_rag.config import Settings, SettingsError
from atliq_rag.core.auth import KeyFileError, KeyStore, bearer_token
from atliq_rag.core.errors import ApiError, InvalidApiKey
from atliq_rag.core.ids import new_request_id
from atliq_rag.core.platform import request_principal
from atliq_rag.db.session import Database, ensure_selector_event_loop
from atliq_rag.ingest.blobs import BlobStore
from atliq_rag.ingest.documents import DocumentService
from atliq_rag.ingest.pipelines import PipelineFactory
from atliq_rag.ingest.worker import IngestWorker
from atliq_rag.llm.client import LlmProvider
from atliq_rag.retrieval.service import RetrievalService
from atliq_rag.state import AppState
from atliq_rag.telemetry.logging import configure_logging
from atliq_rag.telemetry.tracing import setup_tracing, shutdown_tracing

__all__ = ["app", "build_state", "cli", "create_app"]

log = logging.getLogger("atliq_rag")

DESCRIPTION = """
Atliq Enterprise RAG ingests documents from uploads, mounted folders and crawlable sites, splits and embeds them, and
serves hybrid (vector plus keyword) retrieval with metadata filters and citations. It can also draft a cited answer with a
language model.

**Authentication.** Send `Authorization: Bearer <api key>`. Keys identify services, never end users; every key has a role
(`viewer`, `editor`, `admin`) and a list of pipeline grants. `/health` is the only unauthenticated API path; this
reference (`/docs` and `/openapi.json`) is public documentation and carries no data.

**Collections and pipelines.** The API resource is the *collection*; the console calls the same object a *pipeline*.

**Known limitations.** No structured or graph retrieval; no end-user authentication (access below the pipeline level is
expressed in document metadata and enforced by the filters of a trusted caller); filters are equality and any-of only; no
reranking stage; no document versioning; light parsing by default (no OCR); two connectors (folder and crawl, plus
uploads); customization runs in the client; single node.
"""

TAGS = [
    {"name": "system", "description": "Health and version."},
    {"name": "keys", "description": "API key definitions (read-only) and reload."},
    {"name": "collections", "description": "Collections (pipelines) and project export."},
    {"name": "documents", "description": "Uploads, documents and chunks."},
    {"name": "sources", "description": "Folder and crawl sources."},
    {"name": "jobs", "description": "Background ingestion jobs."},
    {"name": "query", "description": "Retrieval, cited answers and the query log."},
    {"name": "mcp", "description": "The Model Context Protocol endpoint."},
]


def build_state(settings: Settings, *, llm: Any = None, keys: KeyStore | None = None) -> AppState:
    """Wire the service's objects. Nothing connects until the application starts."""
    db = Database(settings.sqlalchemy_url, settings.dsn)
    blobs = BlobStore(settings.blobs_path)
    provider = llm or LlmProvider(settings)
    pipelines = PipelineFactory(settings, db)
    worker = IngestWorker(db, pipelines, blobs, settings)
    return AppState(
        settings=settings,
        db=db,
        keys=keys or KeyStore(settings.api_keys_file, settings.api_keys),
        blobs=blobs,
        llm=provider,
        pipelines=pipelines,
        retrieval=RetrievalService(db, pipelines, provider),
        documents=DocumentService(db, blobs, settings, worker.wake),
        worker=worker,
    )


def _error_response(request: Request, exc: ApiError) -> JSONResponse:
    request_id = getattr(request.state, "request_id", None) or new_request_id()
    return JSONResponse(exc.body(request_id), status_code=exc.status, headers=exc.headers)


def _install_error_handlers(app: FastAPI) -> None:
    @app.exception_handler(ApiError)
    async def api_error(request: Request, exc: ApiError) -> Response:
        if request.url.path.startswith("/ui"):
            from atliq_rag.ui.common import ui_error

            return ui_error(request, exc)
        return _error_response(request, exc)

    @app.exception_handler(RequestValidationError)
    async def validation_error(request: Request, exc: RequestValidationError) -> Response:
        if request.url.path.startswith(("/v1/", "/mcp")):
            # the body is parsed before the key dependency runs: a caller without a valid key still gets 401
            state = getattr(request.app.state, "rag", None)
            token = bearer_token(request.headers.get("authorization"))
            cookie_ok = token is None and request_principal(request) is not None
            if state is not None and not cookie_ok and state.keys.authenticate(token) is None:
                return _error_response(request, InvalidApiKey())
        details = []
        for err in exc.errors():
            loc = [str(p) for p in err.get("loc", ()) if p not in ("body", "query", "path", "form")]
            details.append({"field": ".".join(loc), "message": str(err.get("msg", "invalid"))})
        error = ApiError("Request validation failed", code="VALIDATION_ERROR", status=422, details=details)
        if request.url.path.startswith("/ui"):
            from atliq_rag.ui.common import ui_error

            return ui_error(request, error)
        return _error_response(request, error)

    @app.exception_handler(StarletteHTTPException)
    async def http_error(request: Request, exc: StarletteHTTPException) -> Response:
        codes = {
            400: "BAD_REQUEST",
            401: "INVALID_API_KEY",
            403: "FORBIDDEN",
            404: "NOT_FOUND",
            405: "METHOD_NOT_ALLOWED",
            413: "PAYLOAD_TOO_LARGE",
        }
        error = ApiError(
            str(exc.detail) if exc.detail else "Error",
            code=codes.get(exc.status_code, "HTTP_ERROR"),
            status=exc.status_code,
            headers=dict(exc.headers or {}),
        )
        if request.url.path.startswith("/ui") and not request.url.path.startswith("/ui/static"):
            from atliq_rag.ui.common import ui_error

            return ui_error(request, error)
        return _error_response(request, error)

    @app.exception_handler(Exception)
    async def unexpected(request: Request, exc: Exception) -> Response:
        log.exception("unhandled error", extra={"path": request.url.path})
        error = ApiError("An unexpected error occurred")
        if request.url.path.startswith("/ui") and not request.url.path.startswith("/ui/static"):
            from atliq_rag.ui.common import ui_error

            request_id = getattr(request.state, "request_id", None) or new_request_id()
            response = ui_error(request, error)
            response.headers["X-Request-Id"] = request_id
            return response
        return _error_response(request, error)


def create_app(settings: Settings | None = None, *, llm: Any = None, keys: KeyStore | None = None) -> FastAPI:
    """The FastAPI application. ``settings`` default to the environment; ``llm`` and ``keys`` replace the language
    model provider and the key store (tests)."""
    settings = settings or Settings.from_env()

    @asynccontextmanager
    async def lifespan(app: FastAPI) -> AsyncIterator[None]:
        configure_logging(settings.log_level)
        state = build_state(settings, llm=llm, keys=keys)
        try:
            state.keys.load()
        except KeyFileError as exc:
            for problem in exc.details:
                log.error(
                    "key file problem", extra={"field": problem["field"], "problem": problem["message"]}
                )
            raise
        setup_tracing(settings)
        app.state.rag = state
        async with AsyncExitStack() as stack:
            from atliq_rag.mcp.server import mcp_lifespan

            await stack.enter_async_context(mcp_lifespan(app))
            await state.worker.start()
            warm: asyncio.Task[None] | None = None
            if not settings.uses_hash_embeddings:
                warm = asyncio.create_task(_warm_up(state), name="warm-up")
            if settings.parser_fallback:
                log.warning(
                    "PARSER=docling is set but the docling package is not installed in this image; "
                    "the light parser reads the documents"
                )
            log.info(
                "started",
                extra={
                    "version": __version__,
                    "embedding_model": settings.embedding_model_name,
                    "parser": settings.effective_parser,
                    "llm_mode": settings.llm_mode,
                },
            )
            try:
                yield
            finally:
                if warm is not None:
                    warm.cancel()
                await state.worker.stop()
                await state.pipelines.close()
                await state.db.close()
                shutdown_tracing()

    app = FastAPI(
        title="Atliq Enterprise RAG API",
        version=__version__,
        description=DESCRIPTION,
        openapi_tags=TAGS,
        redoc_url=None,
        docs_url=None,
        servers=[{"url": settings.base_path}] if settings.base_path else None,
        lifespan=lifespan,
    )
    app.state.settings = settings
    app.add_middleware(RequestContextMiddleware)
    if settings.base_path:
        app.add_middleware(BasePathMiddleware, base_path=settings.base_path)
    _install_error_handlers(app)
    for module in (system, collections, documents, sources, jobs, query):
        app.include_router(module.router)
    from atliq_rag.mcp.server import router as mcp_router
    from atliq_rag.ui.routes import mount_ui

    app.include_router(mcp_router)
    mount_ui(app)
    _add_api_reference(app, settings)
    return app


def _add_api_reference(app: FastAPI, settings: Settings) -> None:
    """The API reference: one self-contained page (nothing is loaded from another host, so it works offline)."""
    from atliq_rag.core.api_reference import api_reference_html

    @app.get("/docs", include_in_schema=False)
    async def api_reference() -> Response:
        page = api_reference_html(
            openapi_url=settings.url("/openapi.json"),
            title=f"{app.title} - API reference",
            name="Atliq Enterprise RAG",
            home_url=settings.platform_link("/") if settings.platform_url else settings.url("/ui/pipelines"),
        )
        return HTMLResponse(page)


async def _warm_up(state: AppState) -> None:
    try:
        await state.pipelines.warm_up()
        log.info("embedding model ready")
    except Exception:
        log.exception("could not load the embedding model")


def _load_default_app() -> FastAPI:
    try:
        return create_app()
    except SettingsError as exc:
        sys.stderr.write(f"configuration error: {exc}\n")
        raise SystemExit(2) from exc


app = _load_default_app()


def cli(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="atliq-rag", description="Atliq Enterprise RAG")
    parser.add_argument("--dump-openapi", action="store_true", help="print the OpenAPI document and exit")
    parser.add_argument("--host", default="0.0.0.0")
    parser.add_argument("--port", type=int, default=8701)
    args = parser.parse_args(argv)
    if args.dump_openapi:
        doc = create_app(Settings()).openapi()
        sys.stdout.write(json.dumps(doc, indent=2, sort_keys=True) + "\n")
        return 0
    return serve(args.host, args.port)


def serve(host: str, port: int) -> int:
    """Run the service with Uvicorn. On Windows psycopg needs the selector event loop."""
    import uvicorn

    configure_logging(app.state.settings.log_level)
    config = uvicorn.Config(app, host=host, port=port, log_config=None, access_log=False)
    server = uvicorn.Server(config)
    if sys.platform == "win32":
        ensure_selector_event_loop()
        asyncio.run(server.serve(), loop_factory=asyncio.SelectorEventLoop)
    else:
        asyncio.run(server.serve())
    return 0


if __name__ == "__main__":
    raise SystemExit(cli())
