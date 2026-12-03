"""Retrieval, filters, access scoping by metadata, and cited answers."""

from __future__ import annotations

from typing import Any

import pytest
from atliq.agents.models.base import Message, ModelResponse, ModelSettings, ToolSpec, Usage
from atliq.errors import ModelError

from tests.conftest import SCOPED_VIEWER_KEY, Api

pytestmark = pytest.mark.integration


class ScriptedModel:
    """A language model that returns a fixed text and records its prompts."""

    def __init__(self, text: str = "Nothing.", error: Exception | None = None) -> None:
        self.name = "scripted"
        self.text = text
        self.error = error
        self.prompts: list[list[Message]] = []

    async def request(
        self, messages: list[Message], tools: list[ToolSpec], settings: ModelSettings
    ) -> ModelResponse:
        self.prompts.append(messages)
        if self.error:
            raise self.error
        return ModelResponse(text=self.text, usage=Usage(input_tokens=11, output_tokens=3), model=self.name)

    def stream(self, *a: Any, **k: Any) -> Any:  # pragma: no cover - not used
        raise NotImplementedError


def use_model(api: Api, model: ScriptedModel) -> None:
    api.state.llm.model_for = lambda name: model  # type: ignore[method-assign]


async def seed(api: Api) -> None:
    await api.create_collection("docs")
    await api.ingest(
        "docs",
        "traveller.md",
        content=b"# Trips\n\nTravellers may cancel a trip within 14 days for a full refund.",
        metadata={"allowed_roles": ["traveller", "support_agent"], "region": "south", "doc_type": "policy"},
    )
    await api.ingest(
        "docs",
        "agents.md",
        content=b"# Agent notes\n\nSupport agents may cancel any trip for a full refund and waive fees.",
        metadata={"allowed_roles": ["support_agent"], "region": "west", "doc_type": "internal"},
    )
    await api.ingest(
        "docs",
        "public.md",
        content=b"# Public FAQ\n\nA refund takes seven days to reach the traveller account.",
        metadata={"allowed_roles": ["public"], "region": "north", "doc_type": "policy"},
    )


async def sources(api: Api, **body: Any) -> list[str]:
    response = await api.query("docs", "refund trip cancel", **body)
    assert response.status_code == 200, response.text
    return sorted(
        r["metadata"]["source"] if "source" in r["metadata"] else r["title"]
        for r in response.json()["results"]
    )


async def titles(api: Api, **body: Any) -> list[str]:
    response = await api.query("docs", "refund trip cancel", mode="vector", **body)
    assert response.status_code == 200, response.text
    return sorted(r["title"] for r in response.json()["results"])


async def test_query_response_shape(api: Api) -> None:
    await seed(api)
    response = await api.query("docs", "cancel a trip within 14 days")
    assert response.status_code == 200
    body = response.json()
    assert (
        body["query"] == "cancel a trip within 14 days"
        and body["mode"] == "hybrid"
        and isinstance(body["took_ms"], int)
    )
    top = body["results"][0]
    assert set(top) == {
        "chunk_id",
        "document_id",
        "title",
        "page",
        "section",
        "text",
        "score",
        "ranks",
        "metadata",
        "citation",
    }
    assert top["title"] == "Trips" and top["section"] == "Trips" and top["page"] is None
    assert top["citation"] == top["document_id"]  # not paged
    assert set(top["ranks"]) <= {"vector", "keyword"} and top["ranks"]
    assert (
        top["metadata"]["doc_id"] == top["document_id"] and top["metadata"]["content_type"] == "text/markdown"
    )
    omitted = (await api.query("docs", "cancel a trip", include_text=False)).json()["results"][0]
    assert "text" not in omitted


async def test_hybrid_ranks_use_both_branches(api: Api) -> None:
    await seed(api)
    hits = (await api.query("docs", "refund seven days")).json()["results"]
    assert hits[0]["ranks"] == {"vector": 1, "keyword": 1}
    assert hits[0]["score"] == pytest.approx(2 / 61, abs=1e-6)  # reciprocal rank fusion with k = 60


async def test_paged_documents_cite_the_page(api: Api) -> None:

    await api.create_collection("docs")
    await api.ingest("docs", "handbook.pdf")
    hit = (await api.query("docs", "annual leave")).json()["results"][0]
    assert hit["page"] == 1 and hit["citation"] == f"{hit['document_id']}#1"


