"""Document tools, the checker, and replay. Nothing here calls a model or Qdrant."""

from __future__ import annotations

import ast
from pathlib import Path

import pytest
from delibero.topic.report.checker import check_operation_set
from delibero.topic.report.document import SentenceNode, assert_chain, empty_document
from delibero.topic.report.draft import Draft
from delibero.topic.report.replay import replay_operations, replay_reports, stamp_operations
from delibero.topic.types import ChainError, CheckError, DraftError, SessionMemory

_MEMORY_ID = "8f1c0c2e-4b1a-5d77-9a01-6c2e0a1b9d10"
_NOW = "2026-12-09T14:30:00.000Z"
_ROOT = Path(__file__).resolve().parents[4]
_CHECKER = _ROOT / "delibero" / "src" / "delibero" / "topic" / "report" / "checker.py"


def test_add_sentence_rewires_neighbors_without_the_tool_writing_links() -> None:
    draft = _draft()
    _begin(draft)
    session = draft.session
    assert _ok(
        session.add_block(
            after=None,
            id="b0001",
            sentence_id="s0001",
            markdown="Opened.",
            citations=[],
        )
    )
    assert _ok(
        session.add_sentence(
            block_id="b0001",
            after="s0001",
            id="s0002",
            markdown="Closed.",
            citations=[],
        )
    )
    assert _ok(
        session.add_sentence(
            block_id="b0001",
            after="s0001",
            id="s0003",
            markdown="{@speaker:7} agreed to cut the timeline.",
            citations=[{"kind": "session_memory", "id": _MEMORY_ID}],
        )
    )

    sentences = draft.document["sentences"]
    assert sentences["s0001"]["next"] == "s0003"
    assert sentences["s0003"]["prev"] == "s0001"
    assert sentences["s0003"]["next"] == "s0002"
    assert sentences["s0002"]["prev"] == "s0003"
    for operation in draft.operations:
        assert "prev" not in operation
        assert "next" not in operation
        assert "at" not in operation


def test_move_remove_and_citation_tools() -> None:
    draft = _draft()
    _begin(draft, blocks=["b0001", "b0002"], sentences=["s0001", "s0002", "s0003"])
    session = draft.session
    citation = [{"kind": "session_memory", "id": _MEMORY_ID}]
    assert _ok(
        session.add_block(
            after=None, id="b0001", sentence_id="s0001", markdown="First.", citations=list(citation)
        )
    )
    assert _ok(
        session.add_block(
            after="b0001", id="b0002", sentence_id="s0002", markdown="Second.", citations=[]
        )
    )
    assert _ok(session.move_block(id="b0002", after=None))
    assert draft.document["head"] == "b0002"
    assert _ok(session.update_sentence(id="s0001", markdown="First, revised."))
    assert draft.document["sentences"]["s0001"]["citations"] == citation
    assert _ok(session.add_citations(id="s0002", citations=list(citation)))
    assert draft.document["sentences"]["s0002"]["citations"] == citation
    assert _ok(session.update_citations(id="s0002", citations=[]))
    assert draft.document["sentences"]["s0002"]["citations"] == []
    assert _ok(
        session.add_sentence(
            block_id="b0001", after=None, id="s0003", markdown="More.", citations=[]
        )
    )
    assert _ok(session.remove_sentence(id="s0003"))
    assert "s0003" not in draft.document["sentences"]
    assert _ok(session.remove_block(id="b0002"))
    assert "b0002" not in draft.document["blocks"]
    assert "s0002" not in draft.document["sentences"]
    assert draft.document["head"] == "b0001"


def test_removing_the_only_sentence_is_rejected() -> None:
    draft = _started()
    result = draft.session.remove_sentence(id="s0001")
    assert result == {"error": "cannot remove the only sentence"}
    assert "s0001" in draft.document["sentences"]


def test_invalid_tool_calls_leave_the_draft() -> None:
    draft = _started()
    before = draft.document["sentences"]["s0001"]["markdown"]
    assert draft.call("nope", {})["error"] == "unknown tool"
    assert (
        draft.call("update_sentence", {"id": "s0001", "markdown": "x", "prev": "s0000"})["error"]
        == "forbidden argument"
    )
    assert draft.session.update_sentence(id="s0001", markdown="   ")["error"] == "markdown is empty"
    assert (
        draft.session.add_block(
            after=None,
            id="b9999",
            sentence_id="s0002",
            markdown="Nope.",
            citations=[],
        )["error"]
        == "block id is not reserved"
    )
    assert (
        draft.session.update_sentence(id="s9999", markdown="Missing.")["error"]
        == "unknown sentence"
    )
    assert draft.document["sentences"]["s0001"]["markdown"] == before


