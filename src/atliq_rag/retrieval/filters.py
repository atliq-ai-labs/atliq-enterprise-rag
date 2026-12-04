"""Metadata filters as the service accepts them (equality and any-of only, ANDed across keys).

A filter is an object whose keys are metadata keys. A condition is a string, ``{"any_of": [...]}`` or
``{"in": [...]}`` with 1 to 100 strings. Matching is exact and case-sensitive; a list-valued field matches when
it contains the string (or one of the strings). Anything else is rejected with 422 ``VALIDATION_ERROR``: there
are no ranges, negations or OR across keys. The conditions are translated to SQL by the engine
(``metadata -> key ? value`` and ``metadata -> key ?| values``) and applied inside the retrieval query.
"""

from __future__ import annotations

from collections.abc import Mapping
from typing import Any

from atliq.rag.engine.sql import filter_sql

from atliq_rag.core.errors import ValidationFailed
from atliq_rag.core.text import reject_nul

__all__ = ["MAX_FILTER_VALUES", "OPERATORS", "filter_where", "validate_filters"]

MAX_FILTER_VALUES = 100
OPERATORS = ("any_of", "in")


def validate_filters(filters: Any, field: str = "filters") -> dict[str, Any]:
    """Check the shape of ``filters`` and return it unchanged (``{}`` for ``None``). Raises
    :class:`ValidationFailed` with one detail per offending key."""
    if filters is None:
        return {}
    if not isinstance(filters, Mapping):
        raise ValidationFailed.field(field, "filters must be an object of metadata keys to conditions")
    reject_nul(dict(filters), field)
    problems: list[dict[str, str]] = []
    for key, condition in filters.items():
        where = f"{field}.{key}"
        if not isinstance(key, str) or not key:
            problems.append({"field": field, "message": "metadata keys must be non-empty strings"})
        elif isinstance(condition, str):
            continue
        elif isinstance(condition, Mapping):
            problem = _operator_problem(condition)
            if problem:
                problems.append({"field": where, "message": problem})
        else:
            problems.append(
                {
                    "field": where,
                    "message": 'a condition is a string, {"any_of": [...]} or {"in": [...]}; numbers and other types are not supported',
                }
            )
    if problems:
        raise ValidationFailed("Invalid filters", problems)
    return dict(filters)


def _operator_problem(condition: Mapping[str, Any]) -> str | None:
    if len(condition) != 1:
        return 'give exactly one operator: "any_of" or "in"'
    (operator, values), *_ = condition.items()
    if operator not in OPERATORS:
        return (
            f'unknown operator "{operator}"; use "any_of" or "in" (ranges, negation and OR are not supported)'
        )
    if not isinstance(values, list) or not 1 <= len(values) <= MAX_FILTER_VALUES:
        return f'"{operator}" takes a list of 1 to {MAX_FILTER_VALUES} strings'
    if not all(isinstance(v, str) for v in values):
        return f'"{operator}" takes strings only (write "2025", not 2025)'
    return None


def filter_where(filters: Mapping[str, Any] | None, column: str = "metadata") -> tuple[str, list[Any]]:
    """The SQL boolean expression for ``filters`` over a jsonb ``column`` (psycopg ``%s`` placeholders), as the
    engine builds it for retrieval."""
    query = filter_sql(dict(filters or {}), column)
    return query.sql, list(query.params)