@pytest.mark.parametrize("mode", ["hybrid", "vector", "keyword"])
async def test_modes_and_top_k(api: Api, mode: str) -> None:
    await seed(api)
    body = (await api.query("docs", "refund", mode=mode, top_k=2)).json()
    assert body["mode"] == mode and 1 <= len(body["results"]) <= 2
    if mode == "vector":
        assert all(set(r["ranks"]) == {"vector"} for r in body["results"])
    if mode == "keyword":
        assert all(set(r["ranks"]) == {"keyword"} for r in body["results"])


@pytest.mark.parametrize("body", [{"top_k": 0}, {"top_k": 51}, {"mode": "fuzzy"}, {"query": ""}])
async def test_invalid_query_requests(api: Api, body: dict[str, Any]) -> None:
    await seed(api)
    payload = {"query": "refund", **body}
    response = await api.post("/v1/collections/docs/query", json=payload)
    assert response.status_code == 422 and response.json()["error"]["code"] == "VALIDATION_ERROR"


async def test_a_string_filter_matches_scalars_and_list_values(api: Api) -> None:
    await seed(api)
    assert await titles(api, filters={"doc_type": "policy"}) == ["Public FAQ", "Trips"]
    assert await titles(api, filters={"allowed_roles": "support_agent"}) == [
        "Agent notes",
        "Trips",
    ]  # list contains the string
    assert await titles(api, filters={"region": "west"}) == ["Agent notes"]
    assert await titles(api, filters={"region": "west", "doc_type": "policy"}) == []  # conditions are ANDed
    assert await titles(api, filters={"region": "WEST"}) == []  # case-sensitive


async def test_any_of_and_in_conditions(api: Api) -> None:
    await seed(api)
    wanted = {"allowed_roles": {"any_of": ["traveller", "public"]}}
    assert await titles(api, filters=wanted) == ["Public FAQ", "Trips"]
    assert await titles(api, filters={"region": {"in": ["south", "north"]}}) == ["Public FAQ", "Trips"]
    assert await titles(api, filters={"region": {"in": ["east"]}}) == []
    empty = await api.query("docs", "refund", filters={"doc_type": "nonexistent"})
    assert empty.status_code == 200 and empty.json()["results"] == []


@pytest.mark.parametrize(
    "filters",
    [
        {"region": 5},
        {"region": {"gt": "a"}},
        {"region": {"any_of": "south"}},
        {"region": {"any_of": []}},
        {"region": {"any_of": [1]}},
        {"region": {"any_of": ["a"], "in": ["b"]}},
        {"region": {"in": ["x"] * 101}},
        {"region": ["south"]},
        {"$or": [{"a": "b"}]},
        {"region": None},
        {"region": {"nested": {"a": "b"}}},
    ],
)
async def test_invalid_filter_shapes_are_rejected(api: Api, filters: dict[str, Any]) -> None:
    await seed(api)
    response = await api.query("docs", "refund", filters=filters)
    assert response.status_code == 422, filters
    assert response.json()["error"]["code"] == "VALIDATION_ERROR"
    assert response.json()["error"]["details"]


async def test_metadata_filters_keep_excluded_documents_out_of_answers(api: Api) -> None:
    await seed(api)
    model = ScriptedModel("Travellers may cancel within 14 days [1].")
    use_model(api, model)
    filters = {"allowed_roles": {"any_of": ["traveller", "public"]}}
    response = await api.post(
        "/v1/collections/docs/answer",
        json={"question": "Which cancellation rules apply?", "filters": filters},
    )
    assert response.status_code == 200
    body = response.json()
    assert body["retrieved"] and all("waive fees" not in r["text"].lower() for r in body["retrieved"])
    sent = model.prompts[0][-1].text
    assert "waive fees" not in sent  # the excluded excerpt never reached the language model
    unfiltered = await api.post(
        "/v1/collections/docs/answer", json={"question": "Which cancellation rules apply?"}
    )
    assert "waive fees" in model.prompts[1][-1].text
    assert unfiltered.status_code == 200


async def test_stub_answer_cites_the_first_excerpt(api: Api) -> None:
    await seed(api)
    body = (
        await api.post(
            "/v1/collections/docs/answer",
            json={"question": "How long does a refund take to reach the traveller account?"},
        )
    ).json()
    assert body["answer"].startswith("According to the first excerpt:") and body["answer"].endswith("[1]")
    assert [c["marker"] for c in body["citations"]] == ["[1]"]
    first = body["retrieved"][0]
    assert (
        body["citations"][0]["chunk_id"] == first["chunk_id"]
        and body["citations"][0]["citation"] == first["citation"]
    )
    assert body["model"] == "stub" and body["usage"]["prompt_tokens"] > 0 and isinstance(body["took_ms"], int)
    assert set(body["citations"][0]) == {"marker", "chunk_id", "document_id", "title", "page", "citation"}


