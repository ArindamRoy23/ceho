"""The router is told which routes the current mode will accept."""

from __future__ import annotations

from typing import Any

from delibero.topic.run.agents import (
    PydanticEditor,
    PydanticRouter,
    editor_system_prompt,
    router_system_prompt,
    session_citations,
)
from pydantic_ai import Agent
from pydantic_ai.messages import ModelMessage, ModelResponse
from pydantic_ai.models.function import AgentInfo, FunctionModel


def test_router_prompt_allows_unassigned_memories_and_explains_strict_mode() -> None:
    prompt = router_system_prompt()
    assert "unassigned" in prompt
    assert "strict" in prompt
    assert "loose or agent" in prompt


def test_empty_catalog_returns_no_routes_only_in_strict_mode() -> None:
    prompt = router_system_prompt()
    assert "When the catalog is empty in strict mode, return an empty routing list." in prompt
    assert "When the catalog is empty, return an empty routing list." not in prompt
    loose = "When the catalog is empty in loose or agent mode, open a subject with route_to_new."
    assert loose in prompt


def test_a_cited_memory_id_is_stored_as_a_session_memory() -> None:
    assert session_citations(["8f1c0c2e-4b1a-5d77-9a01-6c2e0a1b9d10"]) == [
        {"kind": "session_memory", "id": "8f1c0c2e-4b1a-5d77-9a01-6c2e0a1b9d10"}
    ]


def test_database_url_records_router_and_editor_steps() -> None:
    model = FunctionModel(_unused_model)
    url = "postgresql://example.invalid/delibero"
    router = PydanticRouter("unused", model=model, database_url=url)
    editor = PydanticEditor("unused", model=model, database_url=url)
    bare = PydanticRouter("unused", model=model)
    assert "step_persistence" in _capability_ids(router._agent)
    assert "step_persistence" in _capability_ids(editor._agent)
    assert "step_persistence" not in _capability_ids(bare._agent)


def _unused_model(messages: list[ModelMessage], info: AgentInfo) -> ModelResponse:
    raise AssertionError("model was called")


def _capability_ids(agent: Agent[Any, Any]) -> set[str]:
    found: list[object] = []
    agent._root_capability.apply(found.append)
    return {str(getattr(item, "id", "")) for item in found}


def test_editor_prompt_cites_a_memory_id_only() -> None:
    prompt = editor_system_prompt()
    assert "memory_id" in prompt
    assert "kind" not in prompt
    assert "does not take a block id" in prompt


def test_router_prompt_groups_memories_by_destination() -> None:
    prompt = router_system_prompt()
    assert "one entry per topic_id or new subject" in prompt
    assert "all its memory_ids" in prompt
