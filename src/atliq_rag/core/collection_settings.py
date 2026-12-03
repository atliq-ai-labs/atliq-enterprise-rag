"""``collections.settings``: the retrieval and answer defaults shown as the pipeline's Retrieve and Answer stages."""

from __future__ import annotations

import copy
from collections.abc import Mapping
from typing import Any

from atliq.rag.engine import MAX_TOP_K, MODES

from atliq_rag.core.errors import ValidationFailed

__all__ = ["DEFAULT_SETTINGS", "merge_settings", "retrieval_defaults"]

DEFAULT_SETTINGS: dict[str, Any] = {
    "retrieval": {"mode": "hybrid", "top_k": 8},
    "answer": {"model": "default", "instructions": ""},
}

_SECTIONS: dict[str, dict[str, str]] = {
    "retrieval": {"mode": "string", "top_k": "integer"},
    "answer": {"model": "string", "instructions": "string"},
}
MAX_INSTRUCTIONS = 4000


def merge_settings(current: Mapping[str, Any] | None, patch: Mapping[str, Any] | None) -> dict[str, Any]:
    """The settings after applying ``patch`` (a partial document) to ``current``, with the defaults filled in.
    Raises 422 for unknown keys and invalid values."""
    merged: dict[str, Any] = copy.deepcopy(DEFAULT_SETTINGS)
    for section, values in (current or {}).items():
        if section in merged and isinstance(values, Mapping):
            merged[section].update(values)
    problems: list[dict[str, str]] = []
    for section, values in (patch or {}).items():
        where = f"settings.{section}"
        if section not in _SECTIONS:
            problems.append({"field": where, "message": "unknown section; use 'retrieval' or 'answer'"})
            continue
        if not isinstance(values, Mapping):
            problems.append({"field": where, "message": "expected an object"})
            continue
        for key, value in values.items():
            field = f"{where}.{key}"
            if key not in _SECTIONS[section]:
                problems.append(
                    {"field": field, "message": f"unknown setting; use {', '.join(_SECTIONS[section])}"}
                )
                continue
            message = _check(section, key, value)
            if message:
                problems.append({"field": field, "message": message})
            else:
                merged[section][key] = value
    if problems:
        raise ValidationFailed("Invalid settings", problems)
    return merged


def _check(section: str, key: str, value: Any) -> str | None:
    if (section, key) == ("retrieval", "mode"):
        return None if value in MODES else f"mode must be one of {', '.join(MODES)}"
    if (section, key) == ("retrieval", "top_k"):
        ok = isinstance(value, int) and not isinstance(value, bool) and 1 <= value <= MAX_TOP_K
        return None if ok else f"top_k must be an integer between 1 and {MAX_TOP_K}"
    if (section, key) == ("answer", "model"):
        return (
            None if isinstance(value, str) and 1 <= len(value) <= 200 else "model must be a non-empty string"
        )
    if (section, key) == ("answer", "instructions"):
        ok = isinstance(value, str) and len(value) <= MAX_INSTRUCTIONS
        return None if ok else f"instructions must be a string of at most {MAX_INSTRUCTIONS} characters"
    return "invalid"


def retrieval_defaults(settings: Mapping[str, Any] | None) -> tuple[str, int]:
    """``(mode, top_k)`` a query that omits them uses."""
    merged = merge_settings(settings, None)
    return str(merged["retrieval"]["mode"]), int(merged["retrieval"]["top_k"])
