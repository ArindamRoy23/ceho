"""Pydantic AI memory agent adapter tests."""

from __future__ import annotations

import ast
from pathlib import Path

import pytest
from delibero.pipeline.memory.agent import MemoryAgentOutput, PydanticAIMemoryCaller
from delibero.pipeline.memory.browser import ScopedBrowser
from delibero.pipeline.memory.types import ChunkContext, MemoryCallError, MemoryRequest
from delibero.pipeline.memory.validation import validate_memory_response
from delibero.utils.qdrant.store import ChunkPoint, MemoryPoint, chunk_point_id
from pydantic import ValidationError
from pydantic_ai.messages import (
    ModelMessage,
    ModelRequest,
    ModelResponse,
    TextPart,
    ToolCallPart,
    UserPromptPart,
)
from pydantic_ai.models.function import AgentInfo, FunctionModel

ROOT = Path(__file__).resolve().parents[4]
AGENT = ROOT / "delibero" / "src" / "delibero" / "pipeline" / "memory" / "agent.py"
_LLM_MODEL = "openrouter/openai/gpt-4o-mini"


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


def test_pydantic_ai_caller_uses_structured_output_and_registers_browse_tools() -> None:
    seen_tools: list[str] = []
    seen_output_tools: list[str] = []
    allow_text: list[bool] = []

    def fake_model(messages: list[ModelMessage], info: AgentInfo) -> ModelResponse:
        seen_tools.extend(tool.name for tool in info.function_tools)
        seen_output_tools.extend(tool.name for tool in info.output_tools)
        allow_text.append(info.allow_text_output)
        output_tool = info.output_tools[0].name
        return ModelResponse(
            parts=[
                ToolCallPart(
                    tool_name=output_tool,
                    args={
                        "session_memory": "Session note.",
                        "user_memory": "User note.",
                    },
                )
            ]
        )

    caller = PydanticAIMemoryCaller(
        model_id=_LLM_MODEL,
        model=FunctionModel(fake_model),
    )
    browser = _empty_browser()
    request = _sample_request()
    response = caller.generate(request, browser)

    assert allow_text == [False]
    assert set(seen_tools) == {"browse_chunks", "browse_memories"}
    assert seen_output_tools == ["final_result"]
    validated = validate_memory_response(request.chunk, response)
    assert validated.session_text == "Session note."
    assert validated.user_memory is not None
    assert validated.user_memory.speaker_id == "7"
    assert validated.user_memory.text == "User note."


def test_prompt_sends_the_quote_and_not_the_chunk_identity() -> None:
    captured: list[ModelMessage] = []

    def fake_model(messages: list[ModelMessage], info: AgentInfo) -> ModelResponse:
        captured.extend(messages)
        output_tool = info.output_tools[0].name
        return ModelResponse(
            parts=[
                ToolCallPart(
                    tool_name=output_tool,
                    args={"session_memory": "Session note.", "user_memory": None},
                )
            ]
        )

    caller = PydanticAIMemoryCaller(model_id=_LLM_MODEL, model=FunctionModel(fake_model))
    caller.generate(_sample_request(), _empty_browser())
    prompt = "\n".join(
        part.content
        for message in captured
        if isinstance(message, ModelRequest)
        for part in message.parts
        if isinstance(part, UserPromptPart) and isinstance(part.content, str)
    )
    assert "we should ship" in prompt
    assert "session-1" not in prompt
    assert "turn_id" not in prompt
    assert "speaker_id" not in prompt
    assert "start_at" not in prompt


def test_pydantic_ai_caller_rejects_plain_text_output() -> None:
    def fake_model(messages: list[ModelMessage], info: AgentInfo) -> ModelResponse:
        return ModelResponse(parts=[TextPart(content="plain unstructured text")])

    caller = PydanticAIMemoryCaller(model_id=_LLM_MODEL, model=FunctionModel(fake_model))
    with pytest.raises(MemoryCallError, match="memory model call failed"):
        caller.generate(_sample_request(), _empty_browser())


def test_pydantic_ai_caller_propagates_timeout_error() -> None:
    def fake_model(messages: list[ModelMessage], info: AgentInfo) -> ModelResponse:
        raise TimeoutError("timed out")

    caller = PydanticAIMemoryCaller(model_id=_LLM_MODEL, model=FunctionModel(fake_model))
    with pytest.raises(TimeoutError, match="timed out"):
        caller.generate(_sample_request(), _empty_browser())


def test_memory_agent_output_is_text_only() -> None:
    parsed = MemoryAgentOutput.model_validate(
        {"session_memory": "Session note.", "user_memory": "User note."}
    )
    assert parsed.session_memory == "Session note."
    assert parsed.user_memory == "User note."
    with pytest.raises(ValidationError):
        MemoryAgentOutput.model_validate(
            {"session_memory": "Session note.", "session_id": "session-1", "turn_id": "18"}
        )


def _empty_browser() -> ScopedBrowser:
    return ScopedBrowser(
        tenant_id="tenant-1",
        project_id="project-1",
        chunks=_EmptyChunks(),
        memories=_EmptyMemories(),
    )


def _sample_request() -> MemoryRequest:
    return MemoryRequest(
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
