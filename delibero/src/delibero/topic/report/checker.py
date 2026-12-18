"""Apply one operation, or reject the set. This module does not call Qdrant or a model."""

from __future__ import annotations

from collections.abc import Collection, Mapping, Sequence

from delibero.topic.report.document import Document, assert_chain, clone_document
from delibero.topic.report.mutate import (
    add_sentence_citations,
    insert_block,
    insert_sentence,
    move_block,
    remove_block,
    remove_sentence,
    replace_sentence_citations,
    update_sentence_markdown,
)
from delibero.topic.report.validate import (
    allowed_memories,
    parse_citations,
    require_markdown,
    speaker_ids,
)
from delibero.topic.types import CheckError, DraftError, SessionMemory

TOOL_NAMES = frozenset(
    {
        "add_block",
        "remove_block",
        "move_block",
        "add_sentence",
        "remove_sentence",
        "update_sentence",
        "add_citations",
        "update_citations",
    }
)
_FORBIDDEN = frozenset({"at", "prev", "next", "created_at", "updated_at"})
_KEYS: dict[str, frozenset[str]] = {
    "add_block": frozenset({"after", "id", "sentence_id", "markdown", "citations"}),
    "remove_block": frozenset({"id"}),
    "move_block": frozenset({"id", "after"}),
    "add_sentence": frozenset({"block_id", "after", "id", "markdown", "citations"}),
    "remove_sentence": frozenset({"id"}),
    "update_sentence": frozenset({"id", "markdown"}),
    "add_citations": frozenset({"id", "citations"}),
    "update_citations": frozenset({"id", "citations"}),
}


def check_operation_set(
    document: Document,
    operations: object,
    *,
    memories: Sequence[SessionMemory],
    tenant_id: str,
    project_id: str,
    next_block_ids: Collection[str],
    next_sentence_ids: Collection[str],
    now: str,
) -> Document:
    """Replay ``operations`` onto a copy. One bad operation or a broken chain rejects the set."""
    if not isinstance(operations, list):
        raise CheckError("operations must be a list")
    current = clone_document(document)
    introduced_blocks: set[str] = set()
    introduced_sentences: set[str] = set()
    for operation in operations:
        apply_checked(
            current,
            operation,
            memories=memories,
            tenant_id=tenant_id,
            project_id=project_id,
            next_block_ids=next_block_ids,
            next_sentence_ids=next_sentence_ids,
            introduced_blocks=introduced_blocks,
            introduced_sentences=introduced_sentences,
            now=now,
        )
    assert_chain(current)
    return current


def apply_checked(
    document: Document,
    operation: object,
    *,
    memories: Sequence[SessionMemory],
    tenant_id: str,
    project_id: str,
    next_block_ids: Collection[str],
    next_sentence_ids: Collection[str],
    introduced_blocks: set[str],
    introduced_sentences: set[str],
    now: str,
) -> None:
    """Apply one tool operation. A forbidden field, a bad id, or a bad citation raises."""
    fields = _fields(operation)
    op = fields["op"]
    if not isinstance(op, str):
        raise DraftError("unknown tool")
    speakers = speaker_ids(
        tuple(allowed_memories(memories, tenant_id=tenant_id, project_id=project_id).values())
    )
    if op == "add_block":
        _add_block(
            document,
            fields,
            memories,
            tenant_id,
            project_id,
            next_block_ids,
            next_sentence_ids,
            introduced_blocks,
            introduced_sentences,
            speakers,
            now,
        )
        return
    if op == "remove_block":
        remove_block(document, _text(fields.get("id"), "unknown block"), now)
        return
    if op == "move_block":
        move_block(
            document,
            block_id=_text(fields.get("id"), "unknown block"),
            after=_optional(fields.get("after"), "block"),
            now=now,
        )
        return
    if op == "add_sentence":
        _add_sentence(
            document,
            fields,
            memories,
            tenant_id,
            project_id,
            next_sentence_ids,
            introduced_sentences,
            speakers,
            now,
        )
        return
    if op == "remove_sentence":
        remove_sentence(document, _text(fields.get("id"), "unknown sentence"), now)
        return
    if op == "update_sentence":
        update_sentence_markdown(
            document,
            _text(fields.get("id"), "unknown sentence"),
            require_markdown(fields.get("markdown"), speakers),
            now,
        )
        return
    if op == "add_citations":
        _add_citations(document, fields, memories, tenant_id, project_id, now)
        return
    if op == "update_citations":
        _update_citations(document, fields, memories, tenant_id, project_id, now)
        return
    raise DraftError("unknown tool")


