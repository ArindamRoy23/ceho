"""Write and validate one memory for a chunk."""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from typing import Any

import pytest
from delibero.db import create_database_engine
from delibero.ingest import accept_message
from delibero.memory import (
    ChunkContext,
    MemoryDraft,
    MemoryError,
    MemoryPoint,
    MemoryRequest,
    StoredPoint,
    memories_collection_spec,
    memory_point_id,
    memory_upsert_body,
    memory_upsert_path,
    remember,
    validate_draft,
)
from delibero.vectorize import Embedded, StoreError, chunk_point_id
from sqlalchemy import text
from sqlalchemy.engine import Connection

_TENANT = "tenant-1"
_PROJECT = "project-1"
_QUOTE = "the quoted turn"
_MODEL = "openrouter/tencent/hy4-flash"
_PROMPT = "prompt-1"
_START = "2026-10-31T09:00:00Z"
_END = "2026-10-31T09:00:01Z"


class ScriptedModel:
    def __init__(self, draft: object) -> None:
        self.draft = draft
        self.calls: list[MemoryRequest] = []

    def complete(self, request: MemoryRequest) -> object:
        self.calls.append(request)
        draft = self.draft
        if isinstance(draft, BaseException):
            raise draft
        return draft


class FlakyModel:
    def __init__(self, draft: object) -> None:
        self.draft = draft
        self.calls: list[MemoryRequest] = []

    def complete(self, request: MemoryRequest) -> object:
        self.calls.append(request)
        if len(self.calls) == 1:
            raise MemoryError("memory call failed")
        return self.draft


class FixedEmbedder:
    def __init__(self, *, error: str | None = None) -> None:
        self.calls: list[tuple[str, ...]] = []
        self.error = error

    def embed(self, texts: Sequence[str]) -> list[Embedded]:
        self.calls.append(tuple(texts))
        if self.error is not None:
            from delibero.vectorize import EmbedError

            raise EmbedError(self.error)
        return [Embedded(vector=(1.0, float(len(text))), error=None) for text in texts]


class PointStore:
    def __init__(self) -> None:
        self.known: list[StoredPoint] = []
        self.saved: dict[str, MemoryPoint] = {}
        self.fail_kinds: set[str] = set()

    def points(self) -> list[StoredPoint]:
        written = [_stored(point) for point in self.saved.values()]
        return [*self.known, *written]

    def upsert(self, point: MemoryPoint) -> None:
        kind = str(point.payload["kind"])
        if kind in self.fail_kinds:
            raise StoreError("point was not acknowledged")
        self.saved[point.point_id] = point


def test_passing_call_writes_session_and_user_points(migrated_database: str) -> None:
    store = PointStore()
    store.known.append(_chunk())
    model = ScriptedModel(_draft())
    embedder = FixedEmbedder()

    with _engine(migrated_database) as connection:
        _prepare_run(connection, _message())
        _set_latest(connection, 40)
        remember(
            connection,
            [_message()],
            model=model,
            embedder=embedder,
            store=store,
            model_id=_MODEL,
            prompt_version=_PROMPT,
        )
        step = _steps(connection, 10)["memory"]
        assert step[:2] == ("done", 1)
        assert _latest(connection) == 40

    session = store.saved[memory_point_id("evt-1", "session", "7")]
    user = store.saved[memory_point_id("evt-1", "user", "7")]
    assert set(store.saved) == {session.point_id, user.point_id}
    assert session.payload["kind"] == "session"
    assert user.payload["kind"] == "user"
    assert session.payload["ready"] is False
    assert user.payload["ready"] is False
    assert session.payload["chunk_id"] == chunk_point_id("evt-1")
    assert "hot_user_id" not in session.payload
    assert "hot_user_id" not in user.payload
    assert "audio" not in session.payload
    assert "citation" not in user.payload
    assert session.payload["model_id"] == _MODEL
    assert user.payload["prompt_version"] == _PROMPT
    assert session.payload["validation_passed"] is True
    body = memory_upsert_body(session)
    assert memory_upsert_path() == "/collections/memories/points?wait=true"
    points = body["points"]
    assert isinstance(points, list)
    first = points[0]
    assert isinstance(first, dict)
    assert set(first["vector"]) == {"text", "bm25"}
    assert memories_collection_spec(text_size=2)["sparse_vectors"] == {"bm25": {"modifier": "idf"}}
    assert store.known[0].text == _QUOTE
    assert embedder.calls == [("Ada set the date.", "Ada prefers mornings.")]
    assert _QUOTE not in embedder.calls[0]


