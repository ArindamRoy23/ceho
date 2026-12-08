"""Accept a bus message into one ingest run and claim its next step."""

from __future__ import annotations

import ast
import threading
from collections.abc import Callable
from pathlib import Path
from typing import Any

import pytest
from delibero.pipeline.accept import IngestRecord, accept_message
from delibero.pipeline.steps import claim_next, claim_step, record_step_failure
from delibero.utils.db import create_database_engine
from sqlalchemy import Engine, text
from sqlalchemy.engine import Connection
from sqlalchemy.exc import IntegrityError

ROOT = Path(__file__).resolve().parents[3]
INGEST = ROOT / "delibero" / "src" / "delibero" / "pipeline" / "accept.py"
_TENANT = "tenant-1"
_QUOTE = "the quoted turn"


class FakeChunks:
    """Chunk port with quotes the test plants. No point store is opened."""

    def __init__(self, quotes: dict[tuple[str, str], str] | None = None) -> None:
        self.quotes = quotes or {}
        self.calls: list[tuple[str, str]] = []

    def quote_for_turn(self, *, session_id: str, turn_id: str) -> str | None:
        self.calls.append((session_id, turn_id))
        return self.quotes.get((session_id, turn_id))


def test_listener_reads_the_supplied_message_and_not_the_producer() -> None:
    source = INGEST.read_text()
    tree = ast.parse(source)
    modules = [
        node.module
        for node in ast.walk(tree)
        if isinstance(node, ast.ImportFrom) and node.module is not None
    ]
    assert "ceho.hot" not in modules
    assert "ceho.models" not in modules
    assert "DATABASE_URL" not in source
    assert "create_engine" not in source


def test_transcript_created_inserts_one_accepted_run(
    migrated_database: str,
) -> None:
    calls: list[str] = []
    engine = create_database_engine(migrated_database)
    try:
        with engine.connect() as connection:
            record = accept(connection, _message(), on_accepted=lambda: calls.append("go"))
            assert record is not None
            assert record.status == "accepted"
            run = _runs(connection)[0]
            project = _projects(connection)[0]
            steps = _steps(connection, run.bus_msg_id)
        assert calls == ["go"]
        assert project.project_id == "project-1"
        assert project.tenant_id == _TENANT
        assert project.latest_bus_msg_id is None
        assert run.event_id == "evt-1"
        assert run.event_type == "transcript.created"
        assert run.session_id == "session-1"
        assert run.status == "accepted"
        assert run.created_at is not None
        assert run.finished_at is None
        assert steps == {
            "new": ("done", 0, None),
            "vectorize": ("pending", 0, None),
            "memory": ("pending", 0, None),
            "finalize": ("pending", 0, None),
        }
        assert "delete" not in steps
        assert not _contains_quote(engine, _QUOTE)
    finally:
        engine.dispose()


def test_recorded_callback_runs_for_a_stored_run_and_a_redelivery(
    migrated_database: str,
) -> None:
    recorded: list[str] = []
    engine = create_database_engine(migrated_database)
    try:
        with engine.connect() as connection:
            accept(
                connection,
                _message(),
                on_recorded=lambda: recorded.append("stored"),
            )
            accept(
                connection,
                _message(),
                on_recorded=lambda: recorded.append("same-message"),
            )
            accept(
                connection,
                _message(bus_msg_id=11),
                on_recorded=lambda: recorded.append("same-event"),
            )
            rejected = accept(
                connection,
                _message(bus_msg_id=12, event_id="evt-bad", event_type="unknown.event"),
                on_recorded=lambda: recorded.append("rejected"),
            )
        assert recorded == ["stored", "same-message", "same-event", "rejected"]
        assert rejected is not None and rejected.status == "failed"
    finally:
        engine.dispose()


def test_recorded_callback_does_not_run_when_no_run_is_stored(
    migrated_database: str,
) -> None:
    recorded: list[str] = []
    engine = create_database_engine(migrated_database)
    try:
        with engine.connect() as connection:
            accept(
                connection,
                _message(tenant_id="other-tenant"),
                on_recorded=lambda: recorded.append("tenant"),
            )
            accept(
                connection,
                _message(event_id="  "),
                on_recorded=lambda: recorded.append("identity"),
            )
            assert _runs(connection) == []
        assert recorded == []
    finally:
        engine.dispose()


