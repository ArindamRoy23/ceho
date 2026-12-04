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

from delibero.memory.types import MemoryBrowser, MemoryCallError, MemoryRequest

_SYSTEM_PROMPT = (
    "You summarize a single published conversation turn into structured session "
    "and user memories. Reference only this turn's session_id and turn_id, and "
    "emit at most one user memory for this turn's speaker_id."
)


class TurnRefOutput(BaseModel):
    """Structured turn reference emitted by the memory agent."""

    model_config = ConfigDict(extra="forbid")

    session_id: str
    turn_id: str


class SessionMemoryOutput(BaseModel):
    """Structured session memory emitted by the memory agent."""

    model_config = ConfigDict(extra="forbid")

    text: str
    turns: list[TurnRefOutput]


class UserMemoryOutput(BaseModel):
    """Structured user memory emitted by the memory agent."""

    model_config = ConfigDict(extra="forbid")

    speaker_id: str
    text: str
    turns: list[TurnRefOutput]


class MemoryAgentOutput(BaseModel):
    """Structured output contract enforced by Pydantic AI for memory calls."""

    model_config = ConfigDict(extra="forbid")

    session_id: str
    turn_id: str
    start_at: str
    end_at: str
    session_memory: SessionMemoryOutput
    user_memories: list[UserMemoryOutput]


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
    def browse_memories(ctx: RunContext[MemoryBrowser], limit: int = 10) -> list[dict[str, object]]:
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
