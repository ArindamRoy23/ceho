"""Mapped shape of the Delibero control plane. Revisions must carry the same constraints."""

from __future__ import annotations

from delibero.pipeline.models import (
    FEATURE_SCHEMAS,
    SCHEMA,
    SCHEMAS,
    Base,
    IngestRun,
    IngestStep,
    Project,
)
from delibero.topic.store.models import ProjectMode, Report, Topic, TopicRun
from sqlalchemy import CheckConstraint, ForeignKeyConstraint, Table, UniqueConstraint


def test_mapped_tables_are_the_control_plane() -> None:
    assert list(Base.metadata.tables) == [
        "delibero.project",
        "delibero.ingest_run",
        "delibero.ingest_step",
        "delibero_topic.project_mode",
        "delibero_topic.topic_run",
        "delibero_topic.topic",
        "delibero_topic.report",
    ]
    topic = _table(Topic.__table__)
    assert "fingerprint" not in topic.columns
    assert topic.c.block_high.nullable is False
    assert topic.c.sentence_high.nullable is False
    topic_checks = _checks(topic)
    assert topic_checks["topic_block_high_check"] == "block_high >= 0"
    assert topic_checks["topic_sentence_high_check"] == "sentence_high >= 0"
    assert ProjectMode.__table__.schema == "delibero_topic"
    assert TopicRun.__table__.schema == "delibero_topic"
    assert Topic.__table__.schema == "delibero_topic"
    assert Report.__table__.schema == "delibero_topic"
    assert Project.__table__.schema == SCHEMA
    assert IngestRun.__table__.schema == SCHEMA
    assert IngestStep.__table__.schema == SCHEMA
    assert SCHEMAS == ("delibero", "delibero_topic", "delibero_ask", "delibero_vote")
    assert FEATURE_SCHEMAS == ("delibero_topic", "delibero_ask", "delibero_vote")


def test_project_primary_key_and_nullable_latest_bus_id() -> None:
    table = _project_table()
    assert [column.name for column in table.primary_key.columns] == ["project_id"]
    assert table.c.project_id.type.python_type is str
    assert table.c.tenant_id.nullable is False
    assert table.c.latest_bus_msg_id.nullable is True
    assert table.c.updated_at.nullable is False
    assert table.foreign_keys == set()


def test_project_rejects_blank_ids_and_has_no_producer_columns() -> None:
    table = _project_table()
    checks = {
        constraint.name: str(constraint.sqltext)
        for constraint in table.constraints
        if isinstance(constraint, CheckConstraint)
    }
    assert checks["project_project_id_check"] == "btrim(project_id) <> ''"
    assert checks["project_tenant_id_check"] == "btrim(tenant_id) <> ''"
    forbidden = {"quote", "vector", "user", "user_id", "hot_user_id", "password"}
    assert forbidden.isdisjoint(table.c.keys())


def test_ingest_run_keys_statuses_and_project_reference() -> None:
    table = _table(IngestRun.__table__)
    assert [column.name for column in table.primary_key.columns] == ["bus_msg_id"]
    assert _unique_columns(table) == [("event_id",)]
    assert _foreign_keys(table) == [("project_id", "delibero.project.project_id")]
    checks = _checks(table)
    assert checks["ingest_run_status_check"] == "status IN ('accepted', 'done', 'failed')"
    assert checks["ingest_run_event_id_check"] == "btrim(event_id) <> ''"
    assert checks["ingest_run_event_type_check"] == "btrim(event_type) <> ''"
    assert checks["ingest_run_session_id_check"] == "session_id IS NULL OR btrim(session_id) <> ''"
    assert table.c.session_id.nullable is True
    assert table.c.finished_at.nullable is True
    assert _column_names(table).isdisjoint(_FORBIDDEN)
    assert {index.name for index in table.indexes} == set()


def test_ingest_step_primary_key_is_run_and_step() -> None:
    table = _table(IngestStep.__table__)
    assert [column.name for column in table.primary_key.columns] == ["run_id", "step"]
    assert _foreign_keys(table) == [("run_id", "delibero.ingest_run.bus_msg_id")]
    fk = next(iter(table.foreign_key_constraints))
    assert isinstance(fk, ForeignKeyConstraint)
    assert fk.ondelete is None
    checks = _checks(table)
    assert checks["ingest_step_status_check"] == "status IN ('pending', 'done', 'failed')"
    assert (
        checks["ingest_step_step_check"]
        == "step IN ('new', 'vectorize', 'memory', 'delete', 'finalize')"
    )
    assert checks["ingest_step_attempt_count_check"] == "attempt_count >= 0"
    names = _column_names(table)
    assert "metadata" in names
    assert names.isdisjoint(_FORBIDDEN)
    assert {index.name for index in table.indexes} == set()


_FORBIDDEN = {
    "quote",
    "vector",
    "payload",
    "text",
    "embedding",
    "audio",
    "media",
    "media_object_id",
}


def _project_table() -> Table:
    return _table(Project.__table__)


def _table(relation: object) -> Table:
    assert isinstance(relation, Table)
    return relation


def _checks(table: Table) -> dict[str, str]:
    checks: dict[str, str] = {}
    for constraint in table.constraints:
        name = constraint.name
        if isinstance(constraint, CheckConstraint) and isinstance(name, str):
            checks[name] = str(constraint.sqltext)
    return checks


def _unique_columns(table: Table) -> list[tuple[str, ...]]:
    return [
        tuple(column.name for column in constraint.columns)
        for constraint in table.constraints
        if isinstance(constraint, UniqueConstraint)
    ]


def _column_names(table: Table) -> set[str]:
    return {column.name for column in table.columns}


def _foreign_keys(table: Table) -> list[tuple[str, str]]:
    found: list[tuple[str, str]] = []
    for constraint in table.foreign_key_constraints:
        for element in constraint.elements:
            target = f"{element.column.table.fullname}.{element.column.name}"
            found.append((element.parent.name, target))
    return found