def _fields(operation: object) -> Mapping[str, object]:
    if not isinstance(operation, Mapping) or "head" in operation or "blocks" in operation:
        raise DraftError("operation is invalid")
    if "op" not in operation:
        raise DraftError("operation is invalid")
    op = operation.get("op")
    if not isinstance(op, str) or op not in _KEYS:
        raise DraftError("unknown tool")
    present = set(operation) - {"op"}
    if _FORBIDDEN & set(operation):
        raise DraftError("forbidden argument")
    if present != _KEYS[op]:
        raise DraftError("operation is invalid")
    return operation


def _add_block(
    document: Document,
    fields: Mapping[str, object],
    memories: Sequence[SessionMemory],
    tenant_id: str,
    project_id: str,
    next_block_ids: Collection[str],
    next_sentence_ids: Collection[str],
    introduced_blocks: set[str],
    introduced_sentences: set[str],
    speakers: set[str],
    now: str,
) -> None:
    block_id = _reserved(
        fields.get("id"), next_block_ids, document["blocks"], introduced_blocks, "block"
    )
    sentence_id = _reserved(
        fields.get("sentence_id"),
        next_sentence_ids,
        document["sentences"],
        introduced_sentences,
        "sentence",
    )
    insert_block(
        document,
        block_id=block_id,
        after=_optional(fields.get("after"), "block"),
        sentence_id=sentence_id,
        markdown=require_markdown(fields.get("markdown"), speakers),
        citations=parse_citations(
            fields.get("citations"), memories, tenant_id=tenant_id, project_id=project_id
        ),
        now=now,
    )
    introduced_blocks.add(block_id)
    introduced_sentences.add(sentence_id)


def _add_sentence(
    document: Document,
    fields: Mapping[str, object],
    memories: Sequence[SessionMemory],
    tenant_id: str,
    project_id: str,
    next_sentence_ids: Collection[str],
    introduced_sentences: set[str],
    speakers: set[str],
    now: str,
) -> None:
    sentence_id = _reserved(
        fields.get("id"), next_sentence_ids, document["sentences"], introduced_sentences, "sentence"
    )
    insert_sentence(
        document,
        block_id=_text(fields.get("block_id"), "unknown block"),
        after=_optional(fields.get("after"), "sentence"),
        sentence_id=sentence_id,
        markdown=require_markdown(fields.get("markdown"), speakers),
        citations=parse_citations(
            fields.get("citations"), memories, tenant_id=tenant_id, project_id=project_id
        ),
        now=now,
    )
    introduced_sentences.add(sentence_id)


def _add_citations(
    document: Document,
    fields: Mapping[str, object],
    memories: Sequence[SessionMemory],
    tenant_id: str,
    project_id: str,
    now: str,
) -> None:
    add_sentence_citations(
        document,
        _text(fields.get("id"), "unknown sentence"),
        parse_citations(
            fields.get("citations"), memories, tenant_id=tenant_id, project_id=project_id
        ),
        now,
    )


def _update_citations(
    document: Document,
    fields: Mapping[str, object],
    memories: Sequence[SessionMemory],
    tenant_id: str,
    project_id: str,
    now: str,
) -> None:
    replace_sentence_citations(
        document,
        _text(fields.get("id"), "unknown sentence"),
        parse_citations(
            fields.get("citations"), memories, tenant_id=tenant_id, project_id=project_id
        ),
        now,
    )


def _reserved(
    value: object,
    preview: Collection[str],
    existing: Mapping[str, object],
    introduced: set[str],
    label: str,
) -> str:
    if not isinstance(value, str) or value not in preview:
        raise DraftError(f"{label} id is not reserved")
    if value in existing or value in introduced:
        raise DraftError(f"{label} id is already used")
    return value


def _optional(value: object, label: str) -> str | None:
    if value is None:
        return None
    if not isinstance(value, str):
        raise DraftError(f"unknown {label}")
    return value


def _text(value: object, message: str) -> str:
    if not isinstance(value, str) or value == "":
        raise DraftError(message)
    return value
