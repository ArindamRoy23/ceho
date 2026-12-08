"""Run the Delibero worker loop, read the bus, and orchestrate ingest steps."""

from __future__ import annotations

import ast
import logging
import threading
from collections.abc import Mapping
from pathlib import Path
from typing import Any

import pytest
from delibero.main import run
from delibero.pipeline.accept import accept_message
from delibero.pipeline.steps import mark_step_done, reset_stale_claims
from delibero.pipeline.worker import StepHandlers, StepWaiting, run_iteration
from delibero.utils.bus import PgmqBusReader
from delibero.utils.db import create_database_engine
from sqlalchemy import text
from sqlalchemy.engine import Connection

ROOT = Path(__file__).resolve().parents[3]
WORKER = ROOT / "delibero" / "src" / "delibero" / "pipeline" / "worker.py"
_TENANT = "tenant-1"
_PROJECT = "project-1"
_QUOTE = "the quoted turn"


class FakeBus:
    """In-memory bus with visibility timeout semantics; never archives or deletes."""

    def __init__(
        self,
        messages: list[dict[str, object]] | None = None,
        *,
        error: BaseException | None = None,
    ) -> None:
        self._queue: list[dict[str, object]] = list(messages or [])
        self.in_flight: list[dict[str, object]] = []
        self.error = error
        self.read_calls = 0
        self.archived = 0
        self.deleted = 0
        self.fail_mark = False

    def read_one(self) -> Mapping[str, object] | None:
        self.read_calls += 1
        if self.error is not None:
            raise self.error
        index = 0
        while index < len(self._queue):
            msg = self._queue[index]
            if msg.get("delibero_accepted") is True:
                index += 1
                continue
            self._queue.pop(index)
            self.in_flight.append(msg)
            return msg
        return None

    def fetch(self, bus_msg_id: int) -> Mapping[str, object] | None:
        for msg in [*self._queue, *self.in_flight]:
            if msg.get("bus_msg_id") == bus_msg_id:
                return msg
        return None

    def mark_recorded(self, bus_msg_id: int) -> None:
        if self.fail_mark:
            raise RuntimeError("mark failed")
        for msg in [*self._queue, *self.in_flight]:
            if msg.get("bus_msg_id") == bus_msg_id:
                msg["delibero_accepted"] = True

    def expire_visibility_timeout(self) -> None:
        """Simulate visibility timeout expiry making unread/unrecorded messages visible again."""
        self._queue.extend(self.in_flight)
        self.in_flight.clear()


class _NoChunks:
    def quote_for_turn(self, *, session_id: str, turn_id: str) -> str | None:
        return None


def test_worker_module_does_not_import_hot_or_query_ceho_core() -> None:
    source = WORKER.read_text()
    tree = ast.parse(source)
    modules = [
        node.module
        for node in ast.walk(tree)
        if isinstance(node, ast.ImportFrom) and node.module is not None
    ]
    assert "ceho.hot" not in modules
    assert "ceho.models" not in modules
    assert "ceho_core" not in source


def test_iteration_accepts_transcript_and_runs_steps_in_order(migrated_database: str) -> None:
    engine = create_database_engine(migrated_database)
    calls: list[tuple[int, str]] = []
    snapshots_during_memory: dict[str, tuple[str, int, str | None]] = {}
    stop = threading.Event()

    try:
        with engine.connect() as connection:
            bus = FakeBus([_message()])

            def on_vectorize(run_id: int, step: str) -> None:
                calls.append((run_id, step))

            def on_memory(run_id: int, step: str) -> None:
                calls.append((run_id, step))
                # While memory is claimed and pending, vectorize is done and finalize is not claimed
                snapshots_during_memory.update(_steps(connection, run_id))
                stop.set()

            def on_delete(run_id: int, step: str) -> None:
                calls.append((run_id, step))

            def on_finalize(run_id: int, step: str) -> None:
                calls.append((run_id, step))

            handlers = StepHandlers(
                vectorize=on_vectorize,
                memory=on_memory,
                delete=on_delete,
                finalize=on_finalize,
            )

            run_iteration(
                connection,
                bus=bus,
                tenant_id=_TENANT,
                chunks=_NoChunks(),
                handlers=handlers,
                stop_event=stop,
            )

            assert calls == [(10, "vectorize"), (10, "memory")]
            assert snapshots_during_memory["vectorize"] == ("done", 1, None)
            assert snapshots_during_memory["memory"] == ("pending", 1, None)
            assert snapshots_during_memory["finalize"] == ("pending", 0, None)
            # After memory returned (even though stop was set during memory), memory is marked done
            # and finalize was NOT claimed.
            after = _steps(connection, 10)
            assert after["vectorize"][0] == "done"
            assert after["memory"][0] == "done"
            assert after["finalize"] == ("pending", 0, None)
            assert _latest(connection, _PROJECT) is None
            assert bus.archived == 0
            assert bus.deleted == 0
            assert _metadata(connection, 10, "vectorize") == {}
            assert not _contains_quote(engine, _QUOTE)
    finally:
        engine.dispose()


