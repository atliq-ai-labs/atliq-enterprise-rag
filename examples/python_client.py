"""A tour of the Enterprise RAG API with the Atliq SDK (`atliq.rag.Client`).

    uv run python examples/python_client.py --base-url http://localhost:8701 --key rag-admin-key-0001

It creates a collection `tour`, uploads two documents, waits for ingestion, queries with and without a filter, asks a
question, and deletes the collection again. It also shows `HostedPipeline` with a `MandatoryFilters` hook: the
pattern for per-user access (documents carry `allowed_roles`; the trusted backend filters on every call).
"""

from __future__ import annotations

import argparse
import asyncio
import sys

from atliq.agents import Principal
from atliq.rag import Client, MandatoryFilters, PipelineContext

TRAVELLER_POLICY = b"# Trips\n\nTravellers may cancel a trip within 14 days of booking for a full refund.\n"
AGENT_NOTES = (
    b"# Support notes\n\nSupport agents may cancel any trip at any time and waive the cancellation fee.\n"
)


async def main(base_url: str, key: str) -> int:
    async with Client(base_url=base_url, api_key=key) as rag:
        me = await rag.me()
        print(f"signed in as {me.name} ({me.role}), pipelines: {', '.join(me.pipelines)}")

        collection = await rag.collections.create("tour", description="API tour")
        try:
            jobs = []
            for name, content, roles in (
                ("trips.md", TRAVELLER_POLICY, ["traveller", "public"]),
                ("agents.md", AGENT_NOTES, ["support_agent"]),
            ):
                uploaded = await rag.documents.upload(
                    collection.id, content, filename=name, external_id=name, metadata={"allowed_roles": roles}
                )
                assert uploaded.job is not None
                jobs.append(uploaded.job.id)
            for job in jobs:
                await rag.jobs.wait(job, timeout=120)
            print("ingested:", [d.title for d in (await rag.documents.list(collection.id)).items])

            result = await rag.query(collection.id, "cancel a trip", top_k=3)
            print("\nunfiltered:")
            for hit in result.hits:
                print(
                    f"  {hit.document_title}: {hit.text.strip()[:70]!r}  ranks={hit.ranks} citation={hit.citation}"
                )

            filtered = await rag.query(
                collection.id, "cancel a trip", filters={"allowed_roles": {"any_of": ["traveller", "public"]}}
            )
            print("\nfor a traveller:", [h.document_title for h in filtered.hits])

            answer = await rag.answer(
                collection.id,
                "Can a traveller cancel a trip?",
                filters={"allowed_roles": {"any_of": ["traveller", "public"]}},
            )
            print("\nanswer:", answer.answer)
            print("citations:", [(c.marker, c.citation) for c in answer.citations])

            # the same rule, enforced by the SDK: the filter cannot be forgotten or overridden by the caller
            pipe = rag.pipeline("tour")
            pipe.hooks.pre_query.append(
                MandatoryFilters(lambda ctx: {"allowed_roles": {"any_of": [*ctx.principal.roles, "public"]}})
            )
            ctx = PipelineContext(principal=Principal("u7", roles=["traveller"]))
            hits = await pipe.query("cancel a trip", ctx=ctx)
            print("\nHostedPipeline with MandatoryFilters:", [h.document_title for h in hits.hits])
        finally:
            await rag.collections.delete(collection.id)
            print("\ndeleted the collection")
    return 0


if __name__ == "__main__":
    parser = argparse.ArgumentParser(
        description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter
    )
    parser.add_argument("--base-url", default="http://localhost:8701")
    parser.add_argument("--key", default="rag-admin-key-0001", help="an admin key with every grant")
    args = parser.parse_args()
    if sys.platform == "win32":
        asyncio.set_event_loop_policy(asyncio.WindowsSelectorEventLoopPolicy())
    raise SystemExit(asyncio.run(main(args.base_url, args.key)))
