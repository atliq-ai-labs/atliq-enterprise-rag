"""The answer prompt is defined by the engine (``NumberedCitationAnswerer``); this module re-exports its pieces and
parses an excerpt block back out of a prompt (the stub model uses that)."""

from __future__ import annotations

import re

from atliq.rag.stages.answer import REFUSAL_TEXT, SYSTEM_PROMPT, excerpt_label

__all__ = ["REFUSAL_TEXT", "SYSTEM_PROMPT", "excerpt_label", "first_excerpt"]

_FIRST = re.compile(
    r"^\[1\](?: \([^)\n]*\))? (?P<text>.*?)(?=\n\[\d+\](?: \(|\s)|\nQuestion: |\Z)", re.DOTALL | re.MULTILINE
)


def first_excerpt(prompt: str) -> str | None:
    """The text of excerpt ``[1]`` in a user message built by the answerer, or ``None``."""
    match = _FIRST.search(prompt)
    return match.group("text").strip() if match else None