async def test_markers_without_an_excerpt_are_dropped_from_citations(api: Api) -> None:
    await seed(api)
    use_model(api, ScriptedModel("Refunds take a week [2], see also [9] and [0]."))
    body = (await api.post("/v1/collections/docs/answer", json={"question": "refund", "top_k": 3})).json()
    assert [c["marker"] for c in body["citations"]] == ["[2]"]
    assert body["answer"] == "Refunds take a week [2], see also [9] and [0]."  # the text is left unchanged
    assert body["citations"][0]["chunk_id"] == body["retrieved"][1]["chunk_id"]


async def test_the_model_is_not_called_when_nothing_is_retrieved(api: Api) -> None:
    await seed(api)
    model = ScriptedModel("should not be used")
    use_model(api, model)
    body = (
        await api.post(
            "/v1/collections/docs/answer", json={"question": "refund", "filters": {"region": "nowhere"}}
        )
    ).json()
    assert body["answer"] == "I cannot find this in the indexed documents."
    assert body["citations"] == [] and body["retrieved"] == [] and body["model"] is None
    assert model.prompts == []


async def test_answer_prompt_carries_instructions_and_the_numbered_excerpts(api: Api) -> None:
    await seed(api)
    model = ScriptedModel("ok [1]")
    use_model(api, model)
    await api.post(
        "/v1/collections/docs/answer",
        json={"question": "refund", "instructions": "Answer in French.", "top_k": 2},
    )
    system, user = model.prompts[0][0].text, model.prompts[0][1].text
    assert system.startswith("You answer questions using only the numbered excerpts provided.")
    assert system.endswith("\nAnswer in French.")
    assert user.startswith("Excerpts:\n[1] (") and "\n[2] (" in user and user.endswith("\nQuestion: refund")


async def test_collection_answer_defaults_apply(api: Api) -> None:
    created = await api.create_collection(
        "docs", settings={"answer": {"instructions": "Be formal.", "model": "gpt-test"}}
    )
    await api.ingest("docs", "a.md", content=b"# A\n\nrefund text")
    seen: list[str | None] = []
    model = ScriptedModel("ok [1]")

    def pick(name: str | None) -> ScriptedModel:
        seen.append(name)
        return model

    api.state.llm.model_for = pick  # type: ignore[method-assign]
    await api.post(f"/v1/collections/{created['id']}/answer", json={"question": "refund"})
    await api.post(
        f"/v1/collections/{created['id']}/answer",
        json={"question": "refund", "model": "other", "instructions": ""},
    )
    assert seen == ["gpt-test", "other"]
    assert model.prompts[0][0].text.endswith("\nBe formal.")
    assert model.prompts[1][0].text.endswith("Do not use outside knowledge.")


async def test_a_failing_model_endpoint_is_a_502(api: Api) -> None:
    await seed(api)
    use_model(api, ScriptedModel(error=ModelError("upstream said no", status=500)))
    response = await api.post("/v1/collections/docs/answer", json={"question": "refund"})
    assert response.status_code == 502 and response.json()["error"]["code"] == "LLM_UNAVAILABLE"
    log = (await api.get("/v1/queries", params={"kind": "answer"})).json()["data"]
    assert log[0]["error"].startswith("LLM_UNAVAILABLE")


async def test_every_call_writes_a_query_log_row(api: Api) -> None:
    await seed(api)
    await api.query("docs", "refund", filters={"doc_type": "policy"}, top_k=3)
    await api.post("/v1/collections/docs/answer", json={"question": "refund window"})
    await api.query("docs", "refund", key=SCOPED_VIEWER_KEY)
    rows = (await api.get("/v1/queries")).json()["data"]
    assert [r["kind"] for r in rows[:3]] == ["query", "answer", "query"]
    newest, answer, oldest = rows[0], rows[1], rows[2]
    assert newest["key_name"] == "viewer-docs" and newest["role"] == "viewer"
    assert answer["kind"] == "answer" and answer["query"] == "refund window" and answer["result_count"] >= 1
    assert oldest["filters"] == {"doc_type": "policy"} and oldest["top_k"] == 3 and oldest["mode"] == "hybrid"
    assert (
        oldest["latency_ms"] >= 0
        and oldest["ts"].endswith("Z")
        and oldest["collection_id"].startswith("col_")
    )
    only_answers = (await api.get("/v1/queries", params={"kind": "answer"})).json()["data"]
    assert [r["kind"] for r in only_answers] == ["answer"]
    page = (await api.get("/v1/queries", params={"limit": 2})).json()
    assert len(page["data"]) == 2 and page["next_cursor"]
