"""The process runs vectorize, memory, and finalize against Qdrant."""

from __future__ import annotations

from collections.abc import Mapping, Sequence

from delibero.config import Settings
from delibero.pipeline.handlers import build_pipeline
from delibero.pipeline.worker import StepHandlers, run_iteration
from delibero.utils.db import create_database_engine
from delibero.utils.embeddings import Embedded
from delibero.utils.qdrant.transport import QdrantHttpResponse
from sqlalchemy import text
from sqlalchemy.engine import Connection

_TENANT = "tenant-1"
_PROJECT = "project-1"
_QUOTE = "the quoted turn"


class _Transport:
    def __init__(self) -> None:
        self.calls: list[tuple[str, str, Mapping[str, object]]] = []
        self.reject_upsert = False

    def request(self, method: str, path: str, body: Mapping[str, object]) -> QdrantHttpResponse:
        self.calls.append((method, path, body))
        if self.reject_upsert and "/points" in path and method == "PUT":
            return QdrantHttpResponse(500, False, "rejected", None)
        return QdrantHttpResponse(200, True, "", {"status": "ok", "result": True})


class _Embedder:
    def embed(self, texts: Sequence[str]) -> list[Embedded]:
        return [Embedded(vector=(0.25, 0.5), error=None) for _text in texts]


class _Bus:
    def __init__(self, message: Mapping[str, object] | None, *, drop_fetch: bool = False) -> None:
        self._message = message
        self._visible = message is not None
        self._drop_fetch = drop_fetch

    def read_one(self) -> Mapping[str, object] | None:
        if not self._visible:
            return None
        self._visible = False
        return self._message

    def fetch(self, bus_msg_id: int) -> Mapping[str, object] | None:
        if self._drop_fetch or self._message is None:
            return None
        if self._message.get("bus_msg_id") != bus_msg_id:
            return None
        return self._message

    def mark_recorded(self, bus_msg_id: int) -> None:
        return None


def test_vectorize_handler_stores_the_hot_turn(migrated_database: str) -> None:
    message = _transcript()
    transport = _Transport()
    bus = _Bus(message)
    engine = create_database_engine(migrated_database)
    try:
        pipeline = build_pipeline(
            _settings(migrated_database),
            bus,
            engine,
            transport=transport,
            embedder=_Embedder(),
        )
        handlers = StepHandlers(
            vectorize=pipeline.handlers.vectorize,
            memory=lambda run_id, step: None,
            delete=pipeline.handlers.delete,
            finalize=lambda run_id, step: None,
        )
        with engine.connect() as connection:
            run_iteration(
                connection,
                bus=bus,
                tenant_id=_TENANT,
                chunks=pipeline.chunks,
                handlers=handlers,
            )
            assert _steps(connection, 10)["vectorize"][0] == "done"
        stored = _upsert_payload(transport)
        assert stored["quote"] == _QUOTE
        turns = stored["turns"]
        assert isinstance(turns, list)
        assert turns[0]["turn_id"] == "18"
        assert stored["speaker_id"] == "7"
        assert stored["start_at"] == "2026-10-31T09:00:00Z"
        assert stored["end_at"] == "2026-10-31T09:00:01Z"
    finally:
        engine.dispose()


def test_unacknowledged_point_fails_vectorize(migrated_database: str) -> None:
    message = _transcript()
    transport = _Transport()
    transport.reject_upsert = True
    bus = _Bus(message)
    engine = create_database_engine(migrated_database)
    try:
        pipeline = build_pipeline(
            _settings(migrated_database),
            bus,
            engine,
            transport=transport,
            embedder=_Embedder(),
        )
        with engine.connect() as connection:
            run_iteration(
                connection,
                bus=bus,
                tenant_id=_TENANT,
                chunks=pipeline.chunks,
                handlers=pipeline.handlers,
            )
            status, _attempts, error = _steps(connection, 10)["vectorize"]
            assert status == "failed"
            assert error == "point was not acknowledged"
    finally:
        engine.dispose()