def test_recorded_message_stays_on_the_bus_and_the_next_read_skips_it(
    migrated_database: str,
) -> None:
    engine = create_database_engine(migrated_database)
    calls: list[tuple[int, str]] = []
    handlers = _recording_handlers(calls)
    try:
        with engine.connect() as connection:
            bus = FakeBus([_message()])
            run_iteration(
                connection,
                bus=bus,
                tenant_id=_TENANT,
                chunks=_NoChunks(),
                handlers=handlers,
            )
            bus.expire_visibility_timeout()
            bus._queue.append(_message(bus_msg_id=11, event_id="evt-2"))
            run_iteration(
                connection,
                bus=bus,
                tenant_id=_TENANT,
                chunks=_NoChunks(),
                handlers=handlers,
            )
            assert _run_count(connection) == 2
            assert [run_id for run_id, step in calls if step == "vectorize"] == [10, 11]
            assert bus.archived == 0
            assert bus.deleted == 0
            assert bus._queue[0]["delibero_accepted"] is True
            assert bus.in_flight[-1]["delibero_accepted"] is True
    finally:
        engine.dispose()


def test_mark_failure_keeps_the_run_and_retries_the_mark(
    migrated_database: str,
    caplog: pytest.LogCaptureFixture,
) -> None:
    engine = create_database_engine(migrated_database)
    handlers = _recording_handlers([])
    caplog.set_level(logging.WARNING, logger="delibero.pipeline.worker")
    try:
        with engine.connect() as connection:
            bus = FakeBus([_message()])
            bus.fail_mark = True
            run_iteration(
                connection,
                bus=bus,
                tenant_id=_TENANT,
                chunks=_NoChunks(),
                handlers=handlers,
            )
            assert _run_count(connection) == 1
            assert bus.in_flight[0].get("delibero_accepted") is not True
            assert any(record.message == "bus record mark failed" for record in caplog.records)

            bus.fail_mark = False
            bus.expire_visibility_timeout()
            run_iteration(
                connection,
                bus=bus,
                tenant_id=_TENANT,
                chunks=_NoChunks(),
                handlers=handlers,
            )
            assert _run_count(connection) == 1
            assert bus.in_flight[0]["delibero_accepted"] is True
    finally:
        engine.dispose()


def test_duplicate_message_read_does_not_reinvoke_handler(migrated_database: str) -> None:
    engine = create_database_engine(migrated_database)
    calls: list[tuple[int, str]] = []
    handlers = _recording_handlers(calls)
    try:
        with engine.connect() as connection:
            bus = FakeBus([_message(), _message()])
            run_iteration(
                connection,
                bus=bus,
                tenant_id=_TENANT,
                chunks=_NoChunks(),
                handlers=handlers,
            )
            run_iteration(
                connection,
                bus=bus,
                tenant_id=_TENANT,
                chunks=_NoChunks(),
                handlers=handlers,
            )
            assert calls == [(10, "vectorize"), (10, "memory"), (10, "finalize")]
            assert _run_count(connection) == 1
    finally:
        engine.dispose()