def test_empty_user_memories_writes_only_the_session_point(migrated_database: str) -> None:
    store = PointStore()
    store.known.append(_chunk())
    draft = _draft()
    draft["user_memories"] = []

    with _engine(migrated_database) as connection:
        _prepare_run(connection, _message())
        remember(
            connection,
            [_message()],
            model=ScriptedModel(draft),
            embedder=FixedEmbedder(),
            store=store,
            model_id=_MODEL,
            prompt_version=_PROMPT,
        )
        assert _steps(connection, 10)["memory"][0] == "done"

    assert list(store.saved) == [memory_point_id("evt-1", "session", "7")]


def test_linked_speaker_stores_the_event_user_id(migrated_database: str) -> None:
    store = PointStore()
    store.known.append(_chunk())
    message = _message(hot_user_id="99")

    with _engine(migrated_database) as connection:
        _prepare_run(connection, message)
        remember(
            connection,
            [message],
            model=ScriptedModel(_draft()),
            embedder=FixedEmbedder(),
            store=store,
            model_id=_MODEL,
            prompt_version=_PROMPT,
        )

    user = store.saved[memory_point_id("evt-1", "user", "7")]
    session = store.saved[memory_point_id("evt-1", "session", "7")]
    assert user.payload["hot_user_id"] == "99"
    assert "hot_user_id" not in session.payload


def test_previous_memory_is_the_latest_ready_point_for_the_session(migrated_database: str) -> None:
    store = PointStore()
    store.known.extend(
        [
            _chunk(),
            _memory("ready-old", bus_msg_id=5, ready=True),
            _memory("not-ready", bus_msg_id=11, ready=False),
            _memory("other-session", session_id="session-2", bus_msg_id=12, ready=True),
        ]
    )
    model = ScriptedModel(_draft())

    with _engine(migrated_database) as connection:
        _prepare_run(connection, _message())
        remember(
            connection,
            [_message()],
            model=model,
            embedder=FixedEmbedder(),
            store=store,
            model_id=_MODEL,
            prompt_version=_PROMPT,
        )

    assert model.calls[0].previous_event_id == "ready-old"


def test_browse_input_is_ready_points_of_this_project(migrated_database: str) -> None:
    store = PointStore()
    store.known.extend(
        [
            _chunk(),
            _memory("ready-here", ready=True),
            _memory("pending-here", ready=False),
            _memory("other-project", project_id="project-2", ready=True),
            _memory("other-tenant", tenant_id="tenant-2", ready=True),
        ]
    )
    model = ScriptedModel(_draft())

    with _engine(migrated_database) as connection:
        _prepare_run(connection, _message())
        remember(
            connection,
            [_message()],
            model=model,
            embedder=FixedEmbedder(),
            store=store,
            model_id=_MODEL,
            prompt_version=_PROMPT,
        )

    assert model.calls[0].visible == (("ready-here", "session", "remembered"),)


def test_later_turn_waits_and_another_session_runs(migrated_database: str) -> None:
    waiting = _message(bus_msg_id=11, event_id="evt-a2", session_id="session-a", turn_index=1)
    running = _message(
        bus_msg_id=12,
        event_id="evt-b1",
        session_id="session-b",
        turn_index=0,
        turn_id="1",
    )
    store = PointStore()
    store.known.extend(
        [
            _chunk(event_id="evt-a2", session_id="session-a", turn_index=1, bus_msg_id=11),
            _chunk(
                event_id="evt-b1", session_id="session-b", turn_index=0, turn_id="1", bus_msg_id=12
            ),
        ]
    )
    model = ScriptedModel(_draft(session_id="session-b", turn_id="1"))

    with _engine(migrated_database) as connection:
        _prepare_run(connection, waiting)
        _prepare_run(connection, running)
        remember(
            connection,
            [waiting, running],
            model=model,
            embedder=FixedEmbedder(),
            store=store,
            model_id=_MODEL,
            prompt_version=_PROMPT,
        )
        assert _steps(connection, 11)["memory"] == ("pending", 0, None)
        assert _steps(connection, 12)["memory"][0] == "done"

    assert [call.session_id for call in model.calls] == ["session-b"]


