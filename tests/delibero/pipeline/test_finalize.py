"""Finalize an ingest run: mark Qdrant points ready, commit done, advance latest_bus_msg_id."""

from __future__ import annotations

import ast
import logging
from collections.abc import Mapping
from pathlib import Path
from typing import Any

import pytest
from delibero.pipeline.accept import accept_message
from delibero.pipeline.finalize import (
    MAX_ATTEMPTS,
    claim_retryable_step,
    delete_failed_run_points,
    finalize_run,
    handle_step_failure,
    next_latest_bus_msg_id,
)
from delibero.utils.db import create_database_engine
from delibero.utils.qdrant.store import (
    QdrantFinalizeStore,
    StoreError,
    delete_points_path,
    event_id_filter,
    ready_search_filter,
    set_payload_path,
)
from sqlalchemy import text
from sqlalchemy.engine import Connection

ROOT = Path(__file__).resolve().parents[3]
FINALIZE = ROOT / "delibero" / "src" / "delibero" / "pipeline" / "finalize.py"
_TENANT = "tenant-1"
_PROJECT = "project-1"


class MemoryPointStore:
    """In-memory chunks + memories store supporting ready-only search and event_id filters."""

    def __init__(self) -> None:
        self.chunks: dict[str, dict[str, object]] = {}
        self.memories: dict[str, dict[str, object]] = {}
        self.set_ready_calls: list[str] = []
        self.delete_calls: list[str] = []
        self.fail_set_ready = False
        self.fail_delete = False

    def add_chunk(self, point_id: str, payload: dict[str, object]) -> None:
        self.chunks[point_id] = dict(payload)

    def add_memory(self, point_id: str, payload: dict[str, object]) -> None:
        self.memories[point_id] = dict(payload)

    def set_ready(self, *, event_id: str) -> None:
        self.set_ready_calls.append(event_id)
        if self.fail_set_ready:
            raise StoreError("point was not acknowledged")
        for collection in (self.chunks, self.memories):
            for payload in collection.values():
                if payload.get("event_id") == event_id:
                    payload["ready"] = True

    def delete_by_event_id(self, *, event_id: str) -> None:
        self.delete_calls.append(event_id)
        if self.fail_delete:
            raise StoreError("point was not acknowledged")
        for collection in (self.chunks, self.memories):
            for point_id in [
                key for key, value in collection.items() if value.get("event_id") == event_id
            ]:
                del collection[point_id]

    def search_ready(self, *, project_id: str) -> list[dict[str, object]]:
        """Search returns only points with ready=True."""
        hits: list[dict[str, object]] = []
        for collection in (self.chunks, self.memories):
            for payload in collection.values():
                if payload.get("project_id") == project_id and payload.get("ready") is True:
                    hits.append(payload)
        return hits


class RecordingTransport:
    def __init__(self, *, acknowledged: bool = True, status_code: int = 200) -> None:
        self.calls: list[tuple[str, str, Mapping[str, object]]] = []
        self.acknowledged = acknowledged
        self.status_code = status_code

    def request(
        self,
        method: str,
        path: str,
        body: Mapping[str, object],
    ) -> Any:
        self.calls.append((method, path, body))
        return _Response(self.status_code, self.acknowledged)


class _Response:
    def __init__(self, status_code: int, acknowledged: bool) -> None:
        self.status_code = status_code
        self.acknowledged = acknowledged


def test_finalize_module_has_no_model_or_producer_imports() -> None:
    source = FINALIZE.read_text()
    tree = ast.parse(source)
    modules = [
        node.module
        for node in ast.walk(tree)
        if isinstance(node, ast.ImportFrom) and node.module is not None
    ]
    assert "ceho.hot" not in modules
    assert "ceho.models" not in modules
    assert "litellm" not in modules
    assert "pydantic_ai" not in modules
    assert "delibero_topic" not in source
    assert "delibero_ask" not in source
    assert "delibero_vote" not in source


def test_next_latest_bus_msg_id_never_moves_backward_and_rejects_invalid() -> None:
    assert next_latest_bus_msg_id(None, 10) == 10
    assert next_latest_bus_msg_id(100, 105) == 105
    assert next_latest_bus_msg_id(105, 104) == 105
    assert next_latest_bus_msg_id(105, 105) == 105
    with pytest.raises(ValueError, match="bus_msg_id"):
        next_latest_bus_msg_id(10, None)
    with pytest.raises(ValueError, match="bus_msg_id"):
        next_latest_bus_msg_id(10, -1)


