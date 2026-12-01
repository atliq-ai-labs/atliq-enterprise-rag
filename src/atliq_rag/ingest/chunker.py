"""Chunk settings: validation and the chunker of a collection."""

from __future__ import annotations

from atliq.errors import ConfigurationError
from atliq.rag import StructureChunker
from atliq.rag.engine import (
    DEFAULT_CHUNK_MAX_TOKENS,
    DEFAULT_CHUNK_OVERLAP_TOKENS,
    EMBEDDING_HEADROOM_TOKENS,
    validate_chunk_settings,
)

from atliq_rag.config import EMBEDDING_INPUT_LIMIT
from atliq_rag.core.errors import ValidationFailed

__all__ = [
    "DEFAULT_CHUNK_MAX_TOKENS",
    "DEFAULT_CHUNK_OVERLAP_TOKENS",
    "EMBEDDING_HEADROOM_TOKENS",
    "build_chunker",
    "check_chunk_settings",
]


def check_chunk_settings(max_tokens: int, overlap: int) -> None:
    """``chunk_max_tokens + 32`` must not exceed the embedding model's limit of 512, and the overlap must be
    smaller than the chunk. Raises 422 ``VALIDATION_ERROR`` otherwise."""
    try:
        validate_chunk_settings(max_tokens, overlap, EMBEDDING_INPUT_LIMIT)
    except ConfigurationError as exc:
        field = "chunk_overlap_tokens" if "overlap" in str(exc) else "chunk_max_tokens"
        raise ValidationFailed.field(field, str(exc)) from exc


def build_chunker(max_tokens: int, overlap: int) -> StructureChunker:
    return StructureChunker(max_tokens=max_tokens, overlap=overlap)
