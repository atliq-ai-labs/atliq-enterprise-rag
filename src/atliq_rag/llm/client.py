"""The language model behind ``/answer``: an OpenAI-compatible endpoint (``live``) or the stub."""

from __future__ import annotations

from typing import Any

from atliq.agents.models import OpenAICompatible
from atliq.agents.models.base import Model

from atliq_rag.config import Settings
from atliq_rag.llm.stub import StubModel

__all__ = ["LlmProvider"]


class LlmProvider:
    """Hands out a model for a request: the request's ``model`` name, else the collection default, else
    ``LLM_MODEL``. In ``live`` mode the call goes to ``${LLM_BASE_URL}/chat/completions`` with ``LLM_API_KEY``."""

    def __init__(self, settings: Settings, *, timeout_s: float = 60.0) -> None:
        self.mode = settings.llm_mode
        self._base_url = settings.llm_base_url
        self._api_key = settings.llm_api_key
        self._default_model = settings.llm_model
        self._timeout_s = timeout_s

    def resolve_name(self, requested: str | None) -> str:
        """``"default"`` (or no name) means the service's ``LLM_MODEL``."""
        if not requested or requested == "default":
            return self._default_model
        return requested

    def model_for(self, requested: str | None) -> Model:
        name = self.resolve_name(requested)
        if self.mode == "stub":
            return StubModel("stub" if name == "default" else name)
        return OpenAICompatible(
            base_url=self._base_url, api_key=self._api_key or None, model=name, timeout_s=self._timeout_s
        )

    def describe(self) -> dict[str, Any]:
        return {"mode": self.mode, "model": self._default_model}