def test_same_event_overwrites_the_same_point_ids(migrated_database: str) -> None:
    store = PointStore()
    store.known.append(_chunk())
    message = _message()

    with _engine(migrated_database) as connection:
        _prepare_run(connection, message)
        remember(
            connection,
            [message],
            model=ScriptedModel(_draft()),
            embedder=FixedEmbedder(),
            store=store,
            model_id=_MODEL,
            prompt_version=_PROMPT,
        )
        connection.execute(
            text(
                "UPDATE delibero.ingest_step SET status = 'pending', attempt_count = 0 "
                "WHERE run_id = 10 AND step = 'memory'"
            )
        )
        connection.commit()
        remember(
            connection,
            [message],
            model=ScriptedModel(_draft()),
            embedder=FixedEmbedder(),
            store=store,
            model_id=_MODEL,
            prompt_version=_PROMPT,
        )

    assert len(store.saved) == 2


def test_call_failure_writes_nothing(migrated_database: str) -> None:
    store = PointStore()
    store.known.append(_chunk())
    model = ScriptedModel(MemoryError("timed out"))

    with _engine(migrated_database) as connection:
        _prepare_run(connection, _message())
        _set_latest(connection, 40)
        remember(
            connection,
            [_message()],
            model=model,
            embedder=FixedEmbedder(),
            store=store,
            model_id=_MODEL,
            prompt_version=_PROMPT,
        )
        step = _steps(connection, 10)["memory"]
        assert step[0] == "failed"
        assert step[2] == "memory call failed"
        assert _latest(connection) == 40

    assert store.saved == {}
    assert len(model.calls) == 2
    assert _QUOTE not in (step[2] or "")


def test_a_second_attempt_can_succeed(migrated_database: str) -> None:
    store = PointStore()
    store.known.append(_chunk())
    model = FlakyModel(_draft())

    with _engine(migrated_database) as connection:
        _prepare_run(connection, _message())
        remember(
            connection,
            [_message()],
            model=model,
            embedder=FixedEmbedder(),
            store=store,
            model_id=_MODEL,
            prompt_version=_PROMPT,
        )
        assert _steps(connection, 10)["memory"][0] == "done"

    assert len(model.calls) == 2
    assert len(store.saved) == 2


@pytest.mark.parametrize(
    "draft",
    [
        {},
        {"audio": [0.1]},
        {
            "session_id": "session-1",
            "turn_id": "18",
            "start_at": _START,
            "end_at": _END,
            "session_memory": {
                "text": "   ",
                "turns": [{"session_id": "session-1", "turn_id": "18"}],
            },
            "user_memories": [],
        },
        {
            "session_id": "other",
            "turn_id": "18",
            "start_at": _START,
            "end_at": _END,
            "session_memory": {
                "text": "Ada set the date.",
                "turns": [{"session_id": "session-1", "turn_id": "18"}],
            },
            "user_memories": [],
        },
    ],
)
def test_invalid_draft_writes_nothing(migrated_database: str, draft: object) -> None:
    store = PointStore()
    store.known.append(_chunk())

    with _engine(migrated_database) as connection:
        _prepare_run(connection, _message())
        remember(
            connection,
            [_message()],
            model=ScriptedModel(draft),
            embedder=FixedEmbedder(),
            store=store,
            model_id=_MODEL,
            prompt_version=_PROMPT,
        )
        assert _steps(connection, 10)["memory"][0] == "failed"

    assert store.saved == {}