def test_qdrant_finalize_store_filters_strictly_by_event_id_and_waits() -> None:
    transport = RecordingTransport()
    store = QdrantFinalizeStore(transport)

    store.set_ready(event_id="evt-1")
    assert len(transport.calls) == 2
    assert transport.calls[0] == (
        "POST",
        set_payload_path("chunks"),
        {"payload": {"ready": True}, "filter": event_id_filter("evt-1")},
    )
    assert transport.calls[1] == (
        "POST",
        set_payload_path("memories"),
        {"payload": {"ready": True}, "filter": event_id_filter("evt-1")},
    )
    assert "wait=true" in transport.calls[0][1]

    store.delete_by_event_id(event_id="evt-1")
    assert transport.calls[2] == (
        "POST",
        delete_points_path("chunks"),
        {"filter": event_id_filter("evt-1")},
    )
    assert transport.calls[3] == (
        "POST",
        delete_points_path("memories"),
        {"filter": event_id_filter("evt-1")},
    )

    ready_filter = ready_search_filter(tenant_id=_TENANT, project_id=_PROJECT)
    must = ready_filter["must"]
    assert isinstance(must, list)
    assert {"key": "ready", "match": {"value": True}} in must
    assert {"key": "tenant_id", "match": {"value": _TENANT}} in must
    assert {"key": "project_id", "match": {"value": _PROJECT}} in must


def test_qdrant_finalize_store_rejects_unacknowledged_or_blank_event_id() -> None:
    transport = RecordingTransport(acknowledged=False)
    store = QdrantFinalizeStore(transport)
    with pytest.raises(StoreError, match="point was not acknowledged"):
        store.set_ready(event_id="evt-1")
    with pytest.raises(StoreError, match="point was not acknowledged"):
        store.delete_by_event_id(event_id="evt-1")
    with pytest.raises(ValueError, match="event_id"):
        event_id_filter("   ")


def test_finalize_marks_points_ready_commits_done_and_advances_latest(
    migrated_database: str,
) -> None:
    engine = create_database_engine(migrated_database)
    points = MemoryPointStore()
    points.add_chunk(
        "c-1",
        {"event_id": "evt-1", "project_id": _PROJECT, "quote": "hello", "ready": False},
    )
    points.add_memory(
        "m-1",
        {"event_id": "evt-1", "project_id": _PROJECT, "text": "summary", "ready": False},
    )
    # Neighbor point whose quote mentions evt-1 must remain ready=False
    points.add_chunk(
        "c-neighbor",
        {
            "event_id": "evt-2",
            "project_id": _PROJECT,
            "quote": "mentions evt-1 in text",
            "ready": False,
        },
    )
    try:
        with engine.connect() as connection:
            _accept(connection, _message(bus_msg_id=10, event_id="evt-1"))
            _mark_steps_done(connection, 10, ("vectorize", "memory"))

            # Not visible to search before finalize
            assert points.search_ready(project_id=_PROJECT) == []

            outcome = finalize_run(connection, run_id=10, points=points)
            assert outcome.status == "done"

            assert points.chunks["c-1"]["ready"] is True
            assert points.memories["m-1"]["ready"] is True
            assert points.chunks["c-neighbor"]["ready"] is False
            assert len(points.search_ready(project_id=_PROJECT)) == 2

            run = _run(connection, 10)
            assert run.status == "done"
            assert run.finished_at is not None
            assert _steps(connection, 10)["finalize"][0] == "done"
            assert _latest(connection, _PROJECT) == 10
    finally:
        engine.dispose()