def test_redelivery_of_the_same_message_changes_nothing(migrated_database: str) -> None:
    calls: list[str] = []
    engine = create_database_engine(migrated_database)
    try:
        with engine.connect() as connection:
            accept(connection, _message(), on_accepted=lambda: calls.append("go"))
            again = accept(connection, _message(), on_accepted=lambda: calls.append("go"))
            runs = _runs(connection)
            steps = _steps(connection, runs[0].bus_msg_id)
        assert again is None
        assert calls == ["go"]
        assert len(runs) == 1
        assert {step[1] for step in steps.values()} == {0}
    finally:
        engine.dispose()


def test_same_event_id_under_a_new_message_changes_nothing(migrated_database: str) -> None:
    calls: list[str] = []
    engine = create_database_engine(migrated_database)
    try:
        with engine.connect() as connection:
            accept(connection, _message(), on_accepted=lambda: calls.append("go"))
            again = accept(
                connection,
                _message(bus_msg_id=11),
                on_accepted=lambda: calls.append("go"),
            )
            assert len(_runs(connection)) == 1
        assert again is None
        assert calls == ["go"]
    finally:
        engine.dispose()


def test_event_id_is_unique_across_projects(migrated_database: str) -> None:
    engine = create_database_engine(migrated_database)
    try:
        with engine.connect() as connection:
            accept(connection, _message())
            accept(connection, _message(bus_msg_id=11, project_id="project-2", event_id="evt-1"))
            assert [row.project_id for row in _projects(connection)] == ["project-1"]
            assert len(_runs(connection)) == 1
    finally:
        engine.dispose()


def test_another_tenant_inserts_nothing(migrated_database: str) -> None:
    engine = create_database_engine(migrated_database)
    try:
        with engine.connect() as connection:
            connection.execute(
                text(
                    "INSERT INTO delibero.project (project_id, tenant_id, latest_bus_msg_id) "
                    "VALUES ('other-project', 'other-tenant', 5)"
                )
            )
            connection.commit()
            accept(connection, _message(tenant_id="other-tenant", project_id="other-project"))
            accept(connection, _message(tenant_id="other-tenant", project_id="new-project"))
            projects = _projects(connection)
            assert _runs(connection) == []
        assert len(projects) == 1
        assert projects[0].tenant_id == "other-tenant"
        assert projects[0].latest_bus_msg_id == 5
    finally:
        engine.dispose()


def test_session_removed_and_turn_retracted_insert_delete(migrated_database: str) -> None:
    engine = create_database_engine(migrated_database)
    try:
        with engine.connect() as connection:
            accept(connection, _message(event_type="session.removed", bus_msg_id=1, event_id="s"))
            accept(
                connection,
                _message(event_type="turn.retracted", bus_msg_id=2, event_id="t"),
            )
            removed = _steps(connection, 1)
            retracted = _steps(connection, 2)
            retracted_run = _runs(connection)[1]
        assert set(removed) == {"new", "delete", "finalize"}
        assert "vectorize" not in removed
        assert "memory" not in removed
        assert set(retracted) == {"new", "delete", "finalize"}
        assert retracted_run.session_id == "session-1"
        assert retracted_run.status == "accepted"
    finally:
        engine.dispose()


@pytest.mark.parametrize(
    "event_type",
    ["session.created", "session.ended", "principal.removed", "membership.changed"],
)
def test_short_events_insert_new_and_finalize(migrated_database: str, event_type: str) -> None:
    chunks = FakeChunks({("session-1", "18"): _QUOTE})
    engine = create_database_engine(migrated_database)
    message = _message(event_type=event_type, event_id=event_type)
    if event_type == "principal.removed":
        message["session_id"] = "session-1"
    try:
        with engine.connect() as connection:
            accept(connection, message, chunks=chunks)
            steps = _steps(connection, 10)
            run = _runs(connection)[0]
        assert set(steps) == {"new", "finalize"}
        assert steps["new"][0] == "done"
        assert steps["finalize"][0] == "pending"
        if event_type == "principal.removed":
            assert run.session_id is None
        assert chunks.calls == []
    finally:
        engine.dispose()


