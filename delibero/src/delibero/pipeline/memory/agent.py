"""Pydantic AI memory agent backed by ``pydantic_ai_litellm.LiteLLMModel``.

Provider API keys (such as ``OPENROUTER_API_KEY`` for ``openrouter/...``
models) are autodetected by LiteLLM from the environment.
"""

from __future__ import annotations

import json

from pydantic import BaseModel, ConfigDict
from pydantic_ai import Agent, RunContext
from pydantic_ai.models import Model
from pydantic_ai_litellm import LiteLLMModel

from delibero.pipeline.memory.types import MemoryBrowser, MemoryCallError, MemoryRequest
from delibero.utils.qdrant.store import ChunkPoint, MemoryPoint

_SYSTEM_PROMPT = (
    "You summarize one published conversation turn. Return the session memory "
    "text and, when the turn is about its speaker, one user memory text. "
    "Return only those texts."
)


class MemoryAgentOutput(BaseModel):
    """Memory text returned by the model. The worker links it to the chunk."""

    model_config = ConfigDict(extra="forbid")

    session_memory: str
    user_memory: str | None = None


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
        self._agent: Agent[MemoryBrowser, MemoryAgentOutput] = Agent(
            selected,
            deps_type=MemoryBrowser,
            output_type=MemoryAgentOutput,
            system_prompt=_SYSTEM_PROMPT,
        )
        _register_browse_tools(self._agent)

    def generate(self, request: MemoryRequest, browser: MemoryBrowser) -> dict[str, object]:
        """Invoke the agent once and return the structured output mapping."""
        prompt = _build_prompt(request)
        try:
            result = self._agent.run_sync(prompt, deps=browser)
        except TimeoutError:
            raise
        except Exception as error:
            raise MemoryCallError("memory model call failed") from error
        return result.output.model_dump(mode="json")


def _register_browse_tools(agent: Agent[MemoryBrowser, MemoryAgentOutput]) -> None:
    @agent.tool
    def browse_chunks(ctx: RunContext[MemoryBrowser], limit: int = 10) -> list[dict[str, object]]:
        """Browse ready chunks for this tenant and project."""
        return [_chunk_text(point) for point in ctx.deps.browse_chunks(limit=limit)]

    @agent.tool
    def browse_memories(ctx: RunContext[MemoryBrowser], limit: int = 10) -> list[dict[str, object]]:
        """Browse ready memories for this tenant and project."""
        return [_memory_text(point) for point in ctx.deps.browse_memories(limit=limit)]


def _chunk_text(point: ChunkPoint) -> dict[str, object]:
    return {"quote": point.payload.get("quote")}


def _memory_text(point: MemoryPoint) -> dict[str, object]:
    return {"kind": point.payload.get("kind"), "text": point.payload.get("text")}


def _build_prompt(request: MemoryRequest) -> str:
    body: dict[str, object] = {
        "quote": request.chunk.quote,
        "previous_session_memory": request.previous_session_memory,
    }
    return json.dumps(body, sort_keys=True)
