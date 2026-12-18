"""The model can build a report without guessing IDs from another tool call."""

from __future__ import annotations

import pytest
from delibero.topic.report.document import empty_document, walk_blocks
from delibero.topic.report.draft import Draft
from delibero.topic.report.replay import replay_operations, stamp_operations
from delibero.topic.run.agents import PydanticEditor
from delibero.topic.types import SessionMemory
from pydantic_ai.messages import (
    ModelMessage,
    ModelResponse,
    RetryPromptPart,
    ToolCallPart,
    ToolReturnPart,
)
from pydantic_ai.models.function import AgentInfo, FunctionModel

_MEMORY = "c5291271-0b30-50fc-a421-b6036abf7d32"
_NOW = "2026-12-09T14:30:00.000Z"


def _draft() -> Draft:
    draft = Draft(empty_document(), tenant_id="t", project_id="p", budget=10000, now=_NOW)
    memory = SessionMemory(_MEMORY, "session", "7", 102, "Summary", "t", "p")
    draft.begin_call([memory], ["b0001", "b0002", "b0003"], ["s0001", "s0002", "s0003"])
    return draft


def test_editor_appends_cited_blocks_in_one_step_and_can_use_returned_ids() -> None:
    def model(messages: list[ModelMessage], info: AgentInfo) -> ModelResponse:
        if len(messages) == 1:
            return ModelResponse(
                parts=[
                    ToolCallPart("add_block", {"markdown": "First.", "memory_ids": [_MEMORY]}),
                    ToolCallPart("add_block", {"markdown": "Second.", "memory_ids": []}),
                    ToolCallPart("read_report", {}),
                ]
            )
        results: list[object] = [
            part.content for part in messages[-1].parts if isinstance(part, ToolReturnPart)
        ]
        if len(messages) == 3:
            first, second, report = results
            assert isinstance(first, dict) and isinstance(report, dict)
            assert first == {"ok": True, "id": "b0001", "sentence_id": "s0001"}
            assert second == {"ok": True, "id": "b0002", "sentence_id": "s0002"}
            assert report["report_markdown"] == (
                "{#b0001}\n\n{#s0001} First.\n\n{#b0002}\n\n{#s0002} Second.\n"
            )
            return ModelResponse(
                parts=[
                    ToolCallPart(
                        "add_sentence",
                        {
                            "block_id": first["id"],
                            "after": first["sentence_id"],
                            "markdown": "Detail.",
                            "memory_ids": [],
                        },
                    )
                ]
            )
        assert results == [{"ok": True, "id": "s0003"}]
        return ModelResponse(parts=[ToolCallPart(info.output_tools[0].name, {"accept": True})])

    draft = _draft()
    editor = PydanticEditor("unused", model=FunctionModel(model))
    assert editor.edit({}, draft.session)
    assert draft.document["sentences"]["s0001"]["citations"] == [
        {"kind": "session_memory", "id": _MEMORY}
    ]
    stamped = stamp_operations(draft.operations, _NOW)
    assert replay_operations(empty_document(), stamped, now=_NOW) == draft.document


@pytest.mark.parametrize(
    "extra", [{"after": _MEMORY}, {"after:": _MEMORY}, {"sentence_id": "s0001"}]
)
def test_editor_rejects_extra_block_arguments_before_mutating(extra: dict[str, str]) -> None:
    def model(messages: list[ModelMessage], info: AgentInfo) -> ModelResponse:
        if len(messages) == 1:
            args = {"markdown": "First.", "memory_ids": [], **extra}
            return ModelResponse(parts=[ToolCallPart("add_block", args)])
        error_part = messages[-1].parts[0]
        assert isinstance(error_part, (ToolReturnPart, RetryPromptPart))
        errors = error_part.content
        assert isinstance(errors, list)
        assert [error["type"] for error in errors] == ["extra_forbidden"]
        return ModelResponse(parts=[ToolCallPart(info.output_tools[0].name, {"accept": False})])

    draft = _draft()
    assert not PydanticEditor("unused", model=FunctionModel(model)).edit({}, draft.session)
    assert draft.operations == []
    assert draft.document == empty_document()


def test_append_uses_the_current_tail_after_a_move_and_a_failed_insert() -> None:
    draft = _draft()
    session = draft.session
    session.add_block(markdown="First.", citations=[])
    session.add_block(markdown="Second.", citations=[])
    assert session.move_block(id="b0002", after=None) == {"ok": True}
    bad = [{"kind": "session_memory", "id": "aaaaaaaa-bbbb-cccc-dddd-eeeeeeeeeeee"}]
    assert session.add_block(markdown="Bad.", citations=bad) == {
        "error": "citation is not in this call"
    }
    assert session.add_block(markdown="Third.", citations=[]) == {
        "ok": True,
        "id": "b0003",
        "sentence_id": "s0003",
    }
    assert walk_blocks(draft.document) == ["b0002", "b0001", "b0003"]
    assert draft.operations[-1]["after"] == "b0001"


def test_sentence_reservations_are_shared_and_remain_spent_after_removal() -> None:
    draft = _draft()
    draft.begin_call([], ["b0001", "b0002"], ["s0001", "s0002"])
    session = draft.session
    session.add_block(markdown="First.", citations=[])
    assert session.add_sentence(block_id="b0001", after=_MEMORY, markdown="Bad.", citations=[]) == {
        "error": "unknown sentence"
    }
    assert session.add_sentence(block_id="b0001", after=None, markdown="Extra.", citations=[]) == {
        "ok": True,
        "id": "s0002",
    }
    session.remove_sentence(id="s0002")
    exhausted = {"error": "sentence id is not reserved"}
    assert session.add_block(markdown="Second.", citations=[]) == exhausted
    assert (
        session.add_sentence(block_id="b0001", after=None, markdown="More.", citations=[])
        == exhausted
    )
    assert (draft.block_high, draft.sentence_high) == (1, 2)
    assert len(draft.operations) == 3


def test_editor_distinguishes_inserted_citations_from_new_support() -> None:
    def model(messages: list[ModelMessage], info: AgentInfo) -> ModelResponse:
        if len(messages) == 1:
            return ModelResponse(
                parts=[ToolCallPart("add_block", {"markdown": "First.", "memory_ids": [_MEMORY]})]
            )
        results: list[object] = [
            part.content for part in messages[-1].parts if isinstance(part, ToolReturnPart)
        ]
        if len(messages) == 3:
            block = results[0]
            assert isinstance(block, dict)
            args = {"sentence_id": block["sentence_id"], "memory_ids": [_MEMORY]}
            return ModelResponse(
                parts=[
                    ToolCallPart("add_citations", args),
                    ToolCallPart("update_citations", {**args, "memory_ids": []}),
                    ToolCallPart("add_citations", args),
                ]
            )
        duplicate, cleared, added = results
        assert isinstance(duplicate, dict)
        assert duplicate["error"] == "duplicate citation"
        assert "already cited" in duplicate["hint"]
        assert cleared == added == {"ok": True}
        return ModelResponse(parts=[ToolCallPart(info.output_tools[0].name, {"accept": True})])

    draft = _draft()
    assert PydanticEditor("unused", model=FunctionModel(model)).edit({}, draft.session)
    assert [op["op"] for op in draft.operations] == [
        "add_block",
        "update_citations",
        "add_citations",
    ]
    assert draft.document["sentences"]["s0001"]["citations"] == [
        {"kind": "session_memory", "id": _MEMORY}
    ]