def test_quote_unchanged_revision_skips_vectorize(migrated_database: str) -> None:
    chunks = FakeChunks({("session-1", "18"): _QUOTE})
    engine = create_database_engine(migrated_database)
    try:
        with engine.connect() as connection:
            accept(connection, _message(event_type="turn.revised"), chunks=chunks)
            assert set(_steps(connection, 10)) == {"new", "finalize"}
        assert chunks.calls == [("session-1", "18")]
    finally:
        engine.dispose()


def test_revision_without_a_chunk_runs_the_quote_path(migrated_database: str) -> None:
    chunks = FakeChunks()
    engine = create_database_engine(migrated_database)
    try:
        with engine.connect() as connection:
            accept(connection, _message(event_type="turn.revised"), chunks=chunks)
            assert set(_steps(connection, 10)) == {"new", "vectorize", "memory", "finalize"}
        assert chunks.calls == [("session-1", "18")]
    finally:
        engine.dispose()


def test_changed_quote_runs_the_quote_path(migrated_database: str) -> None:
    chunks = FakeChunks({("session-1", "18"): "previous quote"})
    engine = create_database_engine(migrated_database)
    try:
        with engine.connect() as connection:
            accept(connection, _message(event_type="turn.revised"), chunks=chunks)
            assert "vectorize" in _steps(connection, 10)
    finally:
        engine.dispose()


def test_later_event_does_not_insert_a_second_project(migrated_database: str) -> None:
    engine = create_database_engine(migrated_database)
    try:
        with engine.connect() as connection:
            accept(connection, _message())
            accept(connection, _message(bus_msg_id=11, event_id="evt-2", tenant_id=_TENANT))
            projects = _projects(connection)
        assert len(projects) == 1
        assert projects[0].tenant_id == _TENANT
        assert projects[0].latest_bus_msg_id is None
    finally:
        engine.dispose()


def test_accept_leaves_an_existing_latest_bus_id(migrated_database: str) -> None:
    engine = create_database_engine(migrated_database)
    try:
        with engine.connect() as connection:
            accept(connection, _message())
            connection.execute(
                text(
                    "UPDATE delibero.project SET latest_bus_msg_id = 40 "
                    "WHERE project_id = 'project-1'"
                )
            )
            connection.commit()
            accept(connection, _message(bus_msg_id=11, event_id="evt-2"))
            assert _projects(connection)[0].latest_bus_msg_id == 40
    finally:
        engine.dispose()


def test_text_path_does_not_require_a_media_pointer(migrated_database: str) -> None:
    engine = create_database_engine(migrated_database)
    try:
        with engine.connect() as connection:
            record = accept(connection, _message())
        assert record is not None and record.status == "accepted"
    finally:
        engine.dispose()


def test_equal_start_and_end_is_accepted(migrated_database: str) -> None:
    engine = create_database_engine(migrated_database)
    try:
        with engine.connect() as connection:
            record = accept(
                connection,
                _message(start="2026-10-31T09:00:00Z", end="2026-10-31T09:00:00Z"),
            )
        assert record is not None and record.status == "accepted"
    finally:
        engine.dispose()


def test_a_large_quote_is_accepted_and_absent_from_postgres(migrated_database: str) -> None:
    quote = "Q" * 20_000
    engine = create_database_engine(migrated_database)
    try:
        with engine.connect() as connection:
            record = accept(connection, _message(text=quote))
            assert record is not None and record.status == "accepted"
        assert not _contains_quote(engine, quote)
    finally:
        engine.dispose()


def test_worker_claims_vectorize_then_memory(migrated_database: str) -> None:
    engine = create_database_engine(migrated_database)
    try:
        with engine.connect() as connection:
            accept(connection, _message())
            first = claim_next(connection)
            second = claim_next(connection)
            assert first is not None
            assert first.step == "vectorize"
            assert first.attempt_count == 1
            assert second is None
            assert _steps(connection, 10)["vectorize"] == ("pending", 1, None)
            assert _steps(connection, 10)["memory"][1] == 0
            connection.execute(
                text(
                    "UPDATE delibero.ingest_step SET status = 'done' "
                    "WHERE run_id = 10 AND step = 'vectorize'"
                )
            )
            connection.commit()
            memory = claim_next(connection)
            assert memory is not None and memory.step == "memory"
            assert _steps(connection, 10)["finalize"][1] == 0
    finally:
        engine.dispose()


