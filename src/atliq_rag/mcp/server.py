"""The MCP server: ``POST /mcp`` over Streamable HTTP, built on the official Python MCP SDK.

The SDK implements protocol revision 2026-07-28 (every request carries its protocol version in ``_meta``;
``server/discover`` advertises capabilities) and accepts 2025-11-25 clients. This module adds what the SDK does not
know about: bearer authentication with the key file's roles and pipeline grants, the filters of 7.1, the query log
and trace-context propagation from ``_meta.traceparent``.

Two tools: ``search`` and ``list_collections``. Both return structured content and a text rendering.
"""

from __future__ import annotations

import contextlib
import contextvars
import json
import logging
from collections.abc import AsyncIterator
from typing import Annotated, Any, Literal, Protocol

from fastapi import APIRouter, FastAPI, Request, Response
from mcp.server.mcpserver import Context, MCPServer
from mcp.server.streamable_http_manager import StreamableHTTPSessionManager
from mcp.server.transport_security import TransportSecuritySettings
from mcp_types import CallToolResult, TextContent, ToolAnnotations
from pydantic import Field

from atliq_rag import __version__
from atliq_rag.api.schemas import ErrorResponse
from atliq_rag.core.auth import ApiKey
from atliq_rag.core.errors import ApiError, InvalidApiKey
from atliq_rag.db import repositories as repo
from atliq_rag.state import AppState
from atliq_rag.telemetry.tracing import attached_trace_context

__all__ = ["McpBackend", "build_server", "mcp_lifespan", "render_results", "router"]

log = logging.getLogger("atliq_rag.mcp")

INSTRUCTIONS = (
    "Search the documents of Atliq Enterprise RAG collections. Call list_collections to see the collections you can "
    "use, then search with a collection name or id. Results carry numbered excerpts with citations."
)

#: the authenticated key of the request being served (set before the request reaches the SDK)
_current_key: contextvars.ContextVar[ApiKey | None] = contextvars.ContextVar("atliq_rag_mcp_key", default=None)


class McpBackend(Protocol):
    """What the tools need from the service."""

    async def list_collections(self, key: ApiKey) -> list[dict[str, Any]]: ...

    async def search(
        self, key: ApiKey, collection: str, query: str, top_k: int, filters: dict[str, Any] | None, mode: str | None
    ) -> dict[str, Any]: ...


class AppBackend:
    """The service itself: grants decide what is visible, ``query`` runs the engine and writes the query log."""

    def __init__(self, state: AppState) -> None:
        self._state = state

    async def list_collections(self, key: ApiKey) -> list[dict[str, Any]]:
        async with self._state.db.session() as session:
            rows = await repo.list_collections(session, key, 200)
            counts = await repo.collection_counts(session, [r.id for r in rows[:200]])
        return [
            {"id": r.id, "name": r.name, "description": r.description, "documents": counts[r.id][0]} for r in rows[:200]
        ]

    async def search(
        self, key: ApiKey, collection: str, query: str, top_k: int, filters: dict[str, Any] | None, mode: str | None
    ) -> dict[str, Any]:
        from atliq_rag.api.deps import load_collection

        row = await load_collection(self._state, key, collection)
        return await self._state.retrieval.query(
            key, row, query=query, mode=mode, top_k=top_k, filters=filters, kind="mcp", include_ranks=False
        )


def render_results(response: dict[str, Any]) -> str:
    """The text rendering of a search response: numbered excerpts with their source and citation."""
    results = response.get("results", [])
    if not results:
        return f'No results for "{response.get("query", "")}".'
    lines: list[str] = []
    for n, hit in enumerate(results, start=1):
        where = ", ".join(p for p in (hit.get("title"), f"p. {hit['page']}" if hit.get("page") else None) if p)
        section = f" > {hit['section']}" if hit.get("section") else ""
        text = (hit.get("text") or "").strip()
        lines.append(f"[{n}] ({where}{section}) {text}\n    citation: {hit.get('citation')}")
    return "\n\n".join(lines)


def _error_result(message: str) -> CallToolResult:
    return CallToolResult(content=[TextContent(type="text", text=message)], is_error=True)