def test_bad_citation_and_speaker_token_reject_the_call() -> None:
    draft = _started()
    foreign = {
        "kind": "session_memory",
        "id": "aaaaaaaa-bbbb-cccc-dddd-eeeeeeeeeeee",
    }
    assert "error" in draft.session.add_citations(id="s0001", citations=[foreign])
    assert draft.session.update_sentence(id="s0001", markdown="{@user:7} said it.")["error"]
    assert draft.session.update_sentence(id="s0001", markdown="{@speaker:} said it.")["error"]
    assert draft.session.update_sentence(id="s0001", markdown="{Alice} said it.")["error"]
    assert draft.session.update_sentence(id="s0001", markdown="{@speaker:8} said it.")["error"]
    assert draft.session.update_sentence(id="s0001", markdown="{@speaker} said it.")["error"]
    assert draft.session.update_sentence(id="s0001", markdown="{@speaker:7 said it.")["error"]
    assert _ok(draft.session.update_sentence(id="s0001", markdown="No person here."))
    assert draft.document["sentences"]["s0001"]["markdown"] == "No person here."


def test_a_broken_chain_fails_the_check() -> None:
    document = empty_document()
    document["head"] = "b0001"
    document["blocks"]["b0001"] = {
        "prev": "b0001",
        "next": "b0001",
        "sentence_head": "s0001",
        "created_at": _NOW,
        "updated_at": _NOW,
    }
    with pytest.raises(ChainError):
        assert_chain(document)

    skipped = empty_document()
    skipped["head"] = "b0001"
    skipped["blocks"]["b0001"] = {
        "prev": None,
        "next": "b0009",
        "sentence_head": "s0001",
        "created_at": _NOW,
        "updated_at": _NOW,
    }
    skipped["sentences"]["s0001"] = _sentence("b0001")
    with pytest.raises(ChainError):
        assert_chain(skipped)


def test_reintroducing_a_removed_block_id_in_the_same_call_is_rejected() -> None:
    draft = _draft()
    _begin(draft)
    assert _ok(
        draft.session.add_block(
            after=None,
            id="b0001",
            sentence_id="s0001",
            markdown="Opened.",
            citations=[],
        )
    )
    assert _ok(draft.session.remove_block(id="b0001"))
    reused = draft.session.add_block(
        after=None,
        id="b0001",
        sentence_id="s0002",
        markdown="Again.",
        citations=[],
    )
    assert reused == {"error": "block id is already used"}
    assert draft.document["blocks"] == {}
    spent_sentence = draft.session.add_block(
        after=None,
        id="b0002",
        sentence_id="s0001",
        markdown="Again.",
        citations=[],
    )
    assert spent_sentence == {"error": "sentence id is already used"}
    assert _ok(
        draft.session.add_block(
            after=None,
            id="b0002",
            sentence_id="s0002",
            markdown="Next.",
            citations=[],
        )
    )


def test_operation_set_rejects_a_reintroduced_block_id() -> None:
    with pytest.raises(DraftError, match="block id is already used"):
        check_operation_set(
            empty_document(),
            [
                {
                    "op": "add_block",
                    "after": None,
                    "id": "b0001",
                    "sentence_id": "s0001",
                    "markdown": "Opened.",
                    "citations": [],
                },
                {"op": "remove_block", "id": "b0001"},
                {
                    "op": "add_block",
                    "after": None,
                    "id": "b0001",
                    "sentence_id": "s0002",
                    "markdown": "Again.",
                    "citations": [],
                },
            ],
            memories=[_memory()],
            tenant_id="tenant-1",
            project_id="project-1",
            next_block_ids=["b0001", "b0002"],
            next_sentence_ids=["s0001", "s0002"],
            now=_NOW,
        )


