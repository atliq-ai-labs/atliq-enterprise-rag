"""The example corpus end to end: ingestion, retrieval quality, filters on real documents and latency.

With ``EMBEDDING_MODEL=hash`` (the offline stand-in used by the tests) recall measures shared words, not meaning: the same
evaluation (``examples/evaluate.py``) runs against a service that uses the real model."""

from __future__ import annotations

import importlib.util
import json
import statistics
import sys
import time
from pathlib import Path
from types import ModuleType

import pytest
from atliq.rag import Client

from tests.conftest import CORPUS, Api

pytestmark = pytest.mark.integration

EXAMPLES = Path(__file__).resolve().parents[2] / "examples"
QUESTIONS = json.loads((EXAMPLES / "questions.json").read_text(encoding="utf-8"))


def load_evaluate() -> ModuleType:
    spec = importlib.util.spec_from_file_location("evaluate_example", EXAMPLES / "evaluate.py")
    assert spec and spec.loader
    module = importlib.util.module_from_spec(spec)
    sys.modules["evaluate_example"] = module
    spec.loader.exec_module(module)
    return module


@pytest.fixture
async def corpus(api: Api) -> Api:
    object.__setattr__(api.state.settings, "data_dir", str(CORPUS.parent))
    await api.create_collection("handbook")
    source = (
        await api.post(
            "/v1/collections/handbook/sources",
            json={
                "type": "folder",
                "name": "corpus",
                "config": {"path": str(CORPUS)},
                "metadata_defaults": {"allowed_roles": ["staff", "public"]},
            },
        )
    ).json()
    await api.post(f"/v1/collections/handbook/sources/{source['id']}/sync")
    await api.state.worker.drain(timeout=120)
    return api


async def test_the_questions_file_has_the_documented_shape() -> None:
    assert len(QUESTIONS) == 20
    assert all(set(q) == {"id", "question", "expected_documents", "exact_identifier"} for q in QUESTIONS)
    assert sum(1 for q in QUESTIONS if q["exact_identifier"]) >= 6
    names = {p.name for p in CORPUS.iterdir()}
    assert len(names) == 12 and "index.html" in names
    assert all(doc in names for q in QUESTIONS for doc in q["expected_documents"])


async def test_every_corpus_file_reaches_ready_and_reuploading_is_a_duplicate(corpus: Api) -> None:
    documents = (await corpus.get("/v1/collections/handbook/documents", params={"limit": 50})).json()["data"]
    assert len(documents) == 12 and {d["status"] for d in documents} == {"ready"}, [
        d["error"] for d in documents if d["error"]
    ]
    for path in sorted(CORPUS.iterdir()):
        again = await corpus.upload("handbook", path.name)
        assert again.status_code == 200 and again.json()["duplicate"] is True, path.name
    directory = next(d for d in documents if d["external_id"] == "org-directory.xlsx")
    chunks = (
        await corpus.get(
            f"/v1/collections/handbook/documents/{directory['id']}/chunks", params={"limit": 200}
        )
    ).json()["data"]
    assert len(chunks) == 50 and all(c["text"].startswith("Name: ") for c in chunks)
    parts = next(d for d in documents if d["external_id"] == "parts-catalog.xlsx")
    row = (
        await corpus.get(f"/v1/collections/handbook/documents/{parts['id']}/chunks", params={"limit": 1})
    ).json()["data"][0]
    assert row["text"].startswith("Part Number: ") and row["metadata"]["sheet"] == "Parts"


async def test_retrieval_quality_on_the_example_questions(corpus: Api) -> None:
    evaluate = load_evaluate()
    rag = Client(base_url="http://test", api_key="test-admin-key", client=corpus.http)
    report = await evaluate.evaluate(rag, "handbook", QUESTIONS)
    hybrid, vector = report["hybrid"], report["vector"]
    print("\nembedding model: hash", json.dumps(report, indent=2))
    assert hybrid["all"]["recall_at_3"] >= 0.85
    exact = "exact_identifier"
    # on identifiers, the keyword branch is what finds the document: hybrid beats vector-only
    assert hybrid[exact]["recall_at_3"] >= vector[exact]["recall_at_3"]
    assert (hybrid[exact]["recall_at_3"], hybrid[exact]["mrr"]) > (
        vector[exact]["recall_at_3"],
        vector[exact]["mrr"],
    )


async def test_filters_on_real_documents(corpus: Api) -> None:
    await corpus.ingest(
        "handbook",
        "secret.md",
        content=b"# Salaries\n\nThe salary bands are confidential to payroll staff.",
        metadata={"allowed_roles": ["payroll"]},
    )
    everyone = {"allowed_roles": {"any_of": ["staff", "public"]}}
    hits = (await corpus.query("handbook", "salary bands", filters=everyone)).json()["results"]
    assert all("salary bands" not in h["text"] for h in hits)
    payroll = (
        await corpus.query("handbook", "salary bands", filters={"allowed_roles": {"any_of": ["payroll"]}})
    ).json()["results"]
    assert len(payroll) == 1 and "salary bands" in payroll[0]["text"]
    answer = (
        await corpus.post(
            "/v1/collections/handbook/answer",
            json={"question": "What are the salary bands?", "filters": everyone},
        )
    ).json()
    assert all("payroll" not in r["text"] for r in answer["retrieved"])


async def test_hybrid_query_latency_p95_is_under_500_ms(corpus: Api) -> None:
    timings: list[float] = []
    for i in range(60):
        started = time.perf_counter()
        response = await corpus.query("handbook", QUESTIONS[i % len(QUESTIONS)]["question"], top_k=8)
        timings.append((time.perf_counter() - started) * 1000)
        assert response.status_code == 200
    timings.sort()
    p95 = timings[int(len(timings) * 0.95) - 1]
    print(
        f"\nhybrid query latency over {len(timings)} requests: median {statistics.median(timings):.1f} ms, p95 {p95:.1f} ms"
    )
    assert p95 < 500
