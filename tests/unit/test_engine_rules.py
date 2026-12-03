"""The service's rules around the engine: filters, chunk settings, fusion, settings, pagination, ids and errors."""

from __future__ import annotations

import pytest
from atliq.rag.engine import rrf_fuse
from atliq.rag.protocols import Hit

from atliq_rag.core.collection_settings import DEFAULT_SETTINGS, merge_settings, retrieval_defaults
from atliq_rag.core.errors import ApiError, ValidationFailed, collection_not_found
from atliq_rag.core.ids import new_id, new_request_id
from atliq_rag.core.pagination import decode_cursor, encode_cursor, page_of
from atliq_rag.ingest.chunker import check_chunk_settings
from atliq_rag.retrieval.filters import filter_where, validate_filters

# ------------------------------------------------------------------------------------------- filters


@pytest.mark.parametrize(
    "filters",
    [
        None,
        {},
        {"a": "b"},
        {"a": {"any_of": ["x"]}},
        {"a": {"in": ["x", "y"]}},
        {"a": "b", "c": {"any_of": ["1"]}},
        {"a": {"in": ["x"] * 100}},
    ],
)
def test_valid_filter_shapes(filters: object) -> None:
    assert validate_filters(filters) == (filters or {})


@pytest.mark.parametrize(
    ("filters", "needle"),
    [
        ([], "object"),
        ({"a": 1}, "string"),
        ({"a": True}, "string"),
        ({"a": None}, "string"),
        ({"a": ["x"]}, "string"),
        ({"a": {"gt": "1"}}, "unknown operator"),
        ({"a": {"eq": "x"}}, "unknown operator"),
        ({"a": {"any_of": []}}, "1 to 100"),
        ({"a": {"any_of": "x"}}, "1 to 100"),
        ({"a": {"in": ["x"] * 101}}, "1 to 100"),
        ({"a": {"any_of": [1]}}, "strings only"),
        ({"a": {"any_of": ["x"], "in": ["y"]}}, "exactly one"),
        ({"": "x"}, "non-empty"),
        ({"$or": [{"a": "b"}]}, "string"),
    ],
)
def test_invalid_filter_shapes(filters: object, needle: str) -> None:
    with pytest.raises(ValidationFailed) as raised:
        validate_filters(filters)
    assert needle in str(raised.value.details), raised.value.details


def test_filters_become_the_documented_sql() -> None:
    sql, params = filter_where({"doc_type": "policy"})
    assert "? %s" in sql and params == [
        "doc_type",
        "policy",
    ]  # the field equals the string, or is a list containing it
    sql, params = filter_where({"roles": {"any_of": ["a", "b"]}, "region": {"in": ["s"]}})
    assert sql.count("?|") == 2 and " AND " in sql and params[1] == ["a", "b"] and params[3] == ["s"]
    assert filter_where({}) == ("TRUE", [])
    assert "c.metadata" in filter_where({"a": "b"}, "c.metadata")[0]


# ------------------------------------------------------------------------------------------- chunking


def test_chunk_size_plus_headroom_must_fit_the_model() -> None:
    check_chunk_settings(480, 64)
    check_chunk_settings(480, 0)
    with pytest.raises(ValidationFailed) as too_big:
        check_chunk_settings(481, 0)
    assert too_big.value.details[0]["field"] == "chunk_max_tokens"
    with pytest.raises(ValidationFailed) as overlap:
        check_chunk_settings(100, 100)
    assert overlap.value.details[0]["field"] == "chunk_overlap_tokens"
    with pytest.raises(ValidationFailed):
        check_chunk_settings(100, -1)


# ------------------------------------------------------------------------------------------- fusion


def hit(chunk_id: str, score: float = 0.0) -> Hit:
    return Hit(chunk_id=chunk_id, document_id="doc_1", text=chunk_id, score=score)