def test_latest_bus_id_advances_only_when_greater_and_isolates_projects(
    migrated_database: str,
) -> None:
    engine = create_database_engine(migrated_database)
    points = MemoryPointStore()
    try:
        with engine.connect() as connection:
            _accept(connection, _message(bus_msg_id=100, event_id="evt-100"))
            _accept(connection, _message(bus_msg_id=104, event_id="evt-104"))
            _accept(connection, _message(bus_msg_id=105, event_id="evt-105"))
            _accept(
                connection,
                _message(bus_msg_id=9, event_id="evt-b", project_id="project-2"),
            )
            for run_id in (100, 104, 105):
                _mark_steps_done(connection, run_id, ("vectorize", "memory"))

            assert finalize_run(connection, run_id=100, points=points).status == "done"
            assert _latest(connection, _PROJECT) == 100
            assert _latest(connection, "project-2") is None

            assert finalize_run(connection, run_id=105, points=points).status == "done"
            assert _latest(connection, _PROJECT) == 105
            updated_at_105 = _project_updated_at(connection, _PROJECT)

            # Out-of-order smaller id finishes without reducing latest_bus_msg_id
            # or bumping updated_at.
            assert finalize_run(connection, run_id=104, points=points).status == "done"
            assert _latest(connection, _PROJECT) == 105
            assert _project_updated_at(connection, _PROJECT) == updated_at_105

            # Retrying already-done run 105 is a no-op
            assert finalize_run(connection, run_id=105, points=points).status == "done"
            assert _latest(connection, _PROJECT) == 105
            assert _run_count(connection) == 4
    finally:
        engine.dispose()


def test_interleaved_projects_and_out_of_order_completion(migrated_database: str) -> None:
    engine = create_database_engine(migrated_database)
    points = MemoryPointStore()
    try:
        with engine.connect() as connection:
            _accept(connection, _message(bus_msg_id=104, event_id="evt-a104", project_id="p-a"))
            _accept(connection, _message(bus_msg_id=105, event_id="evt-a105", project_id="p-a"))
            _accept(connection, _message(bus_msg_id=106, event_id="evt-b106", project_id="p-b"))
            _mark_steps_done(connection, 105, ("vectorize", "memory"))
            _mark_steps_done(connection, 106, ("vectorize", "memory"))

            # 105 finishes while 104 is still pending in memory
            assert finalize_run(connection, run_id=105, points=points).status == "done"
            assert _latest(connection, "p-a") == 105
            assert _run(connection, 104).status == "accepted"
            assert _latest(connection, "p-b") is None

            assert finalize_run(connection, run_id=106, points=points).status == "done"
            assert _latest(connection, "p-a") == 105
            assert _latest(connection, "p-b") == 106
    finally:
        engine.dispose()


def test_finalize_for_short_event_with_zero_points_still_finishes(
    migrated_database: str,
) -> None:
    engine = create_database_engine(migrated_database)
    points = MemoryPointStore()
    try:
        with engine.connect() as connection:
            _accept(
                connection,
                _message(bus_msg_id=20, event_id="evt-open", event_type="session.created"),
            )
            outcome = finalize_run(connection, run_id=20, points=points)
            assert outcome.status == "done"
            assert _run(connection, 20).status == "done"
            assert _latest(connection, _PROJECT) == 20
    finally:
        engine.dispose()


def test_crash_after_qdrant_ack_before_pg_commit_retries_cleanly(
    migrated_database: str,
) -> None:
    engine = create_database_engine(migrated_database)
    points = MemoryPointStore()
    points.add_chunk("c-1", {"event_id": "evt-1", "project_id": _PROJECT, "ready": False})
    try:
        with engine.connect() as connection:
            _accept(connection, _message(bus_msg_id=10, event_id="evt-1"))
            _mark_steps_done(connection, 10, ("vectorize", "memory"))

            # Simulate crash right after Qdrant acknowledges, before PG commits
            def crash_before_commit() -> None:
                raise RuntimeError("process killed before commit")

            with pytest.raises(RuntimeError, match="process killed"):
                finalize_run(
                    connection,
                    run_id=10,
                    points=points,
                    _before_commit=crash_before_commit,
                )

            # Qdrant saw ready=True, but PG did NOT commit
            assert points.chunks["c-1"]["ready"] is True
            assert _run(connection, 10).status == "accepted"
            assert _latest(connection, _PROJECT) is None

            # Retry sets ready=True again and commits once
            outcome = finalize_run(connection, run_id=10, points=points)
            assert outcome.status == "done"
            assert points.set_ready_calls == ["evt-1", "evt-1"]
            assert _run(connection, 10).status == "done"
            assert _latest(connection, _PROJECT) == 10
            assert len(points.chunks) == 1
    finally:
        engine.dispose()


