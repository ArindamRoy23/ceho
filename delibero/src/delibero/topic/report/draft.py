"""Editor tools. Each call appends to the draft or returns an error. Nothing commits here."""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from copy import deepcopy

from delibero.topic.report.checker import TOOL_NAMES, apply_checked
from delibero.topic.report.document import (
    Document,
    citation_sidecar,
    clone_document,
    heading_sentences,
    highest_issued,
    render_markdown,
    walk_blocks,
    walk_sentences,
)
from delibero.topic.types import ChainError, DraftError, SessionMemory

_FORBIDDEN = frozenset({"at", "prev", "next", "created_at", "updated_at"})
_READ_KEYS = frozenset({"block_id"})


class Draft:
    """The working document for one topic's editor sequence."""

    def __init__(
        self,
        document: Document,
        *,
        tenant_id: str,
        project_id: str,
        budget: int,
        now: str,
        block_high: int = 0,
        sentence_high: int = 0,
    ) -> None:
        self.document = clone_document(document)
        self.operations: list[dict[str, object]] = []
        self.tenant_id = tenant_id
        self.project_id = project_id
        self.budget = budget
        self.now = now
        self.block_high = max(block_high, highest_issued(self.document["blocks"], "b"))
        self.sentence_high = max(sentence_high, highest_issued(self.document["sentences"], "s"))
        self.memories: list[SessionMemory] = []
        self.next_block_ids: list[str] = []
        self.next_sentence_ids: list[str] = []
        self._introduced_blocks: set[str] = set()
        self._introduced_sentences: set[str] = set()
        self._mark = 0
        self.session = EditorSession(self)

    def begin_call(
        self,
        memories: Sequence[SessionMemory],
        next_block_ids: Sequence[str],
        next_sentence_ids: Sequence[str],
    ) -> None:
        """Point the tools at one editor call's memories and reserved ids."""
        self.memories = list(memories)
        self.next_block_ids = list(next_block_ids)
        self.next_sentence_ids = list(next_sentence_ids)
        self._introduced_blocks = set()
        self._introduced_sentences = set()
        self._mark = len(self.operations)

    def operations_since_call(self) -> list[dict[str, object]]:
        """Return the operations the current call appended."""
        return list(self.operations[self._mark :])

    def call(self, name: str, args: Mapping[str, object]) -> dict[str, object]:
        """Run one tool. An invalid call leaves the draft unchanged."""
        if name == "read_report":
            return _read_report(self, args)
        if name not in TOOL_NAMES:
            return {"error": "unknown tool"}
        if _FORBIDDEN & set(args):
            return {"error": "forbidden argument"}
        snapshot = clone_document(self.document)
        kept = len(self.operations)
        operation: dict[str, object] = {"op": name, **dict(args)}
        try:
            apply_checked(
                self.document,
                operation,
                memories=self.memories,
                tenant_id=self.tenant_id,
                project_id=self.project_id,
                next_block_ids=self.next_block_ids,
                next_sentence_ids=self.next_sentence_ids,
                introduced_blocks=self._introduced_blocks,
                introduced_sentences=self._introduced_sentences,
                now=self.now,
            )
        except DraftError as error:
            self.document = snapshot
            del self.operations[kept:]
            return {"error": str(error)}
        self.operations.append(deepcopy(operation))
        _advance(self, operation)
        return {"ok": True}


class EditorSession:
    """The nine tools, bound to one draft."""

    def __init__(self, draft: Draft) -> None:
        self._draft = draft

    def read_report(self, block_id: str | None = None) -> dict[str, object]:
        """Return the draft, or one block. Over the budget, return the outline."""
        args: dict[str, object] = {} if block_id is None else {"block_id": block_id}
        return self._draft.call("read_report", args)

    def add_block(
        self,
        *,
        after: str | None,
        id: str,
        sentence_id: str,
        markdown: str,
        citations: list[dict[str, str]],
    ) -> dict[str, object]:
        """Add a block that is born with one sentence."""
        return self._draft.call(
            "add_block",
            {
                "after": after,
                "id": id,
                "sentence_id": sentence_id,
                "markdown": markdown,
                "citations": citations,
            },
        )

    def remove_block(self, *, id: str) -> dict[str, object]:
        """Drop a block and its sentences."""
        return self._draft.call("remove_block", {"id": id})

    def move_block(self, *, id: str, after: str | None) -> dict[str, object]:
        """Move a block. ``after`` null places it at the head."""
        return self._draft.call("move_block", {"id": id, "after": after})

    def add_sentence(
        self,
        *,
        block_id: str,
        after: str | None,
        id: str,
        markdown: str,
        citations: list[dict[str, str]],
    ) -> dict[str, object]:
        """Add a sentence to a block."""
        return self._draft.call(
            "add_sentence",
            {
                "block_id": block_id,
                "after": after,
                "id": id,
                "markdown": markdown,
                "citations": citations,
            },
        )

    def remove_sentence(self, *, id: str) -> dict[str, object]:
        """Remove a sentence. The only sentence in a block is rejected."""
        return self._draft.call("remove_sentence", {"id": id})

    def update_sentence(self, *, id: str, markdown: str) -> dict[str, object]:
        """Change markdown and leave the citations."""
        return self._draft.call("update_sentence", {"id": id, "markdown": markdown})

    def add_citations(self, *, id: str, citations: list[dict[str, str]]) -> dict[str, object]:
        """Append citations. A key the sentence already has is rejected."""
        return self._draft.call("add_citations", {"id": id, "citations": citations})

    def update_citations(self, *, id: str, citations: list[dict[str, str]]) -> dict[str, object]:
        """Replace the citation list."""
        return self._draft.call("update_citations", {"id": id, "citations": citations})


def _advance(draft: Draft, operation: Mapping[str, object]) -> None:
    for key in ("id", "sentence_id"):
        value = operation.get(key)
        if not isinstance(value, str) or len(value) < 2 or not value[1:].isdigit():
            continue
        number = int(value[1:])
        if value[0] == "b":
            draft.block_high = max(draft.block_high, number)
        elif value[0] == "s":
            draft.sentence_high = max(draft.sentence_high, number)


def _read_report(draft: Draft, args: Mapping[str, object]) -> dict[str, object]:
    if _FORBIDDEN & set(args):
        return {"error": "forbidden argument"}
    if set(args) - _READ_KEYS:
        return {"error": "operation is invalid"}
    block_id = args.get("block_id")
    if "block_id" in args and not isinstance(block_id, str):
        return {"error": "unknown block"}
    try:
        if isinstance(block_id, str):
            return _block_view(draft.document, block_id)
        return _report_view(draft.document, draft.budget)
    except (DraftError, ChainError) as error:
        return {"error": str(error)}


def _report_view(document: Document, budget: int) -> dict[str, object]:
    markdown = render_markdown(document)
    if len(markdown) <= budget:
        return {"report_markdown": markdown, "citations": citation_sidecar(document)}
    block_ids = walk_blocks(document) if document["blocks"] else []
    return {"block_ids": block_ids, "headings": heading_sentences(document)}


def _block_view(document: Document, block_id: str) -> dict[str, object]:
    if block_id not in document["blocks"]:
        raise DraftError("unknown block")
    sentences = []
    for sentence_id in walk_sentences(document, block_id):
        sentence = document["sentences"][sentence_id]
        sentences.append(
            {
                "id": sentence_id,
                "markdown": sentence["markdown"],
                "citations": list(sentence["citations"]),
            }
        )
    return {"block_id": block_id, "sentences": sentences}