def test_foreign_turn_and_unlinked_user_write_nothing(migrated_database: str) -> None:
    store = PointStore()
    store.known.append(_chunk())
    foreign = _draft()
    foreign["session_memory"]["turns"] = [{"session_id": "session-9", "turn_id": "4"}]
    invented = _draft()
    invented["user_memories"][0]["hot_user_id"] = "100"

    with _engine(migrated_database) as connection:
        _prepare_run(connection, _message())
        remember(
            connection,
            [_message()],
            model=ScriptedModel(foreign),
            embedder=FixedEmbedder(),
            store=store,
            model_id=_MODEL,
            prompt_version=_PROMPT,
        )
        connection.execute(
            text(
                "UPDATE delibero.ingest_step SET status = 'pending', attempt_count = 0, "
                "last_error = NULL WHERE run_id = 10 AND step = 'memory'"
            )
        )
        connection.commit()
        remember(
            connection,
            [_message()],
            model=ScriptedModel(invented),
            embedder=FixedEmbedder(),
            store=store,
            model_id=_MODEL,
            prompt_version=_PROMPT,
        )

    assert store.saved == {}


def test_contradictory_link_is_not_rewritten(migrated_database: str) -> None:
    store = PointStore()
    store.known.append(_chunk())
    draft = _draft()
    draft["user_memories"][0]["hot_user_id"] = "100"
    message = _message(hot_user_id="99")

    with _engine(migrated_database) as connection:
        _prepare_run(connection, message)
        remember(
            connection,
            [message],
            model=ScriptedModel(draft),
            embedder=FixedEmbedder(),
            store=store,
            model_id=_MODEL,
            prompt_version=_PROMPT,
        )
        assert _steps(connection, 10)["memory"][0] != "done"

    assert store.saved == {}


def test_user_point_rejection_leaves_the_step_undone(migrated_database: str) -> None:
    store = PointStore()
    store.known.append(_chunk())
    store.fail_kinds.add("user")

    with _engine(migrated_database) as connection:
        _prepare_run(connection, _message())
        _set_latest(connection, 40)
        remember(
            connection,
            [_message()],
            model=ScriptedModel(_draft()),
            embedder=FixedEmbedder(),
            store=store,
            model_id=_MODEL,
            prompt_version=_PROMPT,
        )
        step = _steps(connection, 10)["memory"]
        assert step[0] != "done"
        assert _latest(connection) == 40

    assert memory_point_id("evt-1", "session", "7") in store.saved
    assert store.saved[memory_point_id("evt-1", "session", "7")].payload["ready"] is False


def test_memory_does_not_run_before_the_chunk_exists(migrated_database: str) -> None:
    store = PointStore()
    model = ScriptedModel(_draft())

    with _engine(migrated_database) as connection:
        _prepare_run(connection, _message())
        remember(
            connection,
            [_message()],
            model=model,
            embedder=FixedEmbedder(),
            store=store,
            model_id=_MODEL,
            prompt_version=_PROMPT,
        )
        assert _steps(connection, 10)["memory"] == ("pending", 0, None)

    assert model.calls == []


def test_a_gap_holds_only_that_session(migrated_database: str) -> None:
    later = _message(bus_msg_id=11, event_id="evt-2", turn_index=2)
    other = _message(
        bus_msg_id=12,
        event_id="evt-3",
        session_id="session-2",
        turn_index=0,
        turn_id="1",
    )
    store = PointStore()
    store.known.extend(
        [
            _chunk(event_id="evt-2", turn_index=2, bus_msg_id=11),
            _chunk(
                event_id="evt-3", session_id="session-2", turn_index=0, turn_id="1", bus_msg_id=12
            ),
        ]
    )

    with _engine(migrated_database) as connection:
        _prepare_run(connection, later)
        _prepare_run(connection, other)
        model = ScriptedModel(_draft(session_id="session-2", turn_id="1"))
        remember(
            connection,
            [later, other],
            model=model,
            embedder=FixedEmbedder(),
            store=store,
            model_id=_MODEL,
            prompt_version=_PROMPT,
        )
        assert _steps(connection, 11)["memory"][0] == "pending"
        assert _steps(connection, 12)["memory"][0] == "done"

    assert [call.turn_index for call in model.calls] == [0]