def test_later_run_of_the_same_session_waits_while_the_first_is_open(
    migrated_database: str,
) -> None:
    engine = create_database_engine(migrated_database)
    try:
        with engine.connect() as connection:
            accept(connection, _message())
            accept(
                connection,
                _message(bus_msg_id=11, event_id="evt-2", turn_index=19),
            )
            first = claim_next(connection)
            second = claim_next(connection)
            assert first is not None
            assert first.run_id == 10
            assert first.step == "vectorize"
            assert second is None
            _mark_steps_done(connection, 10, ("vectorize", "memory", "finalize"))
            later = claim_next(connection)
            assert later is not None
            assert later.run_id == 11
            assert later.step == "vectorize"
    finally:
        engine.dispose()


def test_another_session_can_be_claimed_while_the_first_step_is_open(
    migrated_database: str,
) -> None:
    engine = create_database_engine(migrated_database)
    try:
        with engine.connect() as connection:
            accept(connection, _message())
            accept(
                connection,
                _message(bus_msg_id=11, event_id="evt-2", session_id="session-2", turn_index=19),
            )
            first = claim_next(connection)
            second = claim_next(connection)
            assert first is not None and first.run_id == 10 and first.step == "vectorize"
            assert second is not None and second.run_id == 11 and second.step == "vectorize"
    finally:
        engine.dispose()


def test_finalize_waits_while_an_older_run_in_the_project_is_open(
    migrated_database: str,
) -> None:
    engine = create_database_engine(migrated_database)
    try:
        with engine.connect() as connection:
            accept(connection, _message())
            accept(
                connection,
                _message(bus_msg_id=11, event_id="evt-2", session_id="session-2", turn_index=19),
            )
            _mark_steps_done(connection, 11, ("vectorize", "memory"))
            claimed = claim_next(connection)
            assert claimed is not None and claimed.run_id == 10 and claimed.step == "vectorize"
            assert claim_next(connection) is None
            _mark_steps_done(connection, 10, ("vectorize", "memory", "finalize"))
            finalize = claim_next(connection)
            assert finalize is not None
            assert finalize.run_id == 11
            assert finalize.step == "finalize"
    finally:
        engine.dispose()


def test_one_of_two_concurrent_claims_wins(migrated_database: str) -> None:
    engine = create_database_engine(migrated_database)
    try:
        with engine.connect() as connection:
            accept(connection, _message())
        barrier = threading.Barrier(2)
        claimed: list[object] = []
        errors: list[BaseException] = []

        def worker() -> None:
            local = create_database_engine(migrated_database)
            try:
                with local.connect() as connection:
                    barrier.wait(timeout=5)
                    claimed.append(claim_next(connection))
            except BaseException as error:  # noqa: BLE001
                errors.append(error)
            finally:
                local.dispose()

        threads = [threading.Thread(target=worker) for _ in range(2)]
        for thread in threads:
            thread.start()
        for thread in threads:
            thread.join(timeout=10)
            assert not thread.is_alive()
        assert errors == []
        winners = [item for item in claimed if item is not None]
        assert len(winners) == 1
        with engine.connect() as connection:
            assert _steps(connection, 10)["vectorize"][1] == 1
    finally:
        engine.dispose()


def test_step_primary_key_rejects_a_second_vectorize_row(migrated_database: str) -> None:
    engine = create_database_engine(migrated_database)
    try:
        with engine.connect() as connection:
            accept(connection, _message())
            with pytest.raises(IntegrityError):
                connection.execute(
                    text(
                        "INSERT INTO delibero.ingest_step (run_id, step, status) "
                        "VALUES (10, 'vectorize', 'pending')"
                    )
                )
    finally:
        engine.dispose()


def test_created_at_is_set_while_the_run_is_accepted(migrated_database: str) -> None:
    engine = create_database_engine(migrated_database)
    try:
        with engine.connect() as connection:
            accept(connection, _message())
            run = _runs(connection)[0]
        assert run.created_at is not None
        assert run.finished_at is None
        assert run.status == "accepted"
    finally:
        engine.dispose()


