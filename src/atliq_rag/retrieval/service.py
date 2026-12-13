"""Query and answer over the engine, with the query log.

``query`` runs the engine's retrieval (vector, keyword or hybrid with reciprocal rank fusion, metadata filters
applied inside the SQL) and ``answer`` follows it with a language model call and numbered citations. Every call
writes a ``query_log`` row.
"""

from __future__ import annotations

import logging
import time
from collections.abc import Mapping
from typing import Any

from atliq.agents.models.base import Usage
from atliq.errors import ConfigurationError, ConnectionFailed, ConnectorError, ModelError, Timeout
from atliq.rag.engine import MAX_TOP_K, MODES
from atliq.rag.protocols import Hit, PipelineContext

from atliq_rag.core.auth import ApiKey
from atliq_rag.core.collection_settings import merge_settings
from atliq_rag.core.errors import LlmUnavailable, ServiceUnavailable, ValidationFailed, failure_text
from atliq_rag.core.text import reject_nul
from atliq_rag.db import repositories as repo
from atliq_rag.db.models import CollectionRow
from atliq_rag.db.session import Database
from atliq_rag.ingest.pipelines import PipelineFactory
from atliq_rag.llm.client import LlmProvider
from atliq_rag.retrieval.filters import validate_filters

__all__ = ["RetrievalService", "hit_to_dict"]

log = logging.getLogger("atliq_rag.retrieval")


def hit_to_dict(hit: Hit, *, include_text: bool = True, ranks: bool = True) -> dict[str, Any]:
    """A retrieved chunk in the shape of the query response (7.3)."""
    out: dict[str, Any] = {
        "chunk_id": hit.chunk_id,
        "document_id": hit.document_id,
        "title": hit.document_title,
        "page": hit.page,
        "section": hit.section,
    }
    if include_text:
        out["text"] = hit.text
    out["score"] = round(float(hit.score), 6)
    if ranks:
        out["ranks"] = dict(hit.ranks)
    out["metadata"] = dict(hit.metadata)
    out["citation"] = hit.citation or hit.document_id
    return out


def _check_request(query: str, mode: str, top_k: int, field: str = "query") -> None:
    reject_nul(query, field)
    problems: list[dict[str, str]] = []
    if not query.strip():
        problems.append({"field": field, "message": f"{field} must not be empty"})
    if mode not in MODES:
        problems.append({"field": "mode", "message": f"mode must be one of {', '.join(MODES)}"})
    if not 1 <= top_k <= MAX_TOP_K:
        problems.append({"field": "top_k", "message": f"top_k must be between 1 and {MAX_TOP_K}"})
    if problems:
        raise ValidationFailed("Invalid request", problems)


def _engine_error(exc: Exception) -> Exception:
    if isinstance(exc, ConnectorError):
        if "pip install" in str(exc):
            log.warning("index component missing", extra={"error": str(exc)[:300]})
            return ServiceUnavailable(f"The index is unavailable. {failure_text(exc)}")
        return ServiceUnavailable(f"The index is unavailable: {exc}")
    return exc


