"""The embedding model: ``fastembed`` with ``BAAI/bge-small-en-v1.5`` by default, or the offline hash embedder."""

from __future__ import annotations

from typing import Any

from atliq.rag import FastEmbedEmbedder, HashEmbedder

from atliq_rag.config import EMBEDDING_DIMENSIONS, Settings

__all__ = ["build_embedder", "embedder_spec"]


def build_embedder(settings: Settings) -> Any:
    """``EMBEDDING_MODEL=hash`` selects the engine's offline ``HashEmbedder`` (384 dimensions): a documented
    value for tests and local development, not a substitute for a real model. Any other value is a fastembed
    model name and must be 384-dimensional in version 1."""
    if settings.uses_hash_embeddings:
        return HashEmbedder(dimensions=EMBEDDING_DIMENSIONS)
    return FastEmbedEmbedder(settings.embedding_model)


def embedder_spec(embedding_model: str) -> dict[str, Any]:
    """The pipeline-spec entry for the embedder a collection was created with."""
    if embedding_model == "hash":
        return {"type": "hash", "dimensions": EMBEDDING_DIMENSIONS}
    return {"type": "fastembed", "model": embedding_model}