@pytest.mark.parametrize(
    ("overrides", "error"),
    [
        ({"session_id": None}, "session_id is required"),
        ({"turn_index": None}, "turn_index is required"),
        ({"session_speaker_id": None}, "session_speaker_id is required"),
        ({"text": None}, "text is required"),
        ({"start_at": None}, "start_at is required"),
        ({"end_at": None}, "end_at is required"),
        ({"text": "   "}, "text is empty"),
        (
            {"start_at": "2026-10-31T09:00:02Z", "end_at": "2026-10-31T09:00:01Z"},
            "end_at is before start_at",
        ),
        ({"start_at": 5, "end_at": 3}, "end_at is before start_at"),
        ({"media_object_id": "media-1", "media_start_offset_ms": 0}, "media offset is required"),
        (
            {"media_start_offset_ms": 0, "media_end_offset_ms": 10},
            "media_object_id is required",
        ),
        (
            {"media_object_id": "media-1", "media_start_offset_ms": -1, "media_end_offset_ms": 10},
            "media offset is negative",
        ),
        (
            {"media_object_id": "media-1", "media_start_offset_ms": 20, "media_end_offset_ms": 10},
            "media end offset is before start",
        ),
    ],
)
def test_invalid_transcript_is_a_failed_run(
    migrated_database: str,
    overrides: dict[str, object],
    error: str,
) -> None:
    calls: list[str] = []
    engine = create_database_engine(migrated_database)
    try:
        with engine.connect() as connection:
            record = accept(
                connection,
                _message(**overrides),
                on_accepted=lambda: calls.append("go"),
            )
            run = _runs(connection)[0]
            steps = _steps(connection, run.bus_msg_id)
            project = _projects(connection)[0]
        assert calls == []
        assert record is not None and record.status == "failed"
        assert run.status == "failed"
        assert steps == {"new": ("failed", 0, error)}
        assert "vectorize" not in steps
        assert project.latest_bus_msg_id is None
        assert not _contains_quote(engine, _QUOTE)
    finally:
        engine.dispose()


def test_hot_channel_id_inserts_one_project(migrated_database: str) -> None:
    channel_id = "42"
    engine = create_database_engine(migrated_database)
    try:
        with engine.connect() as connection:
            for event_type, bus_msg_id, event_id in (
                ("session.created", 10, "evt-created"),
                ("session.ended", 11, "evt-ended"),
                ("transcript.created", 12, "evt-transcript"),
            ):
                accept(
                    connection,
                    _message(
                        event_type=event_type,
                        bus_msg_id=bus_msg_id,
                        event_id=event_id,
                        project_id=channel_id,
                        session_id="session-9",
                    ),
                )
            projects = _projects(connection)
            runs = _runs(connection)
        assert [project.project_id for project in projects] == [channel_id]
        assert [run.event_type for run in runs] == [
            "session.created",
            "session.ended",
            "transcript.created",
        ]
        assert {run.project_id for run in runs} == {channel_id}
    finally:
        engine.dispose()


def test_message_without_project_id_is_skipped(migrated_database: str) -> None:
    engine = create_database_engine(migrated_database)
    message = _message()
    del message["project_id"]
    recorded: list[str] = []

    def note_recorded() -> None:
        recorded.append("recorded")

    try:
        with engine.connect() as connection:
            assert accept(connection, message, on_recorded=note_recorded) is None
            assert recorded == []
            assert _runs(connection) == []
            assert _projects(connection) == []
    finally:
        engine.dispose()


@pytest.mark.parametrize(
    ("field", "value"),
    [
        ("event_id", None),
        ("event_id", "  "),
        ("project_id", None),
        ("project_id", "  "),
        ("tenant_id", None),
        ("bus_msg_id", "10"),
        ("bus_msg_id", 1.5),
        ("bus_msg_id", True),
    ],
)
def test_incomplete_identity_inserts_no_run(
    migrated_database: str,
    field: str,
    value: object,
) -> None:
    engine = create_database_engine(migrated_database)
    try:
        with engine.connect() as connection:
            assert accept(connection, _message(**{field: value})) is None
            assert _runs(connection) == []
            assert _projects(connection) == []
    finally:
        engine.dispose()


