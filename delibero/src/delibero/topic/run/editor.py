"""One editor sequence for one topic. The draft commits once, after the last call accepts."""

from __future__ import annotations

from collections.abc import Sequence

from sqlalchemy.engine import Connection

from delibero.logging import get_logger
from delibero.topic.catalog.budget import slice_memories
from delibero.topic.catalog.packet import (
    PREVIEW_BLOCKS,
    PREVIEW_SENTENCES,
    editor_packet,
    preview_ids,
)
from delibero.topic.report.checker import check_operation_set
from delibero.topic.report.document import clone_document
from delibero.topic.report.draft import Draft
from delibero.topic.report.replay import replay_operations, stamp_operations
from delibero.topic.store.queries import commit_report, load_topic
from delibero.topic.types import CheckError, EditorCaller, SessionMemory

logger = get_logger(__name__)


def edit_topic(
    connection: Connection,
    *,
    topic_id: str,
    project_id: str,
    memories: Sequence[SessionMemory],
    caller: EditorCaller,
    char_budget: int,
    now: str,
    topic_run_id: str,
) -> bool:
    """Run every memory slice against one draft. Commit only when every call accepts."""
    with connection.begin():
        topic = load_topic(connection, project_id=project_id, topic_id=topic_id)
    if topic is None:
        logger.error(
            "editor failed",
            topic_id=topic_id,
            project_id=project_id,
            topic_run_id=topic_run_id,
            error="topic is missing",
        )
        return False
    draft = Draft(
        topic.document,
        tenant_id=topic.tenant_id,
        project_id=topic.project_id,
        budget=char_budget,
        now=now,
        block_high=topic.block_high,
        sentence_high=topic.sentence_high,
    )
    groups = slice_memories(memories, char_budget) or [[]]
    for group in groups:
        if not _one_call(
            draft,
            topic_id,
            topic.subject,
            topic.origin,
            group,
            caller,
            char_budget,
            topic_run_id,
        ):
            return False
    try:
        final = replay_operations(
            topic.document,
            stamp_operations(draft.operations, now),
            now=now,
        )
    except CheckError as error:
        logger.error(
            "report rejected",
            topic_id=topic_id,
            project_id=project_id,
            topic_run_id=topic_run_id,
            error=str(error),
        )
        return False
    with connection.begin():
        commit_report(
            connection,
            topic_id=topic_id,
            document=final,
            operations=stamp_operations(draft.operations, now),
            block_high=draft.block_high,
            sentence_high=draft.sentence_high,
        )
    logger.info(
        "report committed",
        topic_id=topic_id,
        project_id=project_id,
        topic_run_id=topic_run_id,
    )
    return True


def _one_call(
    draft: Draft,
    topic_id: str,
    subject: str,
    origin: str,
    memories: Sequence[SessionMemory],
    caller: EditorCaller,
    char_budget: int,
    topic_run_id: str,
) -> bool:
    base = clone_document(draft.document)
    block_ids = preview_ids(
        draft.document, prefix="b", count=PREVIEW_BLOCKS, floor=draft.block_high
    )
    sentence_ids = preview_ids(
        draft.document, prefix="s", count=PREVIEW_SENTENCES, floor=draft.sentence_high
    )
    draft.begin_call(memories, block_ids, sentence_ids)
    packet = editor_packet(
        topic_id=topic_id,
        subject=subject,
        origin=origin,
        document=draft.document,
        memories=memories,
        next_block_ids=block_ids,
        next_sentence_ids=sentence_ids,
        budget=char_budget,
    )
    logger.debug(
        "editor call started",
        topic_id=topic_id,
        project_id=draft.project_id,
        topic_run_id=topic_run_id,
        memory_count=len(memories),
    )
    if not caller.edit(packet, draft.session):
        logger.warning(
            "editor rejected draft",
            topic_id=topic_id,
            project_id=draft.project_id,
            topic_run_id=topic_run_id,
        )
        return False
    try:
        check_operation_set(
            base,
            draft.operations_since_call(),
            memories=memories,
            tenant_id=draft.tenant_id,
            project_id=draft.project_id,
            next_block_ids=block_ids,
            next_sentence_ids=sentence_ids,
            now=draft.now,
        )
    except CheckError as error:
        logger.error(
            "report rejected",
            topic_id=topic_id,
            project_id=draft.project_id,
            topic_run_id=topic_run_id,
            error=str(error),
        )
        return False
    return True
