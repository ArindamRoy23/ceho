"""LiteLLM is the only path to a model vendor.

Text embeddings call ``litellm.embedding``. Agent calls use a Pydantic AI
agent whose model is ``LiteLLMModel``, so the chat completion also goes
through the LiteLLM SDK. Neither path talks to OpenRouter on its own.
"""

from __future__ import annotations

from collections.abc import Sequence
from dataclasses import dataclass

from pydantic_ai import Agent, RunContext
from pydantic_ai_litellm import LiteLLMModel

from ceho.logging import get_logger
from delibero.vectorize import Embedded, EmbedError

logger = get_logger(__name__)


class LiteLLMEmbedder:
    """Dense text embeddings through ``litellm.embedding``."""

    def __init__(self, *, model: str, api_key: str) -> None:
        self._model = model
        self._api_key = api_key

    def embed(self, texts: Sequence[str]) -> list[Embedded]:
        """Embed one batch. Raise ``EmbedError`` when the call itself fails."""
        if not texts:
            return []
        logger.debug("embedding requested", model=self._model, batch_size=len(texts))
        try:
            import litellm

            response = litellm.embedding(
                model=self._model,
                input=list(texts),
                api_key=self._api_key,
            )
        except Exception as error:
            logger.error("embedding failed", model=self._model, error=type(error).__name__)
            raise EmbedError("embedding failed") from error
        vectors = _vectors(response, len(texts))
        if vectors is None:
            logger.error("embedding failed", model=self._model, error="response mismatch")
            raise EmbedError("embedding failed")
        logger.info("embedding completed", model=self._model, batch_size=len(texts))
        return vectors


def pydantic_memory_model(*, model_name: str, api_key: str) -> PydanticMemoryModel:
    """A memory agent whose completion goes through LiteLLM."""
    return PydanticMemoryModel(model_name=model_name, api_key=api_key)


class PydanticMemoryModel:
    """One structured memory call. The tool sees only the points it is given."""

    def __init__(self, *, model_name: str, api_key: str) -> None:
        from delibero.memory import MemoryDraft

        self.model_name = model_name
        self.litellm_model = LiteLLMModel(model_name=model_name, api_key=api_key)
        self._agent = Agent(
            self.litellm_model,
            output_type=MemoryDraft,
            deps_type=_Browse,
            instructions=_INSTRUCTIONS,
        )

        @self._agent.tool
        def browse_points(ctx: RunContext[_Browse]) -> list[dict[str, str]]:
            """Return ready points already limited to this tenant and project."""
            return [
                {"event_id": event_id, "kind": kind, "text": text}
                for event_id, kind, text in ctx.deps.points
            ]

    def complete(self, request: object) -> object:
        """Run the agent. Raise ``MemoryError`` when the call fails."""
        from delibero.memory import MemoryError, MemoryRequest

        if not isinstance(request, MemoryRequest):
            raise MemoryError("memory call failed")
        deps = _Browse(points=request.visible)
        try:
            result = self._agent.run_sync(_prompt(request), deps=deps)
        except Exception as error:
            logger.error("memory call failed", model=self.model_name, error=type(error).__name__)
            raise MemoryError("memory call failed") from error
        logger.info("memory call completed", model=self.model_name)
        return result.output


@dataclass(frozen=True)
class _Browse:
    points: tuple[tuple[str, str, str], ...]


_INSTRUCTIONS = (
    "Write a session memory for the current turn and, when it is about that "
    "speaker, one user memory. Cite only this turn. Do not invent a person "
    "or a hot user id. Leave hot_user_id unset."
)


def _prompt(request: object) -> str:
    from delibero.memory import MemoryRequest

    if not isinstance(request, MemoryRequest):
        return ""
    previous = request.previous_text or ""
    visible = ", ".join(event_id for event_id, _kind, _text in request.visible)
    return "\n".join(
        (
            f"session_id: {request.session_id}",
            f"turn_id: {request.turn_id}",
            f"speaker_id: {request.speaker_id}",
            f"start_at: {request.start_at}",
            f"end_at: {request.end_at}",
            f"previous_session_memory: {previous}",
            f"visible_event_ids: {visible}",
            f"quote: {request.quote}",
        )
    )


def _vectors(response: object, count: int) -> list[Embedded] | None:
    data = getattr(response, "data", None)
    if data is None and isinstance(response, dict):
        data = response.get("data")
    if not isinstance(data, list) or len(data) != count:
        return None
    embedded: list[Embedded] = []
    for item in data:
        raw = getattr(item, "embedding", None)
        if raw is None and isinstance(item, dict):
            raw = item.get("embedding")
        if not isinstance(raw, list) or not raw:
            return None
        try:
            vector = tuple(float(value) for value in raw)
        except (TypeError, ValueError):
            return None
        embedded.append(Embedded(vector=vector, error=None))
    return embedded
