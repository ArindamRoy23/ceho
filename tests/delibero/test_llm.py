"""Model calls go through the LiteLLM SDK."""

from __future__ import annotations

import pytest
from delibero.llm import LiteLLMEmbedder, pydantic_memory_model
from delibero.vectorize import EmbedError


def test_text_embedding_calls_litellm(monkeypatch: pytest.MonkeyPatch) -> None:
    recorded: dict[str, object] = {}

    class _Item:
        embedding = [0.25, 0.5]

    def embedding(**kwargs: object) -> object:
        recorded.update(kwargs)
        return type("Response", (), {"data": [_Item(), _Item()]})()

    import litellm

    monkeypatch.setattr(litellm, "embedding", embedding)
    embedder = LiteLLMEmbedder(model="openrouter/openai/text-embedding-3-small", api_key="test-key")

    result = embedder.embed(["one", "two"])

    assert recorded["model"] == "openrouter/openai/text-embedding-3-small"
    assert recorded["input"] == ["one", "two"]
    assert recorded["api_key"] == "test-key"
    assert [item.vector for item in result] == [(0.25, 0.5), (0.25, 0.5)]


def test_embedding_failure_names_the_call_and_hides_the_key(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    def embedding(**kwargs: object) -> object:
        raise RuntimeError("rejected test-key")

    import litellm

    monkeypatch.setattr(litellm, "embedding", embedding)
    embedder = LiteLLMEmbedder(model="openrouter/openai/text-embedding-3-small", api_key="test-key")

    with pytest.raises(EmbedError, match="^embedding failed$") as caught:
        embedder.embed(["one"])

    assert "test-key" not in str(caught.value)


def test_memory_agent_uses_a_litellm_model() -> None:
    model = pydantic_memory_model(model_name="openrouter/tencent/hy4-flash", api_key="test-key")

    assert model.model_name == "openrouter/tencent/hy4-flash"
    assert type(model.litellm_model).__name__ == "LiteLLMModel"