class RetrievalService:
    def __init__(self, db: Database, pipelines: PipelineFactory, llm: LlmProvider) -> None:
        self._db = db
        self._pipelines = pipelines
        self._llm = llm

    async def _log(
        self,
        key: ApiKey,
        row: CollectionRow,
        kind: str,
        *,
        query: str,
        mode: str,
        filters: Mapping[str, Any] | None,
        top_k: int,
        result_count: int | None,
        started: float,
        error: str | None = None,
    ) -> None:
        """Write the query-log row. A failure to log never fails the request."""
        try:
            async with self._db.session() as session:
                await repo.record_query(
                    session,
                    key=key,
                    collection_id=row.id,
                    kind=kind,
                    query=query,
                    mode=mode,
                    filters=dict(filters) if filters else None,
                    top_k=top_k,
                    result_count=result_count,
                    latency_ms=round((time.perf_counter() - started) * 1000),
                    error=error,
                )
        except Exception:
            log.exception("could not write the query log")

    async def query(
        self,
        key: ApiKey,
        row: CollectionRow,
        *,
        query: str,
        mode: str | None = None,
        top_k: int | None = None,
        filters: Mapping[str, Any] | None = None,
        include_text: bool = True,
        kind: str = "query",
        include_ranks: bool = True,
        default_top_k: int | None = None,
    ) -> dict[str, Any]:
        defaults = merge_settings(row.settings, None)["retrieval"]
        mode = mode or str(defaults["mode"])
        top_k = top_k or default_top_k or int(defaults["top_k"])
        _check_request(query, mode, top_k)
        checked = validate_filters(filters)
        pipeline = await self._pipelines.for_collection(row)
        started = time.perf_counter()
        try:
            result = await pipeline.query(
                query,
                top_k=top_k,
                mode=mode,
                filters=checked or None,
                ctx=PipelineContext(metadata={"key": key.name}),
            )
        except (ConnectorError, ConfigurationError) as exc:
            await self._log(
                key,
                row,
                kind,
                query=query,
                mode=mode,
                filters=checked,
                top_k=top_k,
                result_count=None,
                started=started,
                error=str(exc)[:500],
            )
            raise _engine_error(exc) from exc
        took = round((time.perf_counter() - started) * 1000)
        await self._log(
            key,
            row,
            kind,
            query=query,
            mode=mode,
            filters=checked,
            top_k=top_k,
            result_count=len(result.hits),
            started=started,
        )
        return {
            "query": query,
            "mode": mode,
            "results": [hit_to_dict(h, include_text=include_text, ranks=include_ranks) for h in result.hits],
            "took_ms": took,
        }

    async def answer(
        self,
        key: ApiKey,
        row: CollectionRow,
        *,
        question: str,
        mode: str | None = None,
        top_k: int | None = None,
        filters: Mapping[str, Any] | None = None,
        model: str | None = None,
        instructions: str | None = None,
    ) -> dict[str, Any]:
        settings = merge_settings(row.settings, None)
        mode = mode or str(settings["retrieval"]["mode"])
        top_k = top_k or int(settings["retrieval"]["top_k"])
        _check_request(question, mode, top_k, "question")
        checked = validate_filters(filters)
        pipeline = await self._pipelines.for_collection(row)
        llm = self._llm.model_for(model or str(settings["answer"]["model"]))
        extra = instructions if instructions is not None else str(settings["answer"]["instructions"])
        started = time.perf_counter()
        try:
            answer = await pipeline.answer(
                question,
                top_k=top_k,
                mode=mode,
                filters=checked or None,
                model=llm,
                instructions=extra,
                ctx=PipelineContext(metadata={"key": key.name}),
            )
        except (ModelError, Timeout, ConnectionFailed) as exc:
            await self._log(
                key,
                row,
                "answer",
                query=question,
                mode=mode,
                filters=checked,
                top_k=top_k,
                result_count=None,
                started=started,
                error=f"LLM_UNAVAILABLE: {type(exc).__name__}",
            )
            # the upstream's own message may carry its internals, so it goes to the log, not to the caller
            log.warning("language model call failed: %s", exc, extra={"error_type": type(exc).__name__})
            raise LlmUnavailable(
                "The language model endpoint failed; try again or contact the operator"
            ) from exc
        except (ConnectorError, ConfigurationError) as exc:
            await self._log(
                key,
                row,
                "answer",
                query=question,
                mode=mode,
                filters=checked,
                top_k=top_k,
                result_count=None,
                started=started,
                error=str(exc)[:500],
            )
            raise _engine_error(exc) from exc
        took = round((time.perf_counter() - started) * 1000)
        await self._log(
            key,
            row,
            "answer",
            query=question,
            mode=mode,
            filters=checked,
            top_k=top_k,
            result_count=len(answer.hits),
            started=started,
        )
        usage: Usage = answer.usage
        return {
            "answer": answer.answer,
            "citations": [
                {
                    "marker": f"[{c.marker}]",
                    "chunk_id": c.chunk_id,
                    "document_id": c.document_id,
                    "title": c.document_title,
                    "page": c.page,
                    "citation": c.citation or c.document_id,
                }
                for c in answer.citations
            ],
            "retrieved": [hit_to_dict(h) for h in answer.hits],
            "model": None if answer.refused else answer.model,
            "usage": {"prompt_tokens": usage.input_tokens, "completion_tokens": usage.output_tokens},
            "took_ms": took,
        }
