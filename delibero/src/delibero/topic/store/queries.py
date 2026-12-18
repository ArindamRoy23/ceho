"""Topic rows. The fingerprint is written only after every editor in the run has committed."""

from __future__ import annotations

import json
from dataclasses import dataclass
from datetime import datetime
from uuid import uuid4

from sqlalchemy import text
from sqlalchemy.engine import Connection

from delibero.topic.report.document import (
    Document,
    assert_chain,
    document_from_json,
    empty_document,
    highest_issued,
)
from delibero.topic.types import IngestMark, TopicError, TopicRef

_SNAPSHOT_EVERY = 20


@dataclass(frozen=True)
class TopicRecord:
    """One topic row, with the document already parsed."""

    topic_id: str
    project_id: str
    tenant_id: str
    subject: str
    origin: str
    document: Document
    block_high: int
    sentence_high: int


@dataclass(frozen=True)
class ProjectGate:
    """Fingerprint and ingest marks. Eligibility is decided from this, before Qdrant."""

    project_id: str
    tenant_id: str
    fingerprint: int | None
    marks: tuple[IngestMark, ...]


@dataclass(frozen=True)
class ProjectState:
    """What one poll needs from PostgreSQL before it calls a model."""

    project_id: str
    tenant_id: str
    latest_bus_msg_id: int | None
    mode: str
    fingerprint: int | None
    topics: tuple[TopicRef, ...]
    marks: tuple[IngestMark, ...]


def load_gate(connection: Connection, project_id: str) -> ProjectGate | None:
    """Return the fingerprint and ingest marks. Topic documents are not loaded."""
    project = connection.execute(
        text("SELECT tenant_id FROM delibero.project WHERE project_id = :project_id"),
        {"project_id": project_id},
    ).one_or_none()
    if project is None:
        return None
    return ProjectGate(
        project_id=project_id,
        tenant_id=str(project.tenant_id),
        fingerprint=last_done_fingerprint(connection, project_id),
        marks=tuple(load_ingest_marks(connection, project_id)),
    )


def load_state(connection: Connection, project_id: str) -> ProjectState | None:
    """Return the project, its mode, its topics, and its ingest marks."""
    project = connection.execute(
        text(
            "SELECT tenant_id, latest_bus_msg_id FROM delibero.project "
            "WHERE project_id = :project_id"
        ),
        {"project_id": project_id},
    ).one_or_none()
    if project is None:
        return None
    latest = project.latest_bus_msg_id
    return ProjectState(
        project_id=project_id,
        tenant_id=str(project.tenant_id),
        latest_bus_msg_id=None if latest is None else int(latest),
        mode=load_mode(connection, project_id),
        fingerprint=last_done_fingerprint(connection, project_id),
        topics=tuple(load_topic_refs(connection, project_id)),
        marks=tuple(load_ingest_marks(connection, project_id)),
    )


def load_mode(connection: Connection, project_id: str) -> str:
    """Return the stored mode, or ``strict`` when the project has no mode row."""
    mode = connection.execute(
        text("SELECT mode FROM delibero_topic.project_mode WHERE project_id = :project_id"),
        {"project_id": project_id},
    ).scalar_one_or_none()
    if mode is None:
        return "strict"
    return str(mode)


def set_project_mode(connection: Connection, *, project_id: str, mode: str) -> None:
    """Insert or replace the mode row. The topic rows stay."""
    if mode not in {"strict", "loose", "agent"}:
        raise TopicError("mode is invalid")
    connection.execute(
        text(
            "INSERT INTO delibero_topic.project_mode (project_id, mode) "
            "VALUES (:project_id, :mode) "
            "ON CONFLICT (project_id) DO UPDATE SET mode = excluded.mode"
        ),
        {"project_id": project_id, "mode": mode},
    )


