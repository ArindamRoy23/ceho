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
    assert session.add_block(
        markdown="Opened.",
        citations=[],
    ) == {"ok": True, "id": "b0001", "sentence_id": "s0001"}
    assert session.add_sentence(
        block_id="b0001",
        after="s0001",
        markdown="Closed.",
        citations=[],
    ) == {"ok": True, "id": "s0002"}
    assert session.add_sentence(
        block_id="b0001",
        after="s0001",
        markdown="{@speaker:7} agreed to cut the timeline.",
        citations=[{"kind": "session_memory", "id": _MEMORY_ID}],
    ) == {"ok": True, "id": "s0003"}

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
    assert session.add_block(markdown="First.", citations=list(citation)) == {
        "ok": True,
        "id": "b0001",
        "sentence_id": "s0001",
    }
    assert session.add_block(markdown="Second.", citations=[]) == {
        "ok": True,
        "id": "b0002",
        "sentence_id": "s0002",
    }
    assert _ok(session.move_block(id="b0002", after=None))
    assert draft.document["head"] == "b0002"
    assert _ok(session.update_sentence(id="s0001", markdown="First, revised."))
    assert draft.document["sentences"]["s0001"]["citations"] == citation
    assert _ok(session.add_citations(id="s0002", citations=list(citation)))
    assert draft.document["sentences"]["s0002"]["citations"] == citation
    assert _ok(session.update_citations(id="s0002", citations=[]))
    assert draft.document["sentences"]["s0002"]["citations"] == []
    assert session.add_sentence(block_id="b0001", after=None, markdown="More.", citations=[]) == {
        "ok": True,
        "id": "s0003",
    }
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
    assert draft.session.add_citations(id="s0001", citations=[foreign])["error"] == (
        "citation is not in this call"
    )
    wrong_kind = {"kind": "memory", "id": _MEMORY_ID}
    assert draft.session.add_citations(id="s0001", citations=[wrong_kind])["error"] == (
        "citation kind must be session_memory"
    )
    assert draft.session.update_sentence(id="s0001", markdown="{@user:7} said it.")["error"]
    assert draft.session.update_sentence(id="s0001", markdown="{@speaker:} said it.")["error"]
    assert draft.session.update_sentence(id="s0001", markdown="{Alice} said it.")["error"]
    assert draft.session.update_sentence(id="s0001", markdown="{@speaker:8} said it.")["error"]
    assert draft.session.update_sentence(id="s0001", markdown="{@speaker} said it.")["error"]
    assert draft.session.update_sentence(id="s0001", markdown="{@speaker:7 said it.")["error"]
    assert _ok(draft.session.update_sentence(id="s0001", markdown="No person here."))
    assert draft.document["sentences"]["s0001"]["markdown"] == "No person here."


def test_add_block_stops_when_no_block_id_remains() -> None:
    draft = _draft()
    _begin(draft, blocks=["b0001"])
    assert draft.session.add_block(
        markdown="Opened.",
        citations=[],
    ) == {"ok": True, "id": "b0001", "sentence_id": "s0001"}
    exhausted = draft.session.add_block(
        markdown="Nope.",
        citations=[],
    )
    assert exhausted == {"error": "block id is not reserved"}
    assert list(draft.document["blocks"]) == ["b0001"]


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


def test_a_removed_block_id_is_not_issued_again() -> None:
    draft = _draft()
    _begin(draft, blocks=["b0001", "b0002", "b0003"])
    assert draft.session.add_block(
        markdown="Opened.",
        citations=[],
    ) == {"ok": True, "id": "b0001", "sentence_id": "s0001"}
    assert _ok(draft.session.remove_block(id="b0001"))
    assert draft.session.add_block(
        markdown="Again.",
        citations=[],
    ) == {"ok": True, "id": "b0002", "sentence_id": "s0002"}
    assert "b0001" not in draft.document["blocks"]
    spent_sentence = draft.call(
        "add_block",
        {
            "id": "b0003",
            "after": None,
            "sentence_id": "s0001",
            "markdown": "Again.",
            "citations": [],
        },
    )
    assert spent_sentence == {"error": "sentence id is already used"}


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
    assert draft.session.add_block(
        markdown="# Plan",
        citations=[],
    ) == {"ok": True, "id": "b0001", "sentence_id": "s0001"}
    assert draft.session.add_sentence(
        block_id="b0001",
        after="s0001",
        markdown="A long sentence that exceeds the budget.",
        citations=[],
    ) == {"ok": True, "id": "s0002"}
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
    assert draft.session.add_block(
        markdown="Opened.",
        citations=[{"kind": "session_memory", "id": _MEMORY_ID}],
    ) == {"ok": True, "id": "b0001", "sentence_id": "s0001"}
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
