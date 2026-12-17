"""The router is told which routes the current mode will accept."""

from __future__ import annotations

from delibero.topic.run.agents import router_system_prompt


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