def load_topic_refs(connection: Connection, project_id: str) -> list[TopicRef]:
    """Return catalog fields for every topic, oldest first. Documents stay unread."""
    rows = connection.execute(
        text(
            "SELECT id, subject, origin FROM delibero_topic.topic "
            "WHERE project_id = :project_id ORDER BY created_at, id"
        ),
        {"project_id": project_id},
    ).all()
    return [
        TopicRef(topic_id=str(row.id), subject=str(row.subject), origin=str(row.origin))
        for row in rows
    ]


def load_topic(connection: Connection, *, project_id: str, topic_id: str) -> TopicRecord | None:
    """Return one topic in this project, or None when the id is not here."""
    row = connection.execute(
        text(
            "SELECT id, tenant_id, subject, origin, document, block_high, sentence_high "
            "FROM delibero_topic.topic "
            "WHERE project_id = :project_id AND id = CAST(:topic_id AS uuid)"
        ),
        {"project_id": project_id, "topic_id": topic_id},
    ).one_or_none()
    if row is None:
        return None
    return TopicRecord(
        topic_id=str(row.id),
        project_id=project_id,
        tenant_id=str(row.tenant_id),
        subject=str(row.subject),
        origin=str(row.origin),
        document=document_from_json(row.document),
        block_high=int(row.block_high),
        sentence_high=int(row.sentence_high),
    )


def last_done_fingerprint(connection: Connection, project_id: str) -> int | None:
    """The fingerprint of the last done topic run. A running or failed run does not count."""
    value = connection.execute(
        text(
            "SELECT fingerprint FROM delibero_topic.topic_run "
            "WHERE project_id = :project_id AND status = 'done' "
            "ORDER BY finished_at DESC NULLS LAST, started_at DESC LIMIT 1"
        ),
        {"project_id": project_id},
    ).scalar_one_or_none()
    if value is None:
        return None
    return int(value)


def load_ingest_marks(connection: Connection, project_id: str) -> list[IngestMark]:
    """Every ingest run for the project, so the target can stop at an unfinished message."""
    rows = connection.execute(
        text(
            "SELECT bus_msg_id, status, finished_at FROM delibero.ingest_run "
            "WHERE project_id = :project_id"
        ),
        {"project_id": project_id},
    ).all()
    return [
        IngestMark(
            bus_msg_id=int(row.bus_msg_id),
            status=str(row.status),
            finished_at=row.finished_at if isinstance(row.finished_at, datetime) else None,
        )
        for row in rows
    ]


def project_ids_for_tenant(connection: Connection, tenant_id: str) -> list[str]:
    """Projects stored for this tenant."""
    rows = connection.execute(
        text(
            "SELECT project_id FROM delibero.project WHERE tenant_id = :tenant_id "
            "ORDER BY project_id"
        ),
        {"tenant_id": tenant_id},
    ).scalars()
    return [str(project_id) for project_id in rows]


def insert_topic(
    connection: Connection,
    *,
    project_id: str,
    tenant_id: str,
    subject: str,
    origin: str,
    document: Document | None = None,
) -> str:
    """Insert an empty topic. Naming a subject and opening one from the router both use this."""
    topic_id = str(uuid4())
    body = empty_document() if document is None else document
    connection.execute(
        text(
            "INSERT INTO delibero_topic.topic "
            "(id, project_id, tenant_id, subject, origin, document) "
            "VALUES (CAST(:id AS uuid), :project_id, :tenant_id, :subject, :origin, "
            "CAST(:document AS jsonb))"
        ),
        {
            "id": topic_id,
            "project_id": project_id,
            "tenant_id": tenant_id,
            "subject": subject,
            "origin": origin,
            "document": json.dumps(body),
        },
    )
    return topic_id


def insert_run(
    connection: Connection,
    *,
    project_id: str,
    status: str,
    routing: list[dict[str, object]],
    fingerprint: int | None,
) -> str:
    """Insert a topic run. A finished pass stores the fingerprint in this statement."""
    run_id = str(uuid4())
    connection.execute(
        text(
            "INSERT INTO delibero_topic.topic_run "
            "(id, project_id, fingerprint, routing, status, finished_at) "
            "VALUES (CAST(:id AS uuid), :project_id, :fingerprint, CAST(:routing AS jsonb), "
            ":status, CASE WHEN :status = 'running' THEN NULL ELSE now() END)"
        ),
        {
            "id": run_id,
            "project_id": project_id,
            "fingerprint": fingerprint,
            "routing": json.dumps(routing),
            "status": status,
        },
    )
    return run_id


