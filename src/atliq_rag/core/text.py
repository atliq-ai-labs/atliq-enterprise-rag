"""Text rules shared by every entry point."""

from __future__ import annotations

from typing import Any

from atliq_rag.core.errors import ValidationFailed

__all__ = ["SYSTEM_KEYS", "contains_nul", "reject_nul", "reject_system_keys"]

NUL = "\x00"
#: metadata keys the service sets itself on every chunk; a caller cannot supply them
SYSTEM_KEYS = ("doc_id", "title", "source", "content_type")


def contains_nul(value: Any) -> bool:
    """True when a string anywhere inside ``value`` (a key or a value of nested lists and objects) holds NUL."""
    if isinstance(value, str):
        return NUL in value
    if isinstance(value, dict):
        return any(contains_nul(k) or contains_nul(v) for k, v in value.items())
    if isinstance(value, (list, tuple)):
        return any(contains_nul(v) for v in value)
    return False


def reject_nul(value: Any, field: str) -> None:
    """Raise 422 when ``value`` holds a NUL character: PostgreSQL text and JSON cannot store it."""
    if contains_nul(value):
        raise ValidationFailed.field(field, "the NUL character (U+0000) is not allowed")


def reject_system_keys(keys: Any, field: str) -> None:
    """Raise 422 when metadata would set a key that is reserved for the service (``doc_id``, ``title``, ...)."""
    clash = sorted(k for k in keys if k in SYSTEM_KEYS)
    if clash:
        raise ValidationFailed.field(
            f"{field}.{clash[0]}",
            f"'{clash[0]}' is a reserved metadata key (reserved: {', '.join(SYSTEM_KEYS)})",
        )
