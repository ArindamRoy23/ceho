"""LiteLLM text embedding client tests."""

from __future__ import annotations

import ast
from pathlib import Path

import pytest
from delibero.embeddings import LiteLLMTextEmbedder
from delibero.vectorize import EmbedError

ROOT = Path(__file__).resolve().parents[2]
EMBEDDINGS = ROOT / "delibero" / "src" / "delibero" / "embeddings.py"
_EMBED_MODEL = "openrouter/openai/text-embedding-3-small"


def test_embeddings_module_is_isolated_from_hot_and_memory() -> None:
    source = EMBEDDINGS.read_text()
    tree = ast.parse(source)
    modules = [
        node.module
        for node in ast.walk(tree)
        if isinstance(node, ast.ImportFrom) and node.module is not None
    ]
    assert "ceho.hot" not in modules
    assert "ceho.models" not in modules
    assert not any(m.startswith("delibero.memory") for m in modules)
    assert "LiteLLMProvider" not in source


def test_litellm_embedder_autodetects_env_key_when_not_passed(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    recorded: list[dict[str, object]] = []

    def fake_embedding(**kwargs: object) -> dict[str, object]:
        recorded.append(dict(kwargs))
        return {
            "data": [
                {"index": 1, "embedding": [0.3, 0.4]},
                {"index": 0, "embedding": [0.1, 0.2]},
            ]
        }

    monkeypatch.setattr("litellm.embedding", fake_embedding)
    embedder = LiteLLMTextEmbedder(model_id=_EMBED_MODEL)
    results = embedder.embed(["one", "two"])

    assert len(recorded) == 1
    assert recorded[0] == {"model": _EMBED_MODEL, "input": ["one", "two"]}
    assert "api_key" not in recorded[0]
    assert [item.vector for item in results] == [(0.1, 0.2), (0.3, 0.4)]


def test_litellm_embedder_wraps_provider_errors(monkeypatch: pytest.MonkeyPatch) -> None:
    def fail(**kwargs: object) -> object:
        raise RuntimeError("missing provider key")

    monkeypatch.setattr("litellm.embedding", fail)
    embedder = LiteLLMTextEmbedder(model_id=_EMBED_MODEL)

    with pytest.raises(EmbedError, match="embedding failed"):
        embedder.embed(["one"])
