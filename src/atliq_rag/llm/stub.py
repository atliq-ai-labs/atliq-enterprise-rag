"""A deterministic language model for tests and offline use (``LLM_MODE=stub``)."""

from __future__ import annotations

from collections.abc import AsyncIterator

from atliq.agents.models.base import Message, ModelDelta, ModelResponse, ModelSettings, ToolSpec, Usage
from atliq.rag.util import split_sentences

from atliq_rag.llm.prompts import first_excerpt

__all__ = ["StubModel"]


class StubModel:
    """Answers from the first excerpt: ``According to the first excerpt: <first sentence> [1]``.

    It never calls a network and gives the same answer for the same prompt."""

    def __init__(self, name: str = "stub") -> None:
        self.name = name

    async def request(
        self, messages: list[Message], tools: list[ToolSpec], settings: ModelSettings
    ) -> ModelResponse:
        prompt = next((m.text for m in reversed(messages) if m.role == "user"), "")
        excerpt = first_excerpt(prompt)
        if excerpt:
            sentences = split_sentences(" ".join(excerpt.split()))
            sentence = ""
            for candidate in sentences or [excerpt]:  # a bare heading is joined with the sentence after it
                sentence = f"{sentence} {candidate}".strip()
                if len(sentence.split()) >= 6:
                    break
            text = f"According to the first excerpt: {sentence} [1]"
        else:
            text = "I cannot find this in the excerpts provided."
        sent = " ".join(m.text for m in messages)
        usage = Usage(input_tokens=len(sent.split()), output_tokens=len(text.split()), model_calls=1)
        return ModelResponse(text=text, usage=usage, model=self.name, finish_reason="stop")

    async def stream(
        self, messages: list[Message], tools: list[ToolSpec], settings: ModelSettings
    ) -> AsyncIterator[ModelDelta]:
        response = await self.request(messages, tools, settings)
        yield ModelDelta(text=response.text, usage=response.usage, finish_reason="stop")