def test_qdrant_error_in_finalize_does_not_commit_postgres(migrated_database: str) -> None:
    engine = create_database_engine(migrated_database)
    points = MemoryPointStore()
    points.fail_set_ready = True
    try:
        with engine.connect() as connection:
            _accept(connection, _message(bus_msg_id=10, event_id="evt-1"))
            _mark_steps_done(connection, 10, ("vectorize", "memory"))

            outcome = finalize_run(connection, run_id=10, points=points)
            assert outcome.status == "error"
            assert _run(connection, 10).status == "accepted"
            assert _run(connection, 10).finished_at is None
            assert _latest(connection, _PROJECT) is None
    finally:
        engine.dispose()


def test_finalize_refuses_when_earlier_step_is_unfinished(migrated_database: str) -> None:
    engine = create_database_engine(migrated_database)
    points = MemoryPointStore()
    points.add_chunk("c-1", {"event_id": "evt-1", "project_id": _PROJECT, "ready": False})
    try:
        with engine.connect() as connection:
            _accept(connection, _message(bus_msg_id=10, event_id="evt-1"))
            _mark_steps_done(connection, 10, ("vectorize",))
            # memory is still pending
            outcome = finalize_run(connection, run_id=10, points=points)
            assert outcome.status == "not_ready"
            assert points.set_ready_calls == []
            assert _run(connection, 10).status == "accepted"
            assert _latest(connection, _PROJECT) is None
    finally:
        engine.dispose()


def test_attempt_budget_retries_four_times_and_fails_on_fifth(migrated_database: str) -> None:
    assert MAX_ATTEMPTS == 5
    engine = create_database_engine(migrated_database)
    points = MemoryPointStore()
    points.add_chunk("c-1", {"event_id": "evt-1", "project_id": _PROJECT, "ready": False})
    points.add_memory("m-1", {"event_id": "evt-1", "project_id": _PROJECT, "ready": False})
    points.add_chunk("c-other", {"event_id": "evt-other", "project_id": _PROJECT, "ready": True})
    try:
        with engine.connect() as connection:
            _accept(connection, _message(bus_msg_id=10, event_id="evt-1"))
            _mark_steps_done(connection, 10, ("vectorize",))

            for attempt in range(1, 5):
                claimed = claim_retryable_step(connection, run_id=10, step="memory")
                assert claimed is not None
                assert claimed.attempt_count == attempt
                outcome = handle_step_failure(
                    connection,
                    run_id=10,
                    step="memory",
                    error=f"boom {attempt}",
                    points=points,
                )
                assert outcome.status == "retryable"
                assert _run(connection, 10).status == "accepted"
                assert _run(connection, 10).finished_at is None
                assert _steps(connection, 10)["memory"] == ("pending", attempt, f"boom {attempt}")
                assert "c-1" in points.chunks
                assert "m-1" in points.memories
                assert _latest(connection, _PROJECT) is None

            # Fifth failure is terminal
            fifth = claim_retryable_step(connection, run_id=10, step="memory")
            assert fifth is not None and fifth.attempt_count == 5
            terminal = handle_step_failure(
                connection,
                run_id=10,
                step="memory",
                error="boom 5",
                points=points,
            )
            assert terminal.status == "failed"
            assert _run(connection, 10).status == "failed"
            assert _run(connection, 10).finished_at is not None
            assert _steps(connection, 10)["memory"] == ("failed", 5, "boom 5")
            assert _latest(connection, _PROJECT) is None
            assert "c-1" not in points.chunks
            assert "m-1" not in points.memories
            assert "c-other" in points.chunks
            # Search does not see the failed run's points
            assert [hit["event_id"] for hit in points.search_ready(project_id=_PROJECT)] == [
                "evt-other"
            ]

            # Repeating failed-run deletion is idempotent and preserves other event's point
            delete_failed_run_points(connection, run_id=10, points=points)
            assert "c-1" not in points.chunks
            assert "c-other" in points.chunks
    finally:
        engine.dispose()