def test_session_removed_invokes_delete_and_not_vectorize(migrated_database: str) -> None:
    engine = create_database_engine(migrated_database)
    calls: list[tuple[int, str]] = []
    handlers = _recording_handlers(calls)
    try:
        with engine.connect() as connection:
            bus = FakeBus([_message(event_type="session.removed", event_id="evt-del")])
            run_iteration(
                connection,
                bus=bus,
                tenant_id=_TENANT,
                chunks=_NoChunks(),
                handlers=handlers,
            )
            assert calls == [(10, "delete"), (10, "finalize")]
    finally:
        engine.dispose()


def test_bus_read_error_logs_and_next_iteration_recovers(
    migrated_database: str,
    caplog: pytest.LogCaptureFixture,
) -> None:
    engine = create_database_engine(migrated_database)
    calls: list[tuple[int, str]] = []
    handlers = _recording_handlers(calls)
    caplog.set_level(logging.ERROR, logger="delibero.pipeline.worker")
    try:
        with engine.connect() as connection:
            bus = FakeBus([_message()], error=RuntimeError("bus timeout"))
            run_iteration(
                connection,
                bus=bus,
                tenant_id=_TENANT,
                chunks=_NoChunks(),
                handlers=handlers,
            )
            assert _run_count(connection) == 0
            assert calls == []
            assert any(record.message == "bus read failed" for record in caplog.records)

            bus.error = None
            run_iteration(
                connection,
                bus=bus,
                tenant_id=_TENANT,
                chunks=_NoChunks(),
                handlers=handlers,
            )
            assert _run_count(connection) == 1
            assert calls == [(10, "vectorize"), (10, "memory"), (10, "finalize")]
    finally:
        engine.dispose()


