"""OpenTelemetry spans and JSON logs."""

from __future__ import annotations

import io
import json
import logging
from collections.abc import Iterator
from typing import Any

import pytest
from opentelemetry import trace
from opentelemetry.sdk.trace import ReadableSpan, TracerProvider
from opentelemetry.sdk.trace.export import SimpleSpanProcessor
from opentelemetry.sdk.trace.export.in_memory_span_exporter import InMemorySpanExporter

from atliq_rag.telemetry.logging import JsonFormatter, request_state
from tests.conftest import ADMIN_KEY, Api

pytestmark = pytest.mark.integration

TRACE_ID = "0af7651916cd43dd8448eb211c80319c"
PARENT_ID = "b7ad6b7169203331"


@pytest.fixture(scope="session")
def exporter() -> InMemorySpanExporter:
    memory = InMemorySpanExporter()
    provider = TracerProvider()
    provider.add_span_processor(SimpleSpanProcessor(memory))
    trace.set_tracer_provider(provider)
    return memory


@pytest.fixture
def spans(exporter: InMemorySpanExporter) -> Iterator[InMemorySpanExporter]:
    exporter.clear()
    yield exporter
    exporter.clear()


def by_name(finished: tuple[ReadableSpan, ...], prefix: str) -> list[ReadableSpan]:
    return [s for s in finished if s.name.startswith(prefix)]


async def test_a_query_produces_a_retrieval_span_with_the_documented_attributes(
    api: Api, spans: InMemorySpanExporter
) -> None:
    created = await api.create_collection("docs")
    await api.ingest("docs", "w.md", content=b"# W\n\nwarranty claims need proof of purchase")
    spans.clear()
    secret = "proof of purchase claims"
    await api.query("docs", secret, top_k=3)
    finished = spans.get_finished_spans()
    (retrieval,) = by_name(finished, "retrieval ")
    assert retrieval.name == "retrieval docs"
    attributes = dict(retrieval.attributes or {})
    assert attributes["gen_ai.operation.name"] == "retrieval"
    assert attributes["gen_ai.data_source.id"] == created["id"]
    assert attributes["gen_ai.retrieval.top_k"] == 3
    by_id = {s.context.span_id: s for s in finished}

    def descends_from_retrieval(span: ReadableSpan) -> bool:
        while span.parent is not None and span.parent.span_id in by_id:
            span = by_id[span.parent.span_id]
            if span.context.span_id == retrieval.context.span_id:
                return True
        return False

    assert {s.name for s in finished if descends_from_retrieval(s)} >= {"embed", "db.query"}
    # query text is recorded only with OTEL_CAPTURE_CONTENT=true
    assert "gen_ai.retrieval.query.text" not in attributes and secret not in json.dumps(attributes)


async def test_content_is_recorded_only_when_capture_is_on(api: Api, spans: InMemorySpanExporter) -> None:
    await api.create_collection("docs")
    await api.ingest("docs", "w.md", content=b"# W\n\nwarranty claims need proof of purchase")
    object.__setattr__(api.state.settings, "otel_capture_content", True)
    api.state.pipelines._cache.clear()  # pipelines are rebuilt with the new setting
    spans.clear()
    await api.query("docs", "proof of purchase")
    (retrieval,) = by_name(spans.get_finished_spans(), "retrieval ")
    assert retrieval.attributes["gen_ai.retrieval.query.text"] == "proof of purchase"  # type: ignore[index]


async def test_an_answer_adds_a_chat_span(api: Api, spans: InMemorySpanExporter) -> None:
    await api.create_collection("docs")
    await api.ingest("docs", "w.md", content=b"# W\n\nwarranty claims need proof of purchase")
    spans.clear()
    await api.post("/v1/collections/docs/answer", json={"question": "what do claims need"})
    finished = spans.get_finished_spans()
    (chat,) = by_name(finished, "chat ")
    assert chat.attributes["gen_ai.operation.name"] == "chat" and chat.name == "chat stub"  # type: ignore[index]
    assert by_name(finished, "retrieval ")


async def test_an_incoming_traceparent_is_continued(api: Api, spans: InMemorySpanExporter) -> None:
    await api.create_collection("docs")
    await api.ingest("docs", "w.md", content=b"# W\n\nwarranty claims need proof of purchase")
    spans.clear()
    await api.post(
        "/v1/collections/docs/query",
        json={"query": "proof of purchase"},
        headers={"traceparent": f"00-{TRACE_ID}-{PARENT_ID}-01"},
    )
    (retrieval,) = by_name(spans.get_finished_spans(), "retrieval ")
    assert format(retrieval.context.trace_id, "032x") == TRACE_ID
    assert retrieval.parent is not None and format(retrieval.parent.span_id, "016x") == PARENT_ID


def test_logs_are_json_with_the_request_fields() -> None:
    stream = io.StringIO()
    handler = logging.StreamHandler(stream)
    handler.setFormatter(JsonFormatter())
    logger = logging.getLogger("atliq_rag.test")
    logger.handlers = [handler]
    logger.propagate = False
    logger.setLevel(logging.INFO)
    logger.info(
        "request",
        extra={
            "kind": "request",
            "request_id": "req_1",
            "method": "GET",
            "path": "/x",
            "status": 200,
            "duration_ms": 1.5,
            "key_name": "root",
        },
    )
    logger.warning("plain message", extra={"job": "job_1"})
    first, second = (json.loads(line) for line in stream.getvalue().splitlines())
    assert set(first) == {
        "ts",
        "level",
        "msg",
        "request_id",
        "method",
        "path",
        "status",
        "duration_ms",
        "key_name",
    }
    assert first["ts"].endswith("Z") and first["level"] == "info" and first["status"] == 200
    assert second["level"] == "warning" and second["msg"] == "plain message" and second["job"] == "job_1"
    token = request_state.set({"request_id": "req_9"})
    try:
        logger.error("inside a request")
    finally:
        request_state.reset(token)
    assert json.loads(stream.getvalue().splitlines()[-1])["request_id"] == "req_9"


async def test_every_response_carries_a_request_id_and_requests_are_logged(api: Api) -> None:
    stream = io.StringIO()
    handler = logging.StreamHandler(stream)
    handler.setFormatter(JsonFormatter())
    logger = logging.getLogger("atliq_rag.request")
    logger.addHandler(handler)
    try:
        response = await api.get("/v1/me", headers={"X-Request-Id": "client-supplied-1"})
        assert response.headers["x-request-id"] == "client-supplied-1"
        other = await api.get("/v1/me")
        assert other.headers["x-request-id"].startswith("req_")
    finally:
        logger.removeHandler(handler)
    lines: list[dict[str, Any]] = [json.loads(line) for line in stream.getvalue().splitlines()]
    requests = [entry for entry in lines if entry.get("msg") == "request" and entry.get("path") == "/v1/me"]
    assert requests and {
        "ts",
        "level",
        "request_id",
        "method",
        "path",
        "status",
        "duration_ms",
        "key_name",
    } <= set(requests[0])
    assert requests[0]["key_name"] == "root" and requests[0]["request_id"] == "client-supplied-1"
    assert ADMIN_KEY not in json.dumps(lines)
