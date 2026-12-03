"""Measure retrieval quality against a running service with the questions in ``questions.json``.

    uv run python examples/evaluate.py --base-url http://localhost:8701 --key rag-admin-key-0001 --collection handbook

For every question it asks for the top 3 results in hybrid mode and in vector-only mode and reports recall at 3
(did a result come from an expected document?) and the mean reciprocal rank, overall and for the questions flagged
``exact_identifier`` (part numbers and clause codes). It works with whichever embedding model the service is
configured with: ``EMBEDDING_MODEL=hash`` is an offline stand-in, so its numbers say little about semantic recall;
run it against a service that uses the real model before drawing conclusions.
"""

from __future__ import annotations

import argparse
import asyncio
import json
import sys
from collections.abc import Sequence
from pathlib import Path
from typing import Any

from atliq.rag import Client

QUESTIONS = Path(__file__).resolve().parent / "questions.json"


def _source(hit: Any) -> str:
    return str((hit.metadata or {}).get("source") or hit.document_title or "")


def score(ranked: Sequence[list[str]], questions: Sequence[dict[str, Any]], k: int = 3) -> dict[str, float]:
    """``recall@k`` and ``mrr`` of ranked document names, one list per question."""
    hits = reciprocal = 0.0
    for sources, question in zip(ranked, questions, strict=True):
        expected = set(question["expected_documents"])
        top = sources[:k]
        hits += 1.0 if expected & set(top) else 0.0
        reciprocal += next((1.0 / (i + 1) for i, s in enumerate(sources) if s in expected), 0.0)
    n = max(len(questions), 1)
    return {
        "recall_at_3": round(hits / n, 3),
        "mrr": round(reciprocal / n, 3),
        "questions": float(len(questions)),
    }


async def evaluate(
    client: Client, collection: str, questions: Sequence[dict[str, Any]]
) -> dict[str, dict[str, dict[str, float]]]:
    """``{mode: {"all": scores, "exact_identifier": scores}}`` for ``hybrid`` and ``vector``."""
    report: dict[str, dict[str, dict[str, float]]] = {}
    exact = [q for q in questions if q["exact_identifier"]]
    for mode in ("hybrid", "vector"):
        ranked: dict[str, list[list[str]]] = {"all": [], "exact": []}
        for q in questions:
            result = await client.query(collection, q["question"], top_k=10, mode=mode)
            sources = [_source(h) for h in result.hits]
            ranked["all"].append(sources)
            if q["exact_identifier"]:
                ranked["exact"].append(sources)
        report[mode] = {
            "all": score(ranked["all"], questions),
            "exact_identifier": score(ranked["exact"], exact),
        }
    return report


async def main(argv: Sequence[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter
    )
    parser.add_argument("--base-url", default="http://localhost:8701")
    parser.add_argument("--key", required=True, help="an API key that may query the collection")
    parser.add_argument("--collection", default="handbook")
    parser.add_argument("--questions", default=str(QUESTIONS))
    args = parser.parse_args(argv)
    questions = json.loads(Path(args.questions).read_text(encoding="utf-8"))
    async with Client(base_url=args.base_url, api_key=args.key) as client:
        version = await client.version()
        report = await evaluate(client, args.collection, questions)
    print(f"embedding model: {version.embedding_model}   questions: {len(questions)}")
    for mode, parts in report.items():
        for label, scores in parts.items():
            print(
                f"{mode:7} {label:17} recall@3={scores['recall_at_3']:.3f}  mrr={scores['mrr']:.3f}  (n={int(scores['questions'])})"
            )
    return 0


if __name__ == "__main__":
    if sys.platform == "win32":
        asyncio.set_event_loop_policy(asyncio.WindowsSelectorEventLoopPolicy())
    raise SystemExit(asyncio.run(main()))