def build_server(backend: McpBackend) -> MCPServer:
    """An MCP server with the ``search`` and ``list_collections`` tools over ``backend``."""
    server = MCPServer(name="atliq-rag", title="Atliq Enterprise RAG", instructions=INSTRUCTIONS, version=__version__)

    def caller() -> ApiKey:
        key = _current_key.get()
        if key is None:  # unreachable: the route authenticates before the SDK sees the request
            raise InvalidApiKey()
        return key

    @server.tool(
        name="search",
        title="Search documents",
        description=(
            "Hybrid search over one collection. Returns the best matching excerpts with title, page, section, metadata "
            "and a citation. filters: an object of metadata keys to a string, or to {\"any_of\": [...]} / {\"in\": [...]}."
        ),
        annotations=ToolAnnotations(read_only_hint=True, idempotent_hint=True, open_world_hint=False),
    )
    async def search(
        collection: Annotated[str, Field(description="Collection name or id.")],
        query: Annotated[str, Field(min_length=1, description="What to look for.")],
        ctx: Context,
        top_k: Annotated[int, Field(ge=1, le=20, description="How many results (1 to 20).")] = 5,
        filters: Annotated[dict[str, Any] | None, Field(description="Exact-match metadata filters.")] = None,
        mode: Annotated[Literal["hybrid", "vector", "keyword"] | None, Field(description="Default: the collection's setting.")] = None,
    ) -> CallToolResult:
        key = caller()
        carrier: dict[str, str] = {}
        meta = ctx.request_context.meta
        traceparent = meta.get("traceparent") if meta is not None else None
        if isinstance(traceparent, str):
            carrier["traceparent"] = traceparent
            tracestate = meta.get("tracestate") if meta is not None else None
            if isinstance(tracestate, str):
                carrier["tracestate"] = tracestate
        try:
            with attached_trace_context(carrier):
                response = await backend.search(key, collection, query, top_k, filters, mode)
        except ApiError as exc:
            detail = "; ".join(d.get("message", "") for d in exc.details) if isinstance(exc.details, list) else ""
            return _error_result(f"{exc.code}: {exc.message}" + (f" ({detail})" if detail else ""))
        return CallToolResult(
            content=[TextContent(type="text", text=render_results(response))], structured_content=response
        )

    @server.tool(
        name="list_collections",
        title="List collections",
        description="The collections (pipelines) this key may search, with their document counts.",
        annotations=ToolAnnotations(read_only_hint=True, idempotent_hint=True, open_world_hint=False),
    )
    async def list_collections() -> CallToolResult:
        collections = await backend.list_collections(caller())
        return CallToolResult(
            content=[TextContent(type="text", text=json.dumps(collections, indent=2))],
            structured_content={"collections": collections},
        )

    return server


# ---------------------------------------------------------------------------------------- the HTTP route

router = APIRouter(tags=["mcp"])
_manager: StreamableHTTPSessionManager | None = None


@contextlib.asynccontextmanager
async def mcp_lifespan(app: FastAPI) -> AsyncIterator[None]:
    """Start the SDK's session manager for the lifetime of the application."""
    global _manager
    server = build_server(AppBackend(app.state.rag))
    # The service sits behind its own ingress and every request needs a bearer key, so the SDK's localhost-only
    # DNS-rebinding guard (meant for unauthenticated local servers) is off.
    _manager = StreamableHTTPSessionManager(
        app=server._lowlevel_server,  # noqa: SLF001 - the SDK offers no public accessor for the transport manager
        stateless=True,
        json_response=True,
        security_settings=TransportSecuritySettings(enable_dns_rebinding_protection=False),
    )
    app.state.mcp_server = server
    async with _manager.run():
        try:
            yield
        finally:
            _manager = None


class _Delegate(Response):
    """Hands the raw ASGI call to the SDK once authentication has passed."""

    def __init__(self, key: ApiKey) -> None:
        super().__init__()
        self._key = key

    async def __call__(self, scope: Any, receive: Any, send: Any) -> None:
        if _manager is None:
            raise RuntimeError("the MCP session manager is not running")
        token = _current_key.set(self._key)
        try:
            await _manager.handle_request(scope, receive, send)
        finally:
            _current_key.reset(token)


@router.post(
    "/mcp",
    summary="MCP over Streamable HTTP",
    response_class=Response,
    include_in_schema=True,
    responses={
        200: {"description": "A JSON-RPC response (`initialize`, `server/discover`, `tools/list`, `tools/call`).", "content": {"application/json": {}}},
        202: {"description": "A notification was accepted."},
        401: {"model": ErrorResponse, "description": "Missing or unknown API key (`INVALID_API_KEY`)."},
    },
)
async def mcp_endpoint(request: Request) -> Response:
    """The Model Context Protocol, revision 2026-07-28 (2025-11-25 clients are accepted), with the same bearer
    authentication, roles and pipeline grants as the REST API. Tools: `search` (collection, query, top_k 1 to 20,
    filters, mode) and `list_collections`. A `traceparent` in `_meta` continues the caller's trace. A viewer key is enough."""
    state: AppState = request.app.state.rag
    credentials = request.headers.get("authorization", "")
    scheme, _, token = credentials.partition(" ")
    key = state.keys.authenticate(token.strip() if scheme.lower() == "bearer" else None)
    if key is None:
        raise InvalidApiKey()
    from atliq_rag.telemetry.logging import request_state

    holder = request_state.get()
    if holder is not None:
        holder["key_name"] = key.name
    return _Delegate(key)
