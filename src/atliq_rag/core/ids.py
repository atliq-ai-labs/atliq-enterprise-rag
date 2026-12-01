"""Prefixed ULIDs (``col_``, ``doc_``, ``chk_``, ``src_``, ``job_``, ``req_``). IDs are opaque to clients."""

from __future__ import annotations

from atliq.rag.util import new_id as _new_id

__all__ = ["PREFIXES", "new_id", "new_request_id"]

PREFIXES = ("col", "doc", "chk", "src", "job", "req")


def new_id(prefix: str) -> str:
    """A new id such as ``col_01J...``. Ids sort by creation time."""
    if prefix not in PREFIXES:
        raise ValueError(f"unknown id prefix {prefix!r}")
    return _new_id(prefix)


def new_request_id() -> str:
    return new_id("req")