def test_missing_bus_message_fails_the_step(migrated_database: str) -> None:
    bus = _Bus(_transcript(), drop_fetch=True)
    engine = create_database_engine(migrated_database)
    try:
        pipeline = build_pipeline(
            _settings(migrated_database),
            bus,
            engine,
            transport=_Transport(),
            embedder=_Embedder(),
        )
        with engine.connect() as connection:
            run_iteration(
                connection,
                bus=bus,
                tenant_id=_TENANT,
                chunks=pipeline.chunks,
                handlers=pipeline.handlers,
            )
            status, _attempts, error = _steps(connection, 10)["vectorize"]
            assert status == "failed"
            assert error == "bus message is missing"
    finally:
        engine.dispose()


def test_delete_handler_fails_the_step(migrated_database: str) -> None:
    engine = create_database_engine(migrated_database)
    try:
        pipeline = build_pipeline(
            _settings(migrated_database),
            _Bus(None),
            engine,
            transport=_Transport(),
            embedder=_Embedder(),
        )
        with engine.connect() as connection:
            run_iteration(
                connection,
                bus=_Bus(_removed()),
                tenant_id=_TENANT,
                chunks=pipeline.chunks,
                handlers=pipeline.handlers,
            )
            status, _attempts, error = _steps(connection, 10)["delete"]
            assert status == "failed"
            assert error == "delete step is not implemented"
            assert _steps(connection, 10)["finalize"][0] == "pending"
    finally:
        engine.dispose()


def test_session_created_finalizes_through_qdrant(migrated_database: str) -> None:
    engine = create_database_engine(migrated_database)
    transport = _Transport()
    try:
        pipeline = build_pipeline(
            _settings(migrated_database),
            _Bus(None),
            engine,
            transport=transport,
            embedder=_Embedder(),
        )
        with engine.connect() as connection:
            run_iteration(
                connection,
                bus=_Bus(_session("session.created")),
                tenant_id=_TENANT,
                chunks=pipeline.chunks,
                handlers=pipeline.handlers,
            )
            assert _run_status(connection, 10) == "done"
        ready = [
            body
            for method, path, body in transport.calls
            if method == "POST" and path.endswith("/points/payload?wait=true")
        ]
        assert ready
        assert all(body.get("payload") == {"ready": True} for body in ready)
    finally:
        engine.dispose()


def _settings(database_url: str) -> Settings:
    return Settings(
        database_url=database_url,
        embedding_model_id="text-model",
        prompt_version="prompt-1",
        tenant_id=_TENANT,
        bus_url="pgmq://ceho",
        qdrant_url="http://qdrant:6333",
        llm_model_id="llm",
    )


def _transcript() -> dict[str, object]:
    return {
        "bus_msg_id": 10,
        "event_id": "evt-1",
        "event_type": "transcript.created",
        "tenant_id": _TENANT,
        "project_id": _PROJECT,
        "session_id": "session-1",
        "payload": {
            "turn_index": 18,
            "session_speaker_id": 7,
            "text": _QUOTE,
            "start_at": "2026-10-31T09:00:00Z",
            "end_at": "2026-10-31T09:00:01Z",
        },
    }


def _removed() -> dict[str, object]:
    return {
        "bus_msg_id": 10,
        "event_id": "evt-del",
        "event_type": "session.removed",
        "tenant_id": _TENANT,
        "project_id": _PROJECT,
        "session_id": "session-1",
        "payload": {},
    }


def _session(event_type: str) -> dict[str, object]:
    return {
        "bus_msg_id": 10,
        "event_id": "evt-session",
        "event_type": event_type,
        "tenant_id": _TENANT,
        "project_id": _PROJECT,
        "session_id": "session-1",
        "payload": {},
    }


def _upsert_payload(transport: _Transport) -> Mapping[str, object]:
    for _method, path, body in transport.calls:
        if not path.startswith("/collections/chunks/points"):
            continue
        points = body.get("points")
        if not isinstance(points, list) or not points:
            continue
        payload = points[0].get("payload")
        if isinstance(payload, Mapping):
            return payload
    raise AssertionError("no chunk payload was stored")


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


def _run_status(connection: Connection, run_id: int) -> str:
    return str(
        connection.execute(
            text("SELECT status FROM delibero.ingest_run WHERE bus_msg_id = :run_id"),
            {"run_id": run_id},
        ).scalar_one()
    )
