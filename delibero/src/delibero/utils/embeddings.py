"""LiteLLM text embedding client for Delibero.

Text embeddings go through ``litellm.embedding`` using
``DELIBERO_EMBEDDING_MODEL_ID``. Provider API keys (such as
``OPENROUTER_API_KEY`` for ``openrouter/...`` models) are autodetected by
LiteLLM from the environment.
"""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from dataclasses import dataclass

import litellm


class EmbedError(Exception):
    """The text embedding call failed."""


@dataclass(frozen=True)
class Embedded:
    """One dense vector, or the item error from a batch call."""

    vector: tuple[float, ...] | None
    error: str | None


class LiteLLMTextEmbedder:
    """Text embeddings through ``litellm.embedding``."""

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
