"""LiteLLM embedding and Pydantic AI memory agent adapters."""

from __future__ import annotations

import ast
from pathlib import Path

import pytest
from delibero.llm import LiteLLMTextEmbedder, PydanticAIMemoryCaller
from delibero.memory import ChunkContext, MemoryPoint, MemoryRequest, ScopedBrowser
from delibero.vectorize import ChunkPoint, EmbedError, chunk_point_id
from pydantic_ai.messages import ModelMessage, ModelResponse, TextPart
from pydantic_ai.models.function import AgentInfo, FunctionModel

ROOT = Path(__file__).resolve().parents[2]
LLM = ROOT / "delibero" / "src" / "delibero" / "llm.py"
_EMBED_MODEL = "openrouter/openai/text-embedding-3-small"
_LLM_MODEL = "openrouter/anthropic/claude-3.5-sonnet"


class _EmptyChunks:
    def get_chunk(self, point_id: str) -> ChunkPoint | None:
        return None

    def browse_chunks(
        self,
        *,
        tenant_id: str,
        project_id: str,
        limit: int = 20,
    ) -> list[ChunkPoint]:
        return []


class _EmptyMemories:
    def upsert(self, point: MemoryPoint) -> None:
        return None

    def ready_session_memories(
        self,
        *,
        tenant_id: str,
        project_id: str,
        session_id: str,
    ) -> list[MemoryPoint]:
        return []

    def browse_memories(
        self,
        *,
        tenant_id: str,
        project_id: str,
        limit: int = 20,
    ) -> list[MemoryPoint]:
        return []


def test_llm_module_uses_litellm_sdk_and_not_pydantic_ai_litellm_provider() -> None:
    source = LLM.read_text()
    tree = ast.parse(source)
    modules = [
        node.module
        for node in ast.walk(tree)
        if isinstance(node, ast.ImportFrom) and node.module is not None
    ]
    assert "ceho.hot" not in modules
    assert "ceho.models" not in modules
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


def test_pydantic_ai_caller_registers_scoped_browse_tools() -> None:
    seen_tools: list[str] = []

    def fake_model(messages: list[ModelMessage], info: AgentInfo) -> ModelResponse:
        seen_tools.extend(tool.name for tool in info.function_tools)
        return ModelResponse(
            parts=[
                TextPart(
                    content=(
                        '{"session_id":"session-1","turn_id":"18",'
                        '"start_at":"2026-10-31T09:00:00Z","end_at":"2026-10-31T09:00:01Z",'
                        '"session_memory":{"text":"Session note.",'
                        '"turns":[{"session_id":"session-1","turn_id":"18"}]},'
                        '"user_memories":[]}'
                    )
                )
            ]
        )

    caller = PydanticAIMemoryCaller(
        model_id=_LLM_MODEL,
        model=FunctionModel(fake_model),
    )
    browser = ScopedBrowser(
        tenant_id="tenant-1",
        project_id="project-1",
        chunks=_EmptyChunks(),
        memories=_EmptyMemories(),
    )
    request = MemoryRequest(
        chunk=ChunkContext(
            point_id=chunk_point_id("evt-1"),
            event_id="evt-1",
            bus_msg_id=10,
            tenant_id="tenant-1",
            project_id="project-1",
            session_id="session-1",
            turn_id="18",
            turn_index=0,
            speaker_id="7",
            hot_user_id=None,
            quote="we should ship",
            start_at="2026-10-31T09:00:00Z",
            end_at="2026-10-31T09:00:01Z",
        ),
        previous_session_memory=None,
    )
    response = caller.generate(request, browser)
    assert isinstance(response, dict)
    assert response["session_id"] == "session-1"
    assert set(seen_tools) == {"browse_chunks", "browse_memories"}
