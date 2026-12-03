"""The Atliq SDK against the running service: ``atliq.rag.Client`` and ``HostedPipeline`` with a mandatory filter."""

from __future__ import annotations

from pathlib import Path

import pytest
from atliq.agents import Principal
from atliq.errors import ForbiddenError, NotFoundError, ValidationError
from atliq.rag import Client, MandatoryFilters, PipelineContext
from atliq.rag.hooks import MandatoryFilterViolation

from tests.conftest import ADMIN_KEY, EDITOR_KEY, SCOPED_VIEWER_KEY, VIEWER_KEY, Api

pytestmark = pytest.mark.integration


def sdk(api: Api, key: str = ADMIN_KEY) -> Client:
    return Client(base_url="http://test", api_key=key, client=api.http)


async def test_the_client_covers_the_api(api: Api, tmp_path: Path) -> None:
    rag = sdk(api)
    assert (await rag.health())["status"] == "ok"
    assert (await rag.version()).embedding_model == "hash"
    me = await rag.me()
    assert me.name == "root" and me.role == "admin" and me.pipelines == ["*"]
    collection = await rag.collections.create(
        "handbook", description="Docs", settings={"retrieval": {"top_k": 4}}
    )
    assert collection.id.startswith("col_") and collection.settings["retrieval"]["top_k"] == 4
    uploaded = await rag.documents.upload(
        "handbook",
        b"# Policy\n\nRefunds are paid within seven days.",
        filename="policy.md",
        metadata={"allowed_roles": ["public"]},
        external_id="policy.md",
    )
    assert uploaded.duplicate is False and uploaded.job is not None
    job = await rag.jobs.wait(uploaded.job.id, timeout=30, poll_interval=0.05)
    assert job.status == "succeeded"
    again = await rag.documents.upload(
        "handbook", b"# Policy\n\nRefunds are paid within seven days.", filename="policy.md"
    )
    assert again.duplicate is True and again.job is None
    documents = await rag.documents.list("handbook", status="ready", filters={"allowed_roles": "public"})
    assert [d.external_id for d in documents.items] == ["policy.md"]
    chunks = await rag.documents.chunks("handbook", uploaded.document.id)
    assert chunks.items and chunks.items[0].text.startswith("Refunds")
    result = await rag.query("handbook", "refund seven days", top_k=2, mode="hybrid")
    assert result.hits and result.hits[0].citation == uploaded.document.id and result.hits[0].ranks
    answer = await rag.answer("handbook", "How fast are refunds paid?")
    assert answer.answer.endswith("[1]") and answer.citations[0].marker == 1 and answer.hits
    updated = await rag.collections.update(collection.id, description="Changed")
    assert updated.description == "Changed"
    assert [k.name for k in await rag.keys.list()][0] == "root"
    await rag.keys.reload()
    assert (await rag.queries.list()).items
    exported = await rag.collections.export("handbook", dest=tmp_path / "project", include_documents=True)
    assert exported[:2] == b"PK" and (tmp_path / "project" / "spec" / "pipeline.yaml").is_file()
    await rag.collections.delete("handbook")
    with pytest.raises(NotFoundError):
        await rag.collections.get(collection.id)


async def test_errors_map_to_sdk_exceptions(api: Api) -> None:
    await api.create_collection("docs")
    viewer = sdk(api, VIEWER_KEY)
    with pytest.raises(ForbiddenError) as forbidden:
        await viewer.documents.upload("docs", b"x", filename="a.md")
    assert forbidden.value.required_role == "editor"
    with pytest.raises(ValidationError) as invalid:
        await sdk(api).query("docs", "x", filters={"a": 1})
    assert invalid.value.details
    with pytest.raises(NotFoundError):
        await sdk(api, SCOPED_VIEWER_KEY).query("nowhere", "x")


async def test_hosted_pipeline_with_a_mandatory_filter(api: Api) -> None:
    rag = sdk(api, EDITOR_KEY)
    await api.create_collection("docs")
    pipe = rag.pipeline("docs")
    await pipe.ingest(
        b"# Trips\n\nTravellers may cancel within 14 days.",
        filename="t.md",
        external_id="t.md",
        metadata={"allowed_roles": ["traveller"]},
    )
    await pipe.ingest(
        b"# Agents\n\nSupport agents may cancel any trip and waive fees.",
        filename="a.md",
        external_id="a.md",
        metadata={"allowed_roles": ["support_agent"]},
    )
    await pipe.ingest(
        b"# Public\n\nRefunds take seven days to cancel a trip.",
        filename="p.md",
        external_id="p.md",
        metadata={"allowed_roles": ["public"]},
    )
    await api.state.worker.drain()

    pipe.hooks.pre_query.append(
        MandatoryFilters(lambda ctx: {"allowed_roles": {"any_of": [*ctx.principal.roles, "public"]}})
    )
    traveller = PipelineContext(principal=Principal("u7", roles=["traveller"]))
    result = await pipe.query("cancel a trip", ctx=traveller)
    assert {h.metadata["source"] for h in result.hits} == {
        "t.md",
        "p.md",
    }  # the agent-only document never comes back
    answer = await pipe.answer("how can a trip be cancelled", ctx=traveller)
    assert answer.hits and all(h.metadata["source"] != "a.md" for h in answer.hits)
    agent = PipelineContext(principal=Principal("u9", roles=["support_agent"]))
    assert {h.metadata["source"] for h in (await pipe.query("cancel a trip", ctx=agent)).hits} == {
        "a.md",
        "p.md",
    }
    with pytest.raises(MandatoryFilterViolation):  # the caller cannot widen the filter
        await pipe.query("cancel", filters={"allowed_roles": {"any_of": ["support_agent"]}}, ctx=traveller)
    with pytest.raises(Exception):  # no principal: the query never runs unfiltered
        await pipe.query("cancel a trip", ctx=PipelineContext())
