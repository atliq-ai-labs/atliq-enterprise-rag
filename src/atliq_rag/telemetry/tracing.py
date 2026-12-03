"""OpenTelemetry: span export (optional) and trace-context propagation.

The engine emits ``retrieval {collection}`` spans (``gen_ai.operation.name``, ``gen_ai.data_source.id``,
``gen_ai.retrieval.top_k``) with child spans ``embed`` and ``db.query``, and ``chat {model}`` for the language
model call, through the OpenTelemetry API. This module installs an exporter when ``OTEL_EXPORTER_OTLP_ENDPOINT``
is set (otherwise nothing is exported) and continues the caller's trace from a ``traceparent``.
"""

from __future__ import annotations

import logging
from collections.abc import Mapping
from contextlib import contextmanager
from typing import Any

from opentelemetry import context as otel_context
from opentelemetry import propagate, trace

from atliq_rag import __version__
from atliq_rag.config import Settings

__all__ = ["attached_trace_context", "setup_tracing", "shutdown_tracing"]

log = logging.getLogger("atliq_rag.tracing")
_provider: Any = None


def setup_tracing(settings: Settings) -> Any:
    """Install a tracer provider that exports over OTLP/HTTP when an endpoint is configured; returns it (or
    ``None`` when export is off)."""
    global _provider
    if not settings.otlp_endpoint:
        return None
    from opentelemetry.exporter.otlp.proto.http.trace_exporter import OTLPSpanExporter
    from opentelemetry.sdk.resources import Resource
    from opentelemetry.sdk.trace import TracerProvider
    from opentelemetry.sdk.trace.export import BatchSpanProcessor

    endpoint = settings.otlp_endpoint.rstrip("/")
    if not endpoint.endswith("/v1/traces"):
        endpoint += "/v1/traces"
    provider = TracerProvider(
        resource=Resource.create({"service.name": "atliq-rag", "service.version": __version__})
    )
    provider.add_span_processor(BatchSpanProcessor(OTLPSpanExporter(endpoint=endpoint)))
    try:
        trace.set_tracer_provider(provider)
    except Exception:  # pragma: no cover - a provider was already installed by the host process
        log.warning("a tracer provider is already installed; spans use it")
    _provider = provider
    log.info("exporting spans over OTLP", extra={"endpoint": endpoint})
    return provider


def shutdown_tracing() -> None:
    global _provider
    if _provider is not None:
        try:
            _provider.shutdown()
        finally:
            _provider = None


@contextmanager
def attached_trace_context(carrier: Mapping[str, str] | None) -> Any:
    """Continue the trace in ``carrier`` (a ``traceparent`` and optional ``tracestate``) for the block."""
    if not carrier or "traceparent" not in {k.lower() for k in carrier}:
        yield
        return
    ctx = propagate.extract({k.lower(): v for k, v in carrier.items()})
    token = otel_context.attach(ctx)
    try:
        yield
    finally:
        otel_context.detach(token)