def fail_running(connection: Connection, project_id: str) -> None:
    """Mark leftover running passes failed. Their fingerprint stays null."""
    connection.execute(
        text(
            "UPDATE delibero_topic.topic_run SET status = 'failed', finished_at = now() "
            "WHERE project_id = :project_id AND status = 'running'"
        ),
        {"project_id": project_id},
    )


def finish_run(connection: Connection, *, run_id: str, fingerprint: int) -> None:
    """Store the target bus id. This is the only update that makes the pass the fingerprint."""
    connection.execute(
        text(
            "UPDATE delibero_topic.topic_run "
            "SET status = 'done', fingerprint = :fingerprint, finished_at = now() "
            "WHERE id = CAST(:run_id AS uuid) AND status = 'running'"
        ),
        {"run_id": run_id, "fingerprint": fingerprint},
    )


def fail_run(connection: Connection, run_id: str) -> None:
    """Close a pass that did not commit every editor. The fingerprint stays null."""
    connection.execute(
        text(
            "UPDATE delibero_topic.topic_run SET status = 'failed', finished_at = now() "
            "WHERE id = CAST(:run_id AS uuid) AND status = 'running'"
        ),
        {"run_id": run_id},
    )


def commit_report(
    connection: Connection,
    *,
    topic_id: str,
    document: Document,
    operations: list[dict[str, object]],
    block_high: int | None = None,
    sentence_high: int | None = None,
) -> str:
    """Write the document and one report row. Every 20th row stores a snapshot.

    The high-water marks never decrease, so deleting the highest id does not reissue it.
    """
    assert_chain(document)
    blocks = highest_issued(document["blocks"], "b") if block_high is None else block_high
    sentences = (
        highest_issued(document["sentences"], "s") if sentence_high is None else sentence_high
    )
    count = report_count(connection, topic_id)
    snapshot = document if (count + 1) % _SNAPSHOT_EVERY == 0 else None
    connection.execute(
        text(
            "UPDATE delibero_topic.topic SET document = CAST(:document AS jsonb), "
            "block_high = GREATEST(block_high, :block_high), "
            "sentence_high = GREATEST(sentence_high, :sentence_high) "
            "WHERE id = CAST(:topic_id AS uuid)"
        ),
        {
            "topic_id": topic_id,
            "document": json.dumps(document),
            "block_high": blocks,
            "sentence_high": sentences,
        },
    )
    report_id = str(uuid4())
    connection.execute(
        text(
            "INSERT INTO delibero_topic.report (id, topic_id, operations, snapshot) "
            "VALUES (CAST(:id AS uuid), CAST(:topic_id AS uuid), CAST(:operations AS jsonb), "
            "CAST(:snapshot AS jsonb))"
        ),
        {
            "id": report_id,
            "topic_id": topic_id,
            "operations": json.dumps(operations),
            "snapshot": None if snapshot is None else json.dumps(snapshot),
        },
    )
    return report_id


def report_count(connection: Connection, topic_id: str) -> int:
    """How many report rows this topic already has."""
    value = connection.execute(
        text("SELECT count(*) FROM delibero_topic.report WHERE topic_id = CAST(:topic_id AS uuid)"),
        {"topic_id": topic_id},
    ).scalar_one()
    return int(value)


def load_reports(connection: Connection, topic_id: str) -> list[tuple[list[object], object]]:
    """Report operations and snapshots in commit order."""
    rows = connection.execute(
        text(
            "SELECT operations, snapshot FROM delibero_topic.report "
            "WHERE topic_id = CAST(:topic_id AS uuid) ORDER BY created_at, id"
        ),
        {"topic_id": topic_id},
    ).all()
    return [(list(row.operations), row.snapshot) for row in rows]