def test_removal_without_a_session_is_failed(migrated_database: str) -> None:
    engine = create_database_engine(migrated_database)
    try:
        with engine.connect() as connection:
            accept(connection, _message(event_type="session.removed", session_id=None))
            accept(
                connection,
                _message(
                    event_type="turn.retracted",
                    bus_msg_id=11,
                    event_id="evt-2",
                    session_id=None,
                ),
            )
            steps = [_steps(connection, run.bus_msg_id) for run in _runs(connection)]
        assert all(row["new"] == ("failed", 0, "session_id is required") for row in steps)
        assert all("vectorize" not in row for row in steps)
    finally:
        engine.dispose()


def test_retraction_without_a_turn_is_failed(migrated_database: str) -> None:
    engine = create_database_engine(migrated_database)
    try:
        with engine.connect() as connection:
            accept(connection, _message(event_type="turn.retracted", turn_index=None))
            assert _steps(connection, 10)["new"] == ("failed", 0, "turn_index is required")
    finally:
        engine.dispose()


def test_membership_changed_without_a_project_inserts_no_run(migrated_database: str) -> None:
    engine = create_database_engine(migrated_database)
    try:
        with engine.connect() as connection:
            recorded = accept(
                connection,
                _message(event_type="membership.changed", project_id=None),
            )
            assert recorded is None
            assert _runs(connection) == []
    finally:
        engine.dispose()


def test_previous_turn_field_names_are_rejected(migrated_database: str) -> None:
    engine = create_database_engine(migrated_database)
    message = _message()
    message["payload"] = {
        "turn_id": "18",
        "speaker": "7",
        "text": _QUOTE,
        "start": "2026-10-31T09:00:00Z",
        "end": "2026-10-31T09:00:01Z",
    }
    try:
        with engine.connect() as connection:
            record = accept(connection, message)
            step = _steps(connection, 10)["new"]
        assert record is not None and record.status == "failed"
        assert step == ("failed", 0, "turn_index is required")
    finally:
        engine.dispose()


@pytest.mark.parametrize("event_type", ["turn.ready", "session.opened", "session.closed"])
def test_unknown_event_type_is_failed(migrated_database: str, event_type: str) -> None:
    engine = create_database_engine(migrated_database)
    try:
        with engine.connect() as connection:
            record = accept(connection, _message(event_type=event_type))
            steps = _steps(connection, 10)
        assert record is not None and record.status == "failed"
        assert steps == {"new": ("failed", 0, "unknown event type")}
        assert "finalize" not in steps
        assert "vectorize" not in steps
    finally:
        engine.dispose()


@pytest.mark.parametrize(
    "setup",
    ["pending", "failed", "run-failed", "done"],
)
def test_a_blocked_step_is_not_claimed(migrated_database: str, setup: str) -> None:
    engine = create_database_engine(migrated_database)
    try:
        with engine.connect() as connection:
            if setup == "run-failed":
                accept(connection, _message(text=" "))
            else:
                accept(connection, _message())
            if setup == "failed":
                connection.execute(
                    text(
                        "UPDATE delibero.ingest_step SET status = 'failed' "
                        "WHERE run_id = 10 AND step = 'vectorize'"
                    )
                )
                connection.commit()
            if setup == "done":
                connection.execute(
                    text(
                        "UPDATE delibero.ingest_step SET status = 'done' "
                        "WHERE run_id = 10 AND step = 'vectorize'"
                    )
                )
                connection.commit()
                before = _steps(connection, 10)["vectorize"][1]
                assert claim_step(connection, run_id=10, step="vectorize") is None
                assert _steps(connection, 10)["vectorize"][1] == before
                return
            if setup == "pending":
                assert claim_step(connection, run_id=10, step="memory") is None
                assert _steps(connection, 10)["memory"][1] == 0
                return
            assert claim_next(connection) is None
            if setup == "failed":
                assert _steps(connection, 10)["memory"][1] == 0
            else:
                assert "vectorize" not in _steps(connection, 10)
    finally:
        engine.dispose()


def test_step_failure_leaves_the_run_accepted(migrated_database: str) -> None:
    engine = create_database_engine(migrated_database)
    try:
        with engine.connect() as connection:
            accept(connection, _message())
            connection.execute(
                text(
                    "UPDATE delibero.project SET latest_bus_msg_id = 40 "
                    "WHERE project_id = 'project-1'"
                )
            )
            connection.commit()
            claimed = claim_next(connection)
            assert claimed is not None
            record_step_failure(
                connection,
                run_id=claimed.run_id,
                step=claimed.step,
                error="vectorize failed",
            )
            run = _runs(connection)[0]
            step = _steps(connection, 10)["vectorize"]
            assert run.status == "accepted"
            assert run.finished_at is None
            assert step == ("failed", 1, "vectorize failed")
            assert _projects(connection)[0].latest_bus_msg_id == 40
            assert claim_next(connection) is None
    finally:
        engine.dispose()


