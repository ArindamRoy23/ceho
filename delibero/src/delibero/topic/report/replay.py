"""Rebuild a document by applying stored operations. Report rows are never updated."""

from __future__ import annotations

from collections.abc import Mapping, Sequence

from delibero.topic.report.document import (
    Citation,
    Document,
    assert_chain,
    clone_document,
    empty_document,
)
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
from delibero.topic.types import CheckError


def apply_stored(document: Document, operation: Mapping[str, object], *, now: str) -> None:
    """Apply one stored operation. ``at`` is the timestamp the server already chose."""
    op = operation.get("op")
    stamp = operation.get("at")
    moment = stamp if isinstance(stamp, str) else now
    if op == "add_block":
        insert_block(
            document,
            block_id=_text(operation.get("id")),
            after=_optional(operation.get("after")),
            sentence_id=_text(operation.get("sentence_id")),
            markdown=_text(operation.get("markdown")),
            citations=_citations(operation.get("citations")),
            now=moment,
        )
        return
    if op == "remove_block":
        remove_block(document, _text(operation.get("id")), moment)
        return
    if op == "move_block":
        move_block(
            document,
            block_id=_text(operation.get("id")),
            after=_optional(operation.get("after")),
            now=moment,
        )
        return
    if op == "add_sentence":
        insert_sentence(
            document,
            block_id=_text(operation.get("block_id")),
            after=_optional(operation.get("after")),
            sentence_id=_text(operation.get("id")),
            markdown=_text(operation.get("markdown")),
            citations=_citations(operation.get("citations")),
            now=moment,
        )
        return
    if op == "remove_sentence":
        remove_sentence(document, _text(operation.get("id")), moment)
        return
    if op == "update_sentence":
        update_sentence_markdown(
            document, _text(operation.get("id")), _text(operation.get("markdown")), moment
        )
        return
    if op == "add_citations":
        add_sentence_citations(
            document, _text(operation.get("id")), _citations(operation.get("citations")), moment
        )
        return
    if op == "update_citations":
        replace_sentence_citations(
            document, _text(operation.get("id")), _citations(operation.get("citations")), moment
        )
        return
    raise CheckError("operation is invalid")


def replay_operations(
    document: Document,
    operations: Sequence[Mapping[str, object]],
    *,
    now: str,
) -> Document:
    """Apply operations in order. The result is the document those operations build."""
    current = clone_document(document)
    for operation in operations:
        if not isinstance(operation, Mapping):
            raise CheckError("operation is invalid")
        apply_stored(current, operation, now=now)
    assert_chain(current)
    return current


def replay_reports(
    reports: Sequence[tuple[Sequence[Mapping[str, object]], Document | None]],
) -> Document:
    """Rebuild from the latest snapshot, then the operations that follow it.

    With no snapshot, replay starts from an empty document and applies every row.
    A snapshot already contains that row's operations, so those operations are not applied again.
    """
    snapshot_at = -1
    document = empty_document()
    for index, report in enumerate(reports):
        snapshot = report[1]
        if snapshot is not None:
            document = clone_document(snapshot)
            snapshot_at = index
    start = 0 if snapshot_at < 0 else snapshot_at + 1
    if snapshot_at < 0:
        document = empty_document()
    for operations, _snapshot in reports[start:]:
        document = replay_operations(document, operations, now="replay")
    return document


def stamp_operations(
    operations: Sequence[Mapping[str, object]],
    at: str,
) -> list[dict[str, object]]:
    """Copy operations and set the server timestamp ``at`` on each one."""
    stamped: list[dict[str, object]] = []
    for operation in operations:
        copied = dict(operation)
        copied["at"] = at
        stamped.append(copied)
    return stamped


def _citations(value: object) -> list[Citation]:
    if not isinstance(value, list):
        raise CheckError("operation is invalid")
    found: list[Citation] = []
    for item in value:
        if not isinstance(item, Mapping):
            raise CheckError("operation is invalid")
        kind = item.get("kind")
        memory_id = item.get("id")
        if not isinstance(kind, str) or not isinstance(memory_id, str):
            raise CheckError("operation is invalid")
        found.append({"kind": kind, "id": memory_id})
    return found


def _optional(value: object) -> str | None:
    if value is None:
        return None
    if not isinstance(value, str):
        raise CheckError("operation is invalid")
    return value


def _text(value: object) -> str:
    if not isinstance(value, str):
        raise CheckError("operation is invalid")
    return value
