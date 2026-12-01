"""One engine ``Pipeline`` per collection, built from the collection's row and the service's settings.

The service does not reimplement the engine: ingestion, retrieval and answers call the SDK's ``Pipeline`` and
``PgVectorIndex`` (shared tables, reciprocal rank fusion, filters, citations). Pipelines are cached by
collection id and share one embedder, one parser and one connection pool.
"""

from __future__ import annotations

import asyncio
from typing import Any

from atliq.rag import HybridRetriever, NumberedCitationAnswerer, PgVectorIndex, Pipeline

from atliq_rag.config import Settings
from atliq_rag.core.errors import Conflict
from atliq_rag.db.models import CollectionRow
from atliq_rag.db.session import Database
from atliq_rag.ingest.chunker import build_chunker
from atliq_rag.ingest.embedder import build_embedder
from atliq_rag.ingest.parsers import build_parser

__all__ = ["PipelineFactory"]


class PipelineFactory:
    def __init__(self, settings: Settings, db: Database, *, embedder: Any = None, parser: Any = None) -> None:
        self._settings = settings
        self._db = db
        self.embedder = embedder or build_embedder(settings)
        self.parser = parser or build_parser(settings)
        self._cache: dict[str, Pipeline] = {}
        self._lock: asyncio.Lock | None = None

    def check_model(self, row: CollectionRow) -> None:
        """A collection is searched with the model it was indexed with: refuse a configuration mismatch."""
        configured = self._settings.embedding_model_name
        if row.embedding_model != configured:
            raise Conflict(
                f"Collection '{row.name}' was indexed with the embedding model '{row.embedding_model}' but the service "
                f"is configured with '{configured}'. Set EMBEDDING_MODEL back, or create a new collection and re-ingest.",
                code="EMBEDDING_MODEL_MISMATCH",
            )

    async def for_collection(self, row: CollectionRow) -> Pipeline:
        self.check_model(row)
        cached = self._cache.get(row.id)
        if cached is not None:
            return cached
        if self._lock is None:
            self._lock = asyncio.Lock()
        async with self._lock:
            cached = self._cache.get(row.id)
            if cached is not None:
                return cached
            pipeline = Pipeline(
                row.name,
                embedder=self.embedder,
                index=PgVectorIndex(
                    collection=row.name,
                    pool=await self._db.pool(),
                    create_schema=False,
                    dimensions=row.embedding_dim,
                    embedding_model=row.embedding_model,
                    chunk_max_tokens=row.chunk_max_tokens,
                    chunk_overlap_tokens=row.chunk_overlap_tokens,
                ),
                parser=self.parser,
                chunker=build_chunker(row.chunk_max_tokens, row.chunk_overlap_tokens),
                retriever=HybridRetriever(top_k=8),
                answerer=NumberedCitationAnswerer(capture_content=self._settings.otel_capture_content),
                description=row.description or "",
                capture_content=self._settings.otel_capture_content,
            )
            await pipeline.setup()
            self._cache[row.id] = pipeline
            return pipeline

    def forget(self, collection_id: str) -> None:
        """Drop a collection's pipeline (after it was deleted)."""
        self._cache.pop(collection_id, None)

    async def warm_up(self) -> None:
        """Load the embedding model (the first use of fastembed reads the model files)."""
        ensure = getattr(self.embedder, "ensure_setup", None)
        if ensure is not None:
            await ensure()

    async def close(self) -> None:
        self._cache.clear()