def test_principal_removed_references_the_project(migrated_database: str) -> None:
    engine = create_database_engine(migrated_database)
    try:
        with engine.connect() as connection:
            accept(connection, _message(event_type="principal.removed", session_id=None))
            run = _runs(connection)[0]
            project = _projects(connection)[0]
        assert run.session_id is None
        assert run.project_id == project.project_id
        assert project.latest_bus_msg_id is None
    finally:
        engine.dispose()


def accept(
    connection: Connection,
    message: dict[str, object],
    *,
    chunks: FakeChunks | None = None,
    on_accepted: Callable[[], None] | None = None,
    on_recorded: Callable[[], None] | None = None,
) -> IngestRecord | None:
    return accept_message(
        connection,
        message,
        tenant_id=_TENANT,
        chunks=chunks or FakeChunks(),
        on_accepted=on_accepted,
        on_recorded=on_recorded,
    )


def _mark_steps_done(connection: Connection, run_id: int, steps: tuple[str, ...]) -> None:
    for step in steps:
        connection.execute(
            text(
                "UPDATE delibero.ingest_step SET status = 'done' "
                "WHERE run_id = :run_id AND step = :step"
            ),
            {"run_id": run_id, "step": step},
        )
    connection.commit()


def _message(**overrides: object) -> dict[str, object]:
    payload: dict[str, object] = {
        "turn_index": 18,
        "session_speaker_id": 7,
        "text": _QUOTE,
        "start_at": "2026-10-31T09:00:00Z",
        "end_at": "2026-10-31T09:00:01Z",
    }
    message: dict[str, object] = {
        "bus_msg_id": 10,
        "event_id": "evt-1",
        "event_type": "transcript.created",
        "tenant_id": _TENANT,
        "project_id": "project-1",
        "session_id": "session-1",
        "payload": payload,
    }
    envelope = {
        "bus_msg_id",
        "event_id",
        "event_type",
        "tenant_id",
        "project_id",
        "session_id",
    }
    for key, value in overrides.items():
        if key in envelope:
            message[key] = value
        else:
            payload[key] = value
    return message


def _runs(connection: Connection) -> list[Any]:
    return list(
        connection.execute(
            text(
                "SELECT bus_msg_id, event_id, event_type, project_id, session_id, status, "
                "created_at, finished_at FROM delibero.ingest_run ORDER BY bus_msg_id"
            )
        ).all()
    )


def _projects(connection: Connection) -> list[Any]:
    return list(
        connection.execute(
            text(
                "SELECT project_id, tenant_id, latest_bus_msg_id "
                "FROM delibero.project ORDER BY project_id"
            )
        ).all()
    )


def _steps(connection: Connection, run_id: int) -> dict[str, tuple[str, int, str | None]]:
    rows = connection.execute(
        text(
            "SELECT step, status, attempt_count, metadata::text, last_error "
            "FROM delibero.ingest_step WHERE run_id = :run_id"
        ),
        {"run_id": run_id},
    ).all()
    found: dict[str, tuple[str, int, str | None]] = {}
    for row in rows:
        assert row.metadata == "{}"
        found[str(row.step)] = (str(row.status), int(row.attempt_count), row.last_error)
    return found


def _contains_quote(engine: Engine, quote: str) -> bool:
    with engine.connect() as connection:
        columns = connection.execute(
            text(
                "SELECT table_name, column_name FROM information_schema.columns "
                "WHERE table_schema = 'delibero' "
                "AND data_type IN ('text', 'jsonb', 'character varying')"
            )
        ).all()
        for column in columns:
            found = connection.execute(
                text(
                    f"SELECT 1 FROM delibero.{column.table_name} "
                    f"WHERE {column.column_name}::text LIKE :quote LIMIT 1"
                ),
                {"quote": f"%{quote}%"},
            ).first()
            if found is not None:
                return True
    return False