def test_arrival_order_does_not_overtake_turn_index(migrated_database: str) -> None:
    second = _message(bus_msg_id=11, event_id="evt-2", turn_index=1, turn_id="19")
    first = _message(turn_index=0)
    store = PointStore()
    store.known.extend(
        [
            _chunk(event_id="evt-2", turn_index=1, turn_id="19", bus_msg_id=11),
            _chunk(),
        ]
    )
    model = ScriptedModel(_draft())

    with _engine(migrated_database) as connection:
        _prepare_run(connection, second)
        _prepare_run(connection, first)
        remember(
            connection,
            [second, first],
            model=model,
            embedder=FixedEmbedder(),
            store=store,
            model_id=_MODEL,
            prompt_version=_PROMPT,
        )
        assert _steps(connection, 11)["memory"][0] == "pending"
        assert _steps(connection, 10)["memory"][0] == "done"

    assert [call.turn_index for call in model.calls] == [0]


def test_validation_does_not_store() -> None:
    context = ChunkContext(
        session_id="session-1",
        turn_id="18",
        speaker_id="7",
        start_at=_START,
        end_at=_END,
        linked_user_id=None,
    )
    draft = MemoryDraft.model_validate(_draft())
    draft.user_memories[0].hot_user_id = "4"

    assert validate_draft(context, draft) == "hot user was not linked"


def test_mention_without_a_user_memory_passes(migrated_database: str) -> None:
    store = PointStore()
    store.known.append(_chunk())
    draft = _draft()
    draft["user_memories"] = []
    draft["session_memory"]["text"] = "Bea was mentioned and was not on this turn."

    with _engine(migrated_database) as connection:
        _prepare_run(connection, _message())
        remember(
            connection,
            [_message()],
            model=ScriptedModel(draft),
            embedder=FixedEmbedder(),
            store=store,
            model_id=_MODEL,
            prompt_version=_PROMPT,
        )
        metadata = _metadata(connection, 10)

    assert list(store.saved) == [memory_point_id("evt-1", "session", "7")]
    assert metadata == {
        "model_id": _MODEL,
        "prompt_version": _PROMPT,
        "validation_passed": True,
    }


class _Engine:
    def __init__(self, url: str) -> None:
        self.engine = create_database_engine(url)
        self.connection = self.engine.connect()

    def __enter__(self) -> Connection:
        return self.connection

    def __exit__(self, *args: object) -> None:
        self.connection.close()
        self.engine.dispose()


def _engine(url: str) -> _Engine:
    return _Engine(url)


def _draft(**overrides: object) -> dict[str, Any]:
    session_id = str(overrides.get("session_id", "session-1"))
    turn_id = str(overrides.get("turn_id", "18"))
    return {
        "session_id": session_id,
        "turn_id": turn_id,
        "start_at": _START,
        "end_at": _END,
        "session_memory": {
            "text": "Ada set the date.",
            "turns": [{"session_id": session_id, "turn_id": turn_id}],
        },
        "user_memories": [
            {
                "speaker_id": "7",
                "text": "Ada prefers mornings.",
                "turns": [{"session_id": session_id, "turn_id": turn_id}],
            }
        ],
    }