def test_operation_set_rejects_a_document_and_a_missing_op() -> None:
    with pytest.raises(CheckError, match="operations must be a list"):
        check_operation_set(
            empty_document(),
            empty_document(),
            memories=[_memory()],
            tenant_id="tenant-1",
            project_id="project-1",
            next_block_ids=["b0001"],
            next_sentence_ids=["s0001"],
            now=_NOW,
        )
    with pytest.raises(DraftError, match="operation is invalid"):
        check_operation_set(
            empty_document(),
            [{"id": "b0001"}],
            memories=[_memory()],
            tenant_id="tenant-1",
            project_id="project-1",
            next_block_ids=["b0001"],
            next_sentence_ids=["s0001"],
            now=_NOW,
        )


def test_replay_of_stamped_operations_matches_the_draft() -> None:
    draft = _started()
    assert _ok(
        draft.session.update_sentence(
            id="s0001", markdown="{@speaker:7} agreed to cut the timeline."
        )
    )
    stamped = stamp_operations(draft.operations, _NOW)
    rebuilt = replay_operations(empty_document(), stamped, now=_NOW)
    assert rebuilt == draft.document
    assert "{@speaker:7}" in rebuilt["sentences"]["s0001"]["markdown"]
    from_snapshot = replay_reports([(stamped, rebuilt), ([], None)])
    assert from_snapshot == rebuilt


def test_read_report_over_budget_returns_block_ids_and_headings() -> None:
    draft = Draft(
        empty_document(),
        tenant_id="tenant-1",
        project_id="project-1",
        budget=10,
        now=_NOW,
    )
    _begin(draft)
    assert _ok(
        draft.session.add_block(
            after=None,
            id="b0001",
            sentence_id="s0001",
            markdown="# Plan",
            citations=[],
        )
    )
    assert _ok(
        draft.session.add_sentence(
            block_id="b0001",
            after="s0001",
            id="s0002",
            markdown="A long sentence that exceeds the budget.",
            citations=[],
        )
    )
    outline = draft.session.read_report()
    assert outline["block_ids"] == ["b0001"]
    headings = outline["headings"]
    assert isinstance(headings, list)
    heading = headings[0]
    assert isinstance(heading, dict)
    assert heading["markdown"] == "# Plan"
    block = draft.session.read_report("b0001")
    sentences = block["sentences"]
    assert isinstance(sentences, list)
    sentence_ids = [item["id"] for item in sentences if isinstance(item, dict)]
    assert sentence_ids == ["s0001", "s0002"]


def test_checker_does_not_call_qdrant_or_the_model() -> None:
    source = _CHECKER.read_text()
    tree = ast.parse(source)
    modules = [
        node.module
        for node in ast.walk(tree)
        if isinstance(node, ast.ImportFrom) and node.module is not None
    ]
    names = [node.id.lower() for node in ast.walk(tree) if isinstance(node, ast.Name)]
    assert "qdrant" not in modules
    assert not any("qdrant" in name for name in names)
    assert "pydantic_ai" not in modules
    assert "litellm" not in modules


def _draft() -> Draft:
    return Draft(
        empty_document(),
        tenant_id="tenant-1",
        project_id="project-1",
        budget=100_000,
        now=_NOW,
    )


def _begin(
    draft: Draft,
    *,
    blocks: list[str] | None = None,
    sentences: list[str] | None = None,
) -> None:
    draft.begin_call(
        [_memory()],
        blocks or ["b0001", "b0002"],
        sentences or ["s0001", "s0002", "s0003", "s0004"],
    )


def _started() -> Draft:
    draft = _draft()
    _begin(draft)
    assert _ok(
        draft.session.add_block(
            after=None,
            id="b0001",
            sentence_id="s0001",
            markdown="Opened.",
            citations=[{"kind": "session_memory", "id": _MEMORY_ID}],
        )
    )
    return draft


def _memory() -> SessionMemory:
    return SessionMemory(
        memory_id=_MEMORY_ID,
        session_id="s4",
        speaker_id="7",
        bus_msg_id=102,
        text="The group agreed to cut the timeline.",
        tenant_id="tenant-1",
        project_id="project-1",
    )


def _sentence(block_id: str) -> SentenceNode:
    return {
        "block_id": block_id,
        "markdown": "Text.",
        "prev": None,
        "next": None,
        "citations": [],
        "created_at": _NOW,
        "updated_at": _NOW,
    }


def _ok(result: dict[str, object]) -> bool:
    assert result == {"ok": True}
    return True
