"""The Delibero worker polls the bus and dispatches claimed pipeline steps."""

from __future__ import annotations

from collections.abc import Mapping

from delibero.db import create_database_engine
from delibero.ingest import ClaimedStep
from delibero.orchestrator import reset_pending_attempts, run_iteration
from sqlalchemy import text
from sqlalchemy.engine import Connection

_TENANT = "tenant-1"


class FakeBus:
    """A bus double that leaves messages available after the worker reads them."""

    def __init__(self, messages: list[Mapping[str, object]]) -> None:
        self._messages = messages
        self.read_count = 0

    def read(self, *, visibility_seconds: int) -> Mapping[str, object] | None:
        assert visibility_seconds == 30
        self.read_count += 1
        if not self._messages:
            return None
        return self._messages.pop(0)


class FakeChunks:
    """No existing turn quote is needed for a new transcript."""

    def quote_for_turn(self, *, session_id: str, turn_id: str) -> str | None:
        return None


def test_iteration_accepts_a_message_then_dispatches_its_claimed_step(
    migrated_database: str,
) -> None:
    calls: list[ClaimedStep] = []
    stop = False

    def vectorize(connection: Connection, step: ClaimedStep) -> None:
        nonlocal stop
        calls.append(step)
        stop = True

    engine = create_database_engine(migrated_database)
    try:
        with engine.connect() as connection:
            run_iteration(
                connection,
                bus=FakeBus([_message()]),
                tenant_id=_TENANT,
                chunks=FakeChunks(),
                handlers={"vectorize": vectorize},
                should_stop=lambda: stop,
            )
            rows = connection.execute(
                text(
                    "SELECT step, status, attempt_count FROM delibero.ingest_step "
                    "WHERE run_id = 10 ORDER BY step"
                )
            ).all()
    finally:
        engine.dispose()

    assert [(step.run_id, step.step, step.attempt_count) for step in calls] == [
        (10, "vectorize", 1)
    ]
    assert rows == [
        ("finalize", "pending", 0),
        ("memory", "pending", 0),
        ("new", "done", 0),
        ("vectorize", "done", 1),
    ]


def test_handler_failure_marks_the_step_failed_without_claiming_its_successor(
    migrated_database: str,
) -> None:
    def vectorize(connection: Connection, step: ClaimedStep) -> None:
        raise RuntimeError("embedding unavailable")

    engine = create_database_engine(migrated_database)
    try:
        with engine.connect() as connection:
            run_iteration(
                connection,
                bus=FakeBus([_message()]),
                tenant_id=_TENANT,
                chunks=FakeChunks(),
                handlers={"vectorize": vectorize},
            )
            rows = connection.execute(
                text(
                    "SELECT step, status, attempt_count, last_error FROM delibero.ingest_step "
                    "WHERE run_id = 10 ORDER BY step"
                )
            ).all()
    finally:
        engine.dispose()

    assert rows == [
        ("finalize", "pending", 0, None),
        ("memory", "pending", 0, None),
        ("new", "done", 0, None),
        ("vectorize", "failed", 1, "RuntimeError"),
    ]


def test_startup_reset_releases_a_pending_claim(migrated_database: str) -> None:
    engine = create_database_engine(migrated_database)
    try:
        with engine.connect() as connection:
            connection.execute(
                text(
                    "INSERT INTO delibero.project (project_id, tenant_id) "
                    "VALUES ('project-1', :tenant)"
                ),
                {"tenant": _TENANT},
            )
            connection.execute(
                text(
                    "INSERT INTO delibero.ingest_run "
                    "(bus_msg_id, event_id, event_type, project_id, status) "
                    "VALUES (10, 'event-1', 'transcript.created', 'project-1', 'accepted')"
                )
            )
            connection.execute(
                text(
                    "INSERT INTO delibero.ingest_step (run_id, step, status, attempt_count) "
                    "VALUES (10, 'vectorize', 'pending', 1)"
                )
            )
            connection.commit()
            reset_pending_attempts(connection)
            attempt_count = connection.execute(
                text(
                    "SELECT attempt_count FROM delibero.ingest_step "
                    "WHERE run_id = 10 AND step = 'vectorize'"
                )
            ).scalar_one()
    finally:
        engine.dispose()

    assert attempt_count == 0


def _message() -> dict[str, object]:
    return {
        "bus_msg_id": 10,
        "event_id": "event-1",
        "event_type": "transcript.created",
        "tenant_id": _TENANT,
        "project_id": "project-1",
        "session_id": "session-1",
        "payload": {
            "turn_id": "turn-1",
            "speaker": 7,
            "text": "quoted turn",
            "start": 0,
            "end": 1,
        },
    }
