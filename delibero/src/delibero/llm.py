"""LiteLLM and Pydantic AI adapters for Delibero model calls and text embeddings.

Chat completions go through Pydantic AI backed by
``pydantic_ai_litellm.LiteLLMModel``. Text embeddings go through
``litellm.embedding``. Provider API keys (such as ``OPENROUTER_API_KEY`` for
``openrouter/...`` models) are autodetected by LiteLLM from the environment.
"""

from __future__ import annotations

import json
from collections.abc import Mapping, Sequence

import litellm
from pydantic_ai import Agent, RunContext
from pydantic_ai.models import Model
from pydantic_ai_litellm import LiteLLMModel

from delibero.memory import MemoryCallError, MemoryRequest, ScopedBrowser
from delibero.vectorize import Embedded, EmbedError

_SYSTEM_PROMPT = (
    "You summarize a single published conversation turn into JSON with keys "
    "session_id, turn_id, start_at, end_at, session_memory, and user_memories. "
    "Only cite this turn's session_id and turn_id, and only emit a user memory "
    "for this turn's speaker_id. Return JSON only."
)


class LiteLLMTextEmbedder:
    """Text embeddings through ``litellm.embedding`` using ``DELIBERO_EMBEDDING_MODEL_ID``."""

    def __init__(self, *, model_id: str, api_key: str | None = None) -> None:
        self._model_id = model_id
        self._api_key = api_key

    def embed(self, texts: Sequence[str]) -> list[Embedded]:
        """Embed every text in one LiteLLM SDK call."""
        if not texts:
            return []
        items = list(texts)
        try:
            if self._api_key is None:
                response = litellm.embedding(model=self._model_id, input=items)
            else:
                response = litellm.embedding(
                    model=self._model_id,
                    input=items,
                    api_key=self._api_key,
                )
        except Exception as error:
            raise EmbedError("embedding failed") from error
        return _parse_embedding_response(response, expected_count=len(texts))


class PydanticAIMemoryCaller:
    """Run one Pydantic AI agent call through ``pydantic_ai_litellm.LiteLLMModel``."""

    def __init__(
        self,
        *,
        model_id: str,
        api_key: str | None = None,
        model: Model | None = None,
    ) -> None:
        selected: Model = model if model is not None else LiteLLMModel(model_id, api_key=api_key)
        self._agent: Agent[ScopedBrowser, str] = Agent(
            selected,
            deps_type=ScopedBrowser,
            output_type=str,
            system_prompt=_SYSTEM_PROMPT,
        )
        _register_browse_tools(self._agent)

    def generate(self, request: MemoryRequest, browser: ScopedBrowser) -> object:
        """Invoke the agent once and decode its JSON output."""
        prompt = _build_prompt(request)
        try:
            result = self._agent.run_sync(prompt, deps=browser)
        except TimeoutError:
            raise
        except Exception as error:
            raise MemoryCallError("memory model call failed") from error
        raw = result.output
        if not isinstance(raw, str) or not raw.strip():
            raise MemoryCallError("empty memory response")
        try:
            return json.loads(raw)
        except json.JSONDecodeError as error:
            raise MemoryCallError("memory response is not valid JSON") from error


def _register_browse_tools(agent: Agent[ScopedBrowser, str]) -> None:
    @agent.tool
    def browse_chunks(ctx: RunContext[ScopedBrowser], limit: int = 10) -> list[dict[str, object]]:
        """Browse ready chunks for this tenant and project."""
        return [
            {
                "session_id": point.payload.get("session_id"),
                "turns": point.payload.get("turns"),
                "speaker_id": point.payload.get("speaker_id"),
                "quote": point.payload.get("quote"),
            }
            for point in ctx.deps.browse_chunks(limit=limit)
        ]

    @agent.tool
    def browse_memories(ctx: RunContext[ScopedBrowser], limit: int = 10) -> list[dict[str, object]]:
        """Browse ready memories for this tenant and project."""
        return [
            {
                "kind": point.payload.get("kind"),
                "session_id": point.payload.get("session_id"),
                "speaker_id": point.payload.get("speaker_id"),
                "text": point.payload.get("text"),
            }
            for point in ctx.deps.browse_memories(limit=limit)
        ]


def _parse_embedding_response(response: object, *, expected_count: int) -> list[Embedded]:
    data = (
        response.get("data") if isinstance(response, Mapping) else getattr(response, "data", None)
    )
    if not isinstance(data, Sequence) or len(data) != expected_count:
        raise EmbedError("embedding response shape is invalid")
    ordered = sorted(
        data,
        key=lambda item: int(item["index"]) if isinstance(item, Mapping) else int(item.index),
    )
    results: list[Embedded] = []
    for item in ordered:
        raw_vector = (
            item.get("embedding") if isinstance(item, Mapping) else getattr(item, "embedding", None)
        )
        if not isinstance(raw_vector, Sequence) or not raw_vector:
            raise EmbedError("embedding vector is empty")
        results.append(Embedded(vector=tuple(float(value) for value in raw_vector), error=None))
    return results


def _build_prompt(request: MemoryRequest) -> str:
    chunk = request.chunk
    body: dict[str, object] = {
        "session_id": chunk.session_id,
        "turn_id": chunk.turn_id,
        "speaker_id": chunk.speaker_id,
        "start_at": chunk.start_at,
        "end_at": chunk.end_at,
        "quote": chunk.quote,
        "previous_session_memory": request.previous_session_memory,
    }
    return json.dumps(body, sort_keys=True)
