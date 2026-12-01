"""Pure ASGI middleware: request ids, trace context, and the JSON request log."""

from __future__ import annotations

import logging
import re
import time
from typing import Any

from starlette.datastructures import Headers, MutableHeaders
from starlette.types import ASGIApp, Message, Receive, Scope, Send

from atliq_rag.core.ids import new_request_id
from atliq_rag.telemetry.logging import request_state
from atliq_rag.telemetry.tracing import attached_trace_context

__all__ = ["RequestContextMiddleware"]

log = logging.getLogger("atliq_rag.request")
_SAFE_ID = re.compile(r"^[A-Za-z0-9._-]{1,64}$")
_QUIET_PREFIXES = ("/ui/static/", "/health")


class RequestContextMiddleware:
    """Gives every request an id (``X-Request-Id``), honours an incoming ``traceparent`` so spans continue the
    caller's trace, and writes one JSON log line per request."""

    def __init__(self, app: ASGIApp) -> None:
        self.app = app

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        if scope["type"] != "http":
            await self.app(scope, receive, send)
            return
        headers = Headers(scope=scope)
        incoming = headers.get("x-request-id", "")
        request_id = incoming if _SAFE_ID.match(incoming) else new_request_id()
        holder: dict[str, Any] = {"request_id": request_id, "key_name": None}
        scope.setdefault("state", {})["request_id"] = request_id
        token = request_state.set(holder)
        started = time.perf_counter()
        status = 500

        async def send_with_id(message: Message) -> None:
            nonlocal status
            if message["type"] == "http.response.start":
                status = int(message["status"])
                MutableHeaders(scope=message)["X-Request-Id"] = request_id
            await send(message)

        carrier = {k: headers[k] for k in ("traceparent", "tracestate") if k in headers}
        try:
            with attached_trace_context(carrier):
                await self.app(scope, receive, send_with_id)
        finally:
            path = scope.get("path", "")
            level = logging.DEBUG if path.startswith(_QUIET_PREFIXES) else logging.INFO
            log.log(
                level,
                "request",
                extra={
                    "kind": "request",
                    "request_id": request_id,
                    "method": scope.get("method"),
                    "path": path,
                    "status": status,
                    "duration_ms": round((time.perf_counter() - started) * 1000, 1),
                    "key_name": holder.get("key_name"),
                },
            )
            request_state.reset(token)