def _message(**overrides: object) -> dict[str, object]:
    payload: dict[str, object] = {
        "turn_id": "18",
        "speaker": "7",
        "text": _QUOTE,
        "start": _START,
        "end": _END,
        "turn_index": 0,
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


def _chunk(**overrides: object) -> StoredPoint:
    values: dict[str, object] = {
        "point_id": chunk_point_id("evt-1"),
        "kind": "chunk",
        "text": _QUOTE,
        "tenant_id": _TENANT,
        "project_id": _PROJECT,
        "session_id": "session-1",
        "turn_id": "18",
        "turn_index": 0,
        "event_id": "evt-1",
        "bus_msg_id": 10,
        "ready": False,
        "speaker_id": "7",
    }
    values.update(overrides)
    if "event_id" in overrides and "point_id" not in overrides:
        values["point_id"] = chunk_point_id(str(overrides["event_id"]))
    return StoredPoint(
        point_id=str(values["point_id"]),
        kind=str(values["kind"]),
        text=str(values["text"]),
        tenant_id=str(values["tenant_id"]),
        project_id=str(values["project_id"]),
        session_id=str(values["session_id"]),
        turn_id=str(values["turn_id"]),
        turn_index=_as_int(values["turn_index"]),
        event_id=str(values["event_id"]),
        bus_msg_id=_as_int(values["bus_msg_id"]),
        ready=bool(values["ready"]),
        speaker_id=str(values["speaker_id"]),
    )


def _memory(event_id: str, **overrides: object) -> StoredPoint:
    values: dict[str, object] = {
        "point_id": memory_point_id(event_id, "session", "7"),
        "kind": "session",
        "text": "remembered",
        "tenant_id": _TENANT,
        "project_id": _PROJECT,
        "session_id": "session-1",
        "turn_id": "1",
        "turn_index": 0,
        "event_id": event_id,
        "bus_msg_id": 4,
        "ready": True,
        "speaker_id": "7",
    }
    values.update(overrides)
    return StoredPoint(
        point_id=str(values["point_id"]),
        kind=str(values["kind"]),
        text=str(values["text"]),
        tenant_id=str(values["tenant_id"]),
        project_id=str(values["project_id"]),
        session_id=str(values["session_id"]),
        turn_id=str(values["turn_id"]),
        turn_index=_as_int(values["turn_index"]),
        event_id=str(values["event_id"]),
        bus_msg_id=_as_int(values["bus_msg_id"]),
        ready=bool(values["ready"]),
        speaker_id=str(values["speaker_id"]),
    )


def _as_int(value: object) -> int:
    if isinstance(value, bool) or not isinstance(value, int):
        raise AssertionError(value)
    return value


def _stored(point: MemoryPoint) -> StoredPoint:
    payload = point.payload
    return StoredPoint(
        point_id=point.point_id,
        kind=str(payload["kind"]),
        text=str(payload["text"]),
        tenant_id=str(payload["tenant_id"]),
        project_id=str(payload["project_id"]),
        session_id=str(payload["session_id"]),
        turn_id="",
        turn_index=0,
        event_id=str(payload["event_id"]),
        bus_msg_id=int(str(payload["bus_msg_id"])),
        ready=bool(payload["ready"]),
        speaker_id=str(payload["speaker_id"]),
    )


def _prepare_run(connection: Connection, message: Mapping[str, object]) -> None:
    accept_message(connection, message, tenant_id=_TENANT, chunks=_NoChunks())
    connection.execute(
        text(
            "UPDATE delibero.ingest_step SET status = 'done' "
            "WHERE run_id = :run_id AND step = 'vectorize'"
        ),
        {"run_id": message["bus_msg_id"]},
    )
    connection.commit()


class _NoChunks:
    def quote_for_turn(self, *, session_id: str, turn_id: str) -> str | None:
        return None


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


def _metadata(connection: Connection, run_id: int) -> dict[str, object]:
    raw = connection.execute(
        text(
            "SELECT metadata FROM delibero.ingest_step WHERE run_id = :run_id AND step = 'memory'"
        ),
        {"run_id": run_id},
    ).scalar_one()
    assert isinstance(raw, dict)
    return raw


def _latest(connection: Connection) -> int | None:
    value = connection.execute(
        text("SELECT latest_bus_msg_id FROM delibero.project WHERE project_id = 'project-1'")
    ).scalar_one()
    return None if value is None else int(value)


def _set_latest(connection: Connection, bus_msg_id: int) -> None:
    connection.execute(
        text(
            "UPDATE delibero.project SET latest_bus_msg_id = :bus_msg_id "
            "WHERE project_id = 'project-1'"
        ),
        {"bus_msg_id": bus_msg_id},
    )
    connection.commit()