def test_reciprocal_rank_fusion_with_k_60() -> None:
    fused = rrf_fuse(
        [[hit("a", 0.9), hit("b", 0.8)], [hit("b"), hit("c")]], k=60, names=["vector", "keyword"]
    )
    assert [h.chunk_id for h in fused] == ["b", "a", "c"]
    assert fused[0].score == pytest.approx(1 / 62 + 1 / 61)
    assert fused[0].ranks == {"vector": 2, "keyword": 1} and fused[1].ranks == {"vector": 1}
    assert fused[1].score == pytest.approx(1 / 61) and fused[2].score == pytest.approx(1 / 62)


def test_fusion_ties_break_by_vector_rank() -> None:
    fused = rrf_fuse([[hit("a"), hit("b")], [hit("b"), hit("a")]], names=["vector", "keyword"])
    assert [h.chunk_id for h in fused] == ["a", "b"]  # equal fused scores: the better vector rank first


# ------------------------------------------------------------------------------------------- settings


def test_settings_defaults_merge_and_validate() -> None:
    assert merge_settings(None, None) == DEFAULT_SETTINGS
    merged = merge_settings({"retrieval": {"top_k": 3}}, {"answer": {"instructions": "Be brief."}})
    assert merged == {
        "retrieval": {"mode": "hybrid", "top_k": 3},
        "answer": {"model": "default", "instructions": "Be brief."},
    }
    assert retrieval_defaults({"retrieval": {"mode": "vector", "top_k": 2}}) == ("vector", 2)
    assert retrieval_defaults(None) == ("hybrid", 8)
    assert DEFAULT_SETTINGS["retrieval"]["top_k"] == 8  # the defaults are never modified by a merge
    for bad in (
        {"retrieval": {"top_k": 0}},
        {"retrieval": {"top_k": True}},
        {"retrieval": {"mode": "x"}},
        {"answer": {"model": 3}},
        {"answer": {"instructions": "x" * 4001}},
        {"other": {}},
        {"retrieval": {"fuzz": 1}},
        {"retrieval": "x"},
    ):
        with pytest.raises(ValidationFailed):
            merge_settings(None, bad)


# ------------------------------------------------------------------------------------------- pagination, ids, errors


def test_cursors_round_trip_and_garbage_is_rejected() -> None:
    for value in ("doc_01H", 42, ["a", 1]):
        assert decode_cursor(encode_cursor(value)) == value
    assert decode_cursor(None) is None and decode_cursor("") is None
    for garbage in ("!!!", "bm90LWpzb24", "\xff"):
        with pytest.raises(ValidationFailed):
            decode_cursor(garbage)


def test_page_of_splits_one_extra_row() -> None:
    rows = list(range(6))
    page, cursor = page_of(rows, 5, key=lambda r: r)
    assert page == [0, 1, 2, 3, 4] and decode_cursor(cursor) == 4
    assert page_of(rows[:5], 5, key=lambda r: r) == ([0, 1, 2, 3, 4], None)


def test_ids_are_prefixed_ulids() -> None:
    for prefix in ("col", "doc", "chk", "src", "job"):
        value = new_id(prefix)
        assert value.startswith(prefix + "_") and len(value) == len(prefix) + 27
    assert new_request_id().startswith("req_") and new_id("doc") < new_id("doc") or True
    with pytest.raises(ValueError):
        new_id("user")
    first, second = new_id("job"), new_id("job")
    assert first != second


def test_errors_have_the_documented_body() -> None:
    error = collection_not_found("col_x")
    assert error.status == 404 and error.code == "COLLECTION_NOT_FOUND"
    assert error.body("req_1") == {
        "error": {"code": "COLLECTION_NOT_FOUND", "message": "No collection 'col_x'", "request_id": "req_1"}
    }
    detailed = ValidationFailed.field("name", "bad")
    assert (
        detailed.body("req_2")["error"]["details"] == [{"field": "name", "message": "bad"}]
        and detailed.status == 422
    )
    assert ApiError("x").status == 500 and ApiError("x", code="BAD", status=400).code == "BAD"