def test_accept_message_failure_leaves_no_run_and_message_readable_after_vt(
    migrated_database: str,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    engine = create_database_engine(migrated_database)
    calls: list[tuple[int, str]] = []
    handlers = _recording_handlers(calls)
    bus = FakeBus([_message()])

    def explode(*args: object, **kwargs: object) -> None:
        raise RuntimeError("db error before commit")

    monkeypatch.setattr("delibero.pipeline.worker.accept_message", explode)
    try:
        with engine.connect() as connection:
            run_iteration(
                connection,
                bus=bus,
                tenant_id=_TENANT,
                chunks=_NoChunks(),
                handlers=handlers,
            )
            assert _run_count(connection) == 0
            assert calls == []
            # Message was not archived or deleted; VT expiry makes it visible again
            bus.expire_visibility_timeout()
            assert bus.read_one() is not None
    finally:
        engine.dispose()


def test_handler_failure_marks_step_failed_and_blocks_later_step(
    migrated_database: str,
) -> None:
    engine = create_database_engine(migrated_database)
    calls: list[tuple[int, str]] = []

    def fail_vectorize(run_id: int, step: str) -> None:
        calls.append((run_id, step))
        raise RuntimeError("embed error")

    handlers = StepHandlers(
        vectorize=fail_vectorize,
        memory=lambda run_id, step: calls.append((run_id, step)),
        delete=lambda run_id, step: calls.append((run_id, step)),
        finalize=lambda run_id, step: calls.append((run_id, step)),
    )
    try:
        with engine.connect() as connection:
            bus = FakeBus([_message()])
            run_iteration(
                connection,
                bus=bus,
                tenant_id=_TENANT,
                chunks=_NoChunks(),
                handlers=handlers,
            )
            assert calls == [(10, "vectorize")]
            steps = _steps(connection, 10)
            assert steps["vectorize"] == ("failed", 1, "embed error")
            assert steps["memory"] == ("pending", 0, None)
            assert _run_status(connection, 10) == "accepted"
            assert _latest(connection, _PROJECT) is None
    finally:
        engine.dispose()


def test_startup_reset_reclaims_pending_step_left_at_attempt_one(
    migrated_database: str,
) -> None:
    engine = create_database_engine(migrated_database)
    calls: list[tuple[int, str]] = []
    handlers = _recording_handlers(calls)
    try:
        with engine.connect() as connection:
            accept_message(connection, _message(), tenant_id=_TENANT, chunks=_NoChunks())
            # Simulate previous worker crash after claiming vectorize
            connection.execute(
                text(
                    "UPDATE delibero.ingest_step SET attempt_count = 1 "
                    "WHERE run_id = 10 AND step = 'vectorize'"
                )
            )
            connection.commit()

            reset_count = reset_stale_claims(connection)
            assert reset_count == 1
            assert _steps(connection, 10)["vectorize"] == ("pending", 0, None)

            run_iteration(
                connection,
                bus=FakeBus(),
                tenant_id=_TENANT,
                chunks=_NoChunks(),
                handlers=handlers,
            )
            assert calls == [(10, "vectorize"), (10, "memory"), (10, "finalize")]
    finally:
        engine.dispose()


def test_two_runs_claim_earlier_first_and_failure_does_not_block_other_run(
    migrated_database: str,
) -> None:
    engine = create_database_engine(migrated_database)
    calls: list[tuple[int, str]] = []
    lock = threading.Lock()

    def vectorize_handler(run_id: int, step: str) -> None:
        with lock:
            calls.append((run_id, step))
        if run_id == 10:
            raise RuntimeError("run 10 failed")

    def record(run_id: int, step: str) -> None:
        with lock:
            calls.append((run_id, step))

    handlers = StepHandlers(
        vectorize=vectorize_handler,
        memory=record,
        delete=record,
        finalize=record,
    )
    try:
        with engine.connect() as connection:
            accept_message(
                connection,
                _message(bus_msg_id=10, event_id="e1"),
                tenant_id=_TENANT,
                chunks=_NoChunks(),
            )
            accept_message(
                connection,
                _message(bus_msg_id=11, event_id="e2", session_id="session-2"),
                tenant_id=_TENANT,
                chunks=_NoChunks(),
            )
            run_iteration(
                connection,
                bus=FakeBus(),
                tenant_id=_TENANT,
                chunks=_NoChunks(),
                handlers=handlers,
            )
            assert (10, "vectorize") in calls
            assert (11, "vectorize") in calls
            assert (11, "memory") in calls
            assert (11, "finalize") not in calls
            assert (10, "memory") not in calls
            assert _steps(connection, 11)["finalize"] == ("pending", 0, None)
    finally:
        engine.dispose()


def test_same_session_finishes_the_older_run_before_the_newer_one(
    migrated_database: str,
) -> None:
    engine = create_database_engine(migrated_database)
    calls: list[tuple[int, str]] = []
    handlers = _recording_handlers(calls)
    try:
        with engine.connect() as connection:
            accept_message(connection, _message(), tenant_id=_TENANT, chunks=_NoChunks())
            accept_message(
                connection,
                _message(bus_msg_id=11, event_id="e2"),
                tenant_id=_TENANT,
                chunks=_NoChunks(),
            )
            run_iteration(
                connection,
                bus=FakeBus(),
                tenant_id=_TENANT,
                chunks=_NoChunks(),
                handlers=handlers,
            )
            assert calls == [
                (10, "vectorize"),
                (10, "memory"),
                (10, "finalize"),
                (11, "vectorize"),
                (11, "memory"),
                (11, "finalize"),
            ]
    finally:
        engine.dispose()


def test_two_sessions_run_vectorize_together(migrated_database: str) -> None:
    engine = create_database_engine(migrated_database)
    barrier = threading.Barrier(2)

    def on_vectorize(run_id: int, step: str) -> None:
        barrier.wait(timeout=5)

    handlers = StepHandlers(
        vectorize=on_vectorize,
        memory=lambda run_id, step: None,
        delete=lambda run_id, step: None,
        finalize=lambda run_id, step: None,
    )
    try:
        with engine.connect() as connection:
            accept_message(connection, _message(), tenant_id=_TENANT, chunks=_NoChunks())
            accept_message(
                connection,
                _message(bus_msg_id=11, event_id="e2", session_id="session-2"),
                tenant_id=_TENANT,
                chunks=_NoChunks(),
            )
            run_iteration(
                connection,
                bus=FakeBus(),
                tenant_id=_TENANT,
                chunks=_NoChunks(),
                handlers=handlers,
            )
            assert not barrier.broken
            assert _steps(connection, 10)["vectorize"][0] == "done"
            assert _steps(connection, 11)["vectorize"][0] == "done"
    finally:
        engine.dispose()


def test_unknown_event_type_calls_no_handler(migrated_database: str) -> None:
    engine = create_database_engine(migrated_database)
    calls: list[tuple[int, str]] = []
    handlers = _recording_handlers(calls)
    try:
        with engine.connect() as connection:
            bus = FakeBus([_message(event_type="unknown.event", event_id="evt-u")])
            run_iteration(
                connection,
                bus=bus,
                tenant_id=_TENANT,
                chunks=_NoChunks(),
                handlers=handlers,
            )
            assert _run_status(connection, 10) == "failed"
            assert calls == []
    finally:
        engine.dispose()


def test_entrypoint_stays_in_loop_until_stopped_and_exits_zero(
    migrated_database: str,
) -> None:
    calls: list[tuple[int, str]] = []
    stop = threading.Event()
    bus = FakeBus([_message()])

    def on_finalize(run_id: int, step: str) -> None:
        calls.append((run_id, step))
        stop.set()

    handlers = StepHandlers(
        vectorize=lambda run_id, step: calls.append((run_id, step)),
        memory=lambda run_id, step: calls.append((run_id, step)),
        delete=lambda run_id, step: calls.append((run_id, step)),
        finalize=on_finalize,
    )
    env = {
        "LOG_LEVEL": "INFO",
        "DELIBERO_DATABASE_URL": migrated_database,
        "DELIBERO_EMBEDDING_MODEL_ID": "text-model",
        "DELIBERO_PROMPT_VERSION": "prompt-1",
        "DELIBERO_TENANT_ID": _TENANT,
        "DELIBERO_BUS_URL": "pgmq://ceho",
        "DELIBERO_QDRANT_URL": "http://qdrant:6333",
        "DELIBERO_LLM_MODEL": "openrouter/anthropic/claude-3.5-sonnet",
        "DELIBERO_POLL_INTERVAL_SECONDS": "0.01",
    }

    code = run(env, bus=bus, chunks=_NoChunks(), handlers=handlers, stop_event=stop)
    assert code == 0
    assert calls == [(10, "vectorize"), (10, "memory"), (10, "finalize")]


def test_reader_returns_the_oldest_visible_unaccepted_message(
    migrated_database: str,
) -> None:
    engine = create_database_engine(migrated_database)
    try:
        with engine.begin() as connection:
            connection.execute(text("CREATE SCHEMA IF NOT EXISTS pgmq"))
            connection.execute(
                text(
                    "CREATE TABLE pgmq.q_ceho ("
                    "msg_id bigint PRIMARY KEY, "
                    "read_ct integer NOT NULL DEFAULT 0, "
                    "enqueued_at timestamptz NOT NULL DEFAULT now(), "
                    "vt timestamptz NOT NULL, "
                    "message jsonb NOT NULL)"
                )
            )
            connection.execute(
                text(
                    "INSERT INTO pgmq.q_ceho (msg_id, vt, message) VALUES "
                    "(1, clock_timestamp(), CAST(:old AS jsonb)), "
                    "(2, clock_timestamp(), CAST(:fresh AS jsonb)), "
                    "(3, clock_timestamp() + interval '1 hour', CAST(:hidden AS jsonb))"
                ),
                {
                    "old": '{"event_id":"old"}',
                    "fresh": '{"event_id":"fresh","delibero_accepted":false}',
                    "hidden": '{"event_id":"hidden"}',
                },
            )
        reader = PgmqBusReader(
            bus_url="pgmq://ceho",
            database_url=migrated_database,
            visibility_timeout_seconds=30,
        )
        try:
            first = reader.read_one()
            assert first is not None
            assert first["bus_msg_id"] == 1
            reader.mark_recorded(1)
            with engine.begin() as connection:
                connection.execute(
                    text(
                        "UPDATE pgmq.q_ceho SET vt = clock_timestamp() - interval '1 second' "
                        "WHERE msg_id IN (1, 2)"
                    )
                )
                stored = connection.execute(
                    text("SELECT message, read_ct FROM pgmq.q_ceho WHERE msg_id = 1")
                ).one()
                index = connection.execute(
                    text(
                        "SELECT indexdef FROM pg_indexes "
                        "WHERE schemaname = 'pgmq' AND indexname = 'q_ceho_unaccepted'"
                    )
                ).scalar_one()
            assert stored.message["delibero_accepted"] is True
            assert int(stored.read_ct) == 1
            assert "delibero_accepted" in str(index)
            second = reader.read_one()
            assert second is not None
            assert second["bus_msg_id"] == 2
            reader.mark_recorded(2)
            with engine.begin() as connection:
                connection.execute(
                    text(
                        "UPDATE pgmq.q_ceho SET vt = clock_timestamp() - interval '1 second' "
                        "WHERE msg_id = 2"
                    )
                )
            assert reader.read_one() is None
        finally:
            reader.close()
    finally:
        engine.dispose()


def test_mark_step_done_leaves_metadata_and_latest_unchanged(migrated_database: str) -> None:
    engine = create_database_engine(migrated_database)
    try:
        with engine.connect() as connection:
            accept_message(connection, _message(), tenant_id=_TENANT, chunks=_NoChunks())
            mark_step_done(connection, run_id=10, step="vectorize")
            assert _steps(connection, 10)["vectorize"][0] == "done"
            assert _metadata(connection, 10, "vectorize") == {}
            assert _latest(connection, _PROJECT) is None
    finally:
        engine.dispose()


def test_waiting_handler_leaves_the_step_pending(migrated_database: str) -> None:
    engine = create_database_engine(migrated_database)
    try:
        with engine.connect() as connection:
            bus = FakeBus([_message()])
            calls = 0

            def wait(run_id: int, step: str) -> None:
                nonlocal calls
                calls += 1
                raise StepWaiting()

            run_iteration(
                connection,
                bus=bus,
                tenant_id=_TENANT,
                chunks=_NoChunks(),
                handlers=StepHandlers(vectorize=wait, memory=wait, delete=wait, finalize=wait),
            )
            assert calls == 1
            assert _steps(connection, 10)["vectorize"] == ("pending", 0, None)
    finally:
        engine.dispose()


def _recording_handlers(calls: list[tuple[int, str]]) -> StepHandlers:
    def record(run_id: int, step: str) -> None:
        calls.append((run_id, step))

    return StepHandlers(vectorize=record, memory=record, delete=record, finalize=record)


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
        "project_id": _PROJECT,
        "session_id": "session-1",
        "payload": payload,
    }
    envelope = {"bus_msg_id", "event_id", "event_type", "tenant_id", "project_id", "session_id"}
    for key, value in overrides.items():
        if key in envelope:
            message[key] = value
        else:
            payload[key] = value
    return message


