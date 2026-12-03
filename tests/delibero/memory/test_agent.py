"""Pydantic AI memory agent adapter tests."""

from __future__ import annotations

import ast
from pathlib import Path

from delibero.memory.agent import PydanticAIMemoryCaller
from delibero.memory.browser import ScopedBrowser
from delibero.memory.types import ChunkContext, MemoryPoint, MemoryRequest
from delibero.vectorize import ChunkPoint, chunk_point_id
from pydantic_ai.messages import ModelMessage, ModelResponse, TextPart
from pydantic_ai.models.function import AgentInfo, FunctionModel

ROOT = Path(__file__).resolve().parents[3]
AGENT = ROOT / "delibero" / "src" / "delibero" / "memory" / "agent.py"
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


def test_agent_module_uses_litellm_model_and_not_litellm_provider() -> None:
    source = AGENT.read_text()
    tree = ast.parse(source)
    modules = [
        node.module
        for node in ast.walk(tree)
        if isinstance(node, ast.ImportFrom) and node.module is not None
    ]
    assert "ceho.hot" not in modules
    assert "ceho.models" not in modules
    assert "LiteLLMProvider" not in source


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