def test_unacknowledged_failure_deletion_leaves_run_unfinished(migrated_database: str) -> None:
    engine = create_database_engine(migrated_database)
    points = MemoryPointStore()
    points.add_chunk("c-1", {"event_id": "evt-1", "project_id": _PROJECT, "ready": False})
    points.fail_delete = True
    try:
        with engine.connect() as connection:
            _accept(connection, _message(bus_msg_id=10, event_id="evt-1"))
            _mark_steps_done(connection, 10, ("vectorize",))
            connection.execute(
                text(
                    "UPDATE delibero.ingest_step SET attempt_count = 5 "
                    "WHERE run_id = 10 AND step = 'memory'"
                )
            )
            connection.commit()

            outcome = handle_step_failure(
                connection,
                run_id=10,
                step="memory",
                error="boom 5",
                points=points,
            )
            assert outcome.status == "delete_failed"
            assert _run(connection, 10).status == "accepted"
            assert _run(connection, 10).finished_at is None
            assert _latest(connection, _PROJECT) is None
            assert "c-1" in points.chunks

            # Retry once Qdrant recovers
            points.fail_delete = False
            retry = handle_step_failure(
                connection,
                run_id=10,
                step="memory",
                error="boom 5",
                points=points,
            )
            assert retry.status == "failed"
            assert _run(connection, 10).status == "failed"
            assert "c-1" not in points.chunks
    finally:
        engine.dispose()


def test_logs_carry_ids_and_attempt_count_without_payloads(
    migrated_database: str,
    caplog: pytest.LogCaptureFixture,
) -> None:
    engine = create_database_engine(migrated_database)
    points = MemoryPointStore()
    secret_quote = "DO_NOT_LOG_THIS_QUOTE"
    points.add_chunk(
        "c-1",
        {"event_id": "evt-1", "project_id": _PROJECT, "quote": secret_quote, "ready": False},
    )
    caplog.set_level(logging.DEBUG, logger="delibero.pipeline.finalize")
    try:
        with engine.connect() as connection:
            _accept(connection, _message(bus_msg_id=10, event_id="evt-1"))
            _mark_steps_done(connection, 10, ("vectorize", "memory"))
            finalize_run(connection, run_id=10, points=points)
    finally:
        engine.dispose()

    done_logs = [record for record in caplog.records if record.message == "run finalized"]
    assert done_logs
    fields = done_logs[-1].delibero_fields  # type: ignore[attr-defined]
    assert fields["bus_msg_id"] == 10
    assert fields["event_id"] == "evt-1"
    assert fields["project_id"] == _PROJECT
    assert "attempt_count" in fields
    assert secret_quote not in caplog.text


class _NoChunks:
    def quote_for_turn(self, *, session_id: str, turn_id: str) -> str | None:
        return None


def _accept(connection: Connection, message: dict[str, object]) -> None:
    accept_message(
        connection,
        message,
        tenant_id=str(message["tenant_id"]),
        chunks=_NoChunks(),
    )


def _message(**overrides: object) -> dict[str, object]:
    payload: dict[str, object] = {
        "turn_index": 18,
        "session_speaker_id": 7,
        "text": "the quoted turn",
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


def _mark_steps_done(connection: Connection, run_id: int, steps: tuple[str, ...]) -> None:
    for step in steps:
        connection.execute(
            text(
                "UPDATE delibero.ingest_step SET status = 'done', attempt_count = 1 "
                "WHERE run_id = :run_id AND step = :step"
            ),
            {"run_id": run_id, "step": step},
        )
    connection.commit()


def _run(connection: Connection, run_id: int) -> Any:
    return connection.execute(
        text(
            "SELECT bus_msg_id, event_id, project_id, status, finished_at "
            "FROM delibero.ingest_run WHERE bus_msg_id = :run_id"
        ),
        {"run_id": run_id},
    ).one()


def _run_count(connection: Connection) -> int:
    return int(connection.execute(text("SELECT count(*) FROM delibero.ingest_run")).scalar_one())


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


def _latest(connection: Connection, project_id: str) -> int | None:
    value = connection.execute(
        text("SELECT latest_bus_msg_id FROM delibero.project WHERE project_id = :project_id"),
        {"project_id": project_id},
    ).scalar_one()
    return None if value is None else int(value)


def _project_updated_at(connection: Connection, project_id: str) -> Any:
    return connection.execute(
        text("SELECT updated_at FROM delibero.project WHERE project_id = :project_id"),
        {"project_id": project_id},
    ).scalar_one()