def _steps(connection: Connection, run_id: int) -> dict[str, tuple[str, int, str | None]]:
    rows = connection.execute(
        text(
            "SELECT step, status, attempt_count, last_error "
            "FROM delibero.ingest_step WHERE run_id = :run_id"
        ),
        {"run_id": run_id},
    ).all()
    return {
        str(row.step): (str(row.status), int(row.attempt_count), row.last_error) for row in rows
    }


def _metadata(connection: Connection, run_id: int, step: str) -> dict[str, object]:
    raw = connection.execute(
        text("SELECT metadata FROM delibero.ingest_step WHERE run_id = :run_id AND step = :step"),
        {"run_id": run_id, "step": step},
    ).scalar_one()
    assert isinstance(raw, dict)
    return raw


def _run_count(connection: Connection) -> int:
    return int(connection.execute(text("SELECT count(*) FROM delibero.ingest_run")).scalar_one())


def _run_status(connection: Connection, run_id: int) -> str:
    return str(
        connection.execute(
            text("SELECT status FROM delibero.ingest_run WHERE bus_msg_id = :run_id"),
            {"run_id": run_id},
        ).scalar_one()
    )


def _latest(connection: Connection, project_id: str) -> int | None:
    value = connection.execute(
        text("SELECT latest_bus_msg_id FROM delibero.project WHERE project_id = :project_id"),
        {"project_id": project_id},
    ).scalar_one()
    return None if value is None else int(value)


def _contains_quote(engine: Any, quote: str) -> bool:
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
