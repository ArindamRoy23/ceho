"""Vectorize one published turn into one chunk point."""

from __future__ import annotations

import ast
import logging
from collections.abc import Mapping, Sequence
from pathlib import Path
from typing import Any

import pytest
from delibero.db import create_database_engine
from delibero.ingest import accept_message
from delibero.qdrant import (
    QdrantChunkStore,
    chunks_collection_spec,
    update_vectors_path,
    upsert_path,
)
from delibero.vectorize import (
    AudioClients,
    ChunkPoint,
    Embedded,
    EmbedError,
    EncodeError,
    SparseEncoded,
    SparseVector,
    StoreError,
    TextClients,
    chunk_point_id,
    named_vector_map,
)
from sqlalchemy import text
from sqlalchemy.engine import Connection

ROOT = Path(__file__).resolve().parents[2]
VECTORIZE = ROOT / "delibero" / "src" / "delibero" / "vectorize.py"
_TENANT = "tenant-1"
_QUOTE = "the quoted turn"
_MODEL = "text-model"
_PROMPT = "prompt-1"


class FixedEmbedder:
    """One dense vector per quote. One call records the whole batch."""

    def __init__(self, *, scale: float = 1.0, error: str | None = None) -> None:
        self.calls: list[tuple[str, ...]] = []
        self.scale = scale
        self.error = error

    def embed(self, texts: Sequence[str]) -> list[Embedded]:
        self.calls.append(tuple(texts))
        if self.error is not None:
            raise EmbedError(self.error)
        return [Embedded(vector=(self.scale, float(len(text))), error=None) for text in texts]


class SecondItemFails:
    """The batch call fails the second quote. A one-quote call succeeds."""

    def __init__(self) -> None:
        self.calls: list[tuple[str, ...]] = []

    def embed(self, texts: Sequence[str]) -> list[Embedded]:
        self.calls.append(tuple(texts))
        if len(texts) == 1:
            return [Embedded(vector=(9.0, float(len(texts[0]))), error=None)]
        return [
            Embedded(vector=(float(index), float(len(text))), error=None)
            if index != 1
            else Embedded(vector=None, error="embedding failed")
            for index, text in enumerate(texts)
        ]


class FixedSparse:
    """One sparse vector per quote."""

    def __init__(self) -> None:
        self.calls: list[tuple[str, ...]] = []

    def encode(self, texts: Sequence[str]) -> list[SparseEncoded]:
        self.calls.append(tuple(texts))
        return [
            SparseEncoded(
                vector=SparseVector(indices=(0, 1), values=(float(len(text)), 0.25)),
                error=None,
            )
            for text in texts
        ]


class AlwaysFailSparse:
    """Every encode call fails."""

    def __init__(self) -> None:
        self.calls: list[tuple[str, ...]] = []

    def encode(self, texts: Sequence[str]) -> list[SparseEncoded]:
        self.calls.append(tuple(texts))
        raise EncodeError("bm25 failed")


class OnceFailSparse:
    """The first encode call fails and the next one succeeds."""

    def __init__(self) -> None:
        self.calls: list[tuple[str, ...]] = []

    def encode(self, texts: Sequence[str]) -> list[SparseEncoded]:
        self.calls.append(tuple(texts))
        if len(self.calls) == 1:
            raise EncodeError("bm25 failed")
        return [
            SparseEncoded(
                vector=SparseVector(indices=(0,), values=(0.125,)),
                error=None,
            )
            for _text in texts
        ]


class FixedAudio:
    def __init__(self) -> None:
        self.calls: list[bytes] = []

    def embed(self, audio: bytes) -> tuple[float, ...]:
        self.calls.append(audio)
        return (float(len(audio)), 0.5)


class MemoryMedia:
    """Object-storage double. It records the hot pointer and never a bucket path."""

    def __init__(
        self,
        data: bytes = b"pcm-bytes",
        error: BaseException | None = None,
    ) -> None:
        self.calls: list[tuple[str, int, int]] = []
        self.credentials = "storage-secret"
        self.data = data
        self.error = error

    def read_media(
        self,
        *,
        media_object_id: str,
        start_offset_ms: int,
        end_offset_ms: int,
    ) -> bytes:
        self.calls.append((media_object_id, start_offset_ms, end_offset_ms))
        if self.error is not None:
            raise self.error
        return self.data


class MemoryChunks:
    """Point store that acknowledges only after the point is inserted."""

    def __init__(self) -> None:
        self.points: dict[str, ChunkPoint] = {}
        self.calls: list[tuple[object, ...]] = []
        self.fail_upsert = False

    def upsert(self, point: ChunkPoint) -> None:
        names = tuple(sorted(point.vectors))
        self.calls.append(("upsert", point.point_id, names))
        if self.fail_upsert:
            raise StoreError("point was not acknowledged")
        self.points[point.point_id] = point

    def update_vector(self, *, point_id: str, name: str, vector: Sequence[float]) -> None:
        self.calls.append(("update_vector", point_id, name))
        current = self.points[point_id]
        vectors = dict(current.vectors)
        vectors[name] = [float(item) for item in vector]
        self.points[point_id] = ChunkPoint(current.point_id, vectors, current.payload)

    def get(self, point_id: str) -> ChunkPoint | None:
        return self.points.get(point_id)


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


def test_named_vectors_are_not_concatenated() -> None:
    text_vector = (1.0, 2.0)
    audio_vector = (3.0, 4.0)
    mapped = named_vector_map(
        text=text_vector,
        bm25=SparseVector(indices=(1,), values=(0.5,)),
        audio=audio_vector,
    )

    assert set(mapped) == {"text", "bm25", "audio"}
    assert mapped["text"] == [1.0, 2.0]
    assert mapped["audio"] == [3.0, 4.0]
    assert [1.0, 2.0, 3.0, 4.0] not in mapped.values()
    assert "text+audio" not in mapped


def test_qdrant_upsert_uses_named_vectors_and_waits() -> None:
    point = ChunkPoint(
        point_id=chunk_point_id("evt-1"),
        vectors=named_vector_map(
            text=(1.0, 2.0),
            bm25=SparseVector(indices=(0,), values=(0.25,)),
        ),
        payload={"quote": _QUOTE, "ready": False},
    )
    transport = RecordingTransport()
    QdrantChunkStore(transport).upsert(point)

    method, path, body = transport.calls[0]
    assert method == "PUT"
    assert path == upsert_path()
    assert "wait=true" in path
    stored = _only_point(body)
    vector = stored["vector"]
    assert isinstance(vector, dict)
    assert set(vector) == {"text", "bm25"}
    assert vector["text"] == [1.0, 2.0]
    assert [1.0, 2.0] != vector["bm25"]
    assert "text+audio" not in vector
    payload = stored["payload"]
    assert isinstance(payload, dict)
    assert "text+audio" not in payload
    spec = chunks_collection_spec(text_size=2, audio_size=2)
    vectors = spec["vectors"]
    assert isinstance(vectors, dict)
    text_vector = vectors["text"]
    assert isinstance(text_vector, dict)
    assert text_vector["size"] == 2


def test_qdrant_audio_update_is_not_a_full_point_upsert() -> None:
    transport = RecordingTransport()
    QdrantChunkStore(transport).update_vector(
        point_id=chunk_point_id("evt-1"),
        name="audio",
        vector=(0.5, 0.25),
    )

    method, path, body = transport.calls[0]
    assert method == "PUT"
    assert path == update_vectors_path()
    assert path != upsert_path()
    stored = _only_point(body)
    assert set(stored) == {"id", "vector"}
    assert stored["vector"] == {"audio": [0.5, 0.25]}
    assert "payload" not in stored


def test_unacknowledged_upsert_is_not_stored() -> None:
    transport = RecordingTransport(acknowledged=False)
    point = ChunkPoint(
        point_id=chunk_point_id("evt-1"),
        vectors=named_vector_map(
            text=(1.0,),
            bm25=SparseVector(indices=(0,), values=(1.0,)),
        ),
        payload={"ready": False},
    )

    with pytest.raises(StoreError, match="point was not acknowledged"):
        QdrantChunkStore(transport).upsert(point)
    assert transport.calls[0][1] == upsert_path()


def test_text_clients_do_not_carry_storage_credentials() -> None:
    source = VECTORIZE.read_text()
    tree = ast.parse(source)
    client = _class_fields(tree, "TextClients")
    audio = _class_fields(tree, "AudioClients")

    assert "media" not in client
    assert "credentials" not in client
    assert "storage" not in client
    assert "media" in audio
    forbidden = [
        node.func.attr
        for node in ast.walk(tree)
        if isinstance(node, ast.Call)
        and isinstance(node.func, ast.Attribute)
        and node.func.attr == "read_media"
        and _call_is_inside(node, tree, "_embed_quotes")
    ]
    assert forbidden == []


def test_text_turn_stores_one_chunk(migrated_database: str) -> None:
    engine = create_database_engine(migrated_database)
    store = MemoryChunks()
    embedder = FixedEmbedder()
    sparse = FixedSparse()
    media = MemoryMedia()
    try:
        with engine.connect() as connection:
            _accept(connection, _message())
            before = _row_counts(connection)
            vectorize_turns(
                connection,
                [_message()],
                embedder=embedder,
                sparse=sparse,
                store=store,
                media=media,
            )
            point = store.get(chunk_point_id("evt-1"))
            step = _steps(connection, 10)["vectorize"]
            metadata = _metadata(connection, 10)
            assert point is not None
            assert point.point_id == chunk_point_id("evt-1")
            assert set(point.vectors) == {"text", "bm25"}
            assert point.payload["ready"] is False
            assert point.payload["turns"] == [{"session_id": "session-1", "turn_id": "18"}]
            assert point.payload["quote"] == _QUOTE
            assert point.payload["speaker_id"] == "7"
            assert point.payload["start_at"] == "2026-10-31T09:00:00Z"
            assert point.payload["end_at"] == "2026-10-31T09:00:01Z"
            assert point.payload["tenant_id"] == _TENANT
            assert point.payload["project_id"] == "project-1"
            assert point.payload["session_id"] == "session-1"
            assert point.payload["event_id"] == "evt-1"
            assert point.payload["bus_msg_id"] == 10
            assert "media_object_id" not in point.payload
            assert metadata == {
                "model_id": _MODEL,
                "prompt_version": _PROMPT,
                "validation_passed": True,
            }
            assert point.payload["model_id"] == metadata["model_id"]
            assert point.payload["prompt_version"] == metadata["prompt_version"]
            assert point.payload["validation_passed"] == metadata["validation_passed"]
            assert step == ("done", 1, None)
            assert _latest(connection) is None
            assert _row_counts(connection) == before
            assert _claim_next_name(connection) == "memory"
        assert embedder.calls == [(_QUOTE,)]
        assert media.calls == []
        assert not _contains_quote(engine, _QUOTE)
        assert "text" not in metadata
        assert "bm25" not in metadata
        assert "audio" not in metadata
    finally:
        engine.dispose()


def test_revised_quote_stores_one_chunk(migrated_database: str) -> None:
    engine = create_database_engine(migrated_database)
    store = MemoryChunks()
    try:
        with engine.connect() as connection:
            message = _message(event_type="turn.revised")
            _accept(connection, message)
            vectorize_turns(connection, [message], store=store)
            point = store.get(chunk_point_id("evt-1"))
        assert point is not None
        assert point.payload["quote"] == _QUOTE
        assert len(store.points) == 1
    finally:
        engine.dispose()


def test_vectorize_again_overwrites_the_same_point(migrated_database: str) -> None:
    engine = create_database_engine(migrated_database)
    store = MemoryChunks()
    try:
        with engine.connect() as connection:
            _accept(connection, _message())
            vectorize_turns(connection, [_message()], store=store, scale=1.0)
            connection.execute(
                text(
                    "UPDATE delibero.ingest_step SET status = 'pending', attempt_count = 0 "
                    "WHERE run_id = 10 AND step = 'vectorize'"
                )
            )
            connection.commit()
            vectorize_turns(connection, [_message()], store=store, scale=4.0)
            point = store.get(chunk_point_id("evt-1"))
        assert list(store.points) == [chunk_point_id("evt-1")]
        assert point is not None
        assert point.vectors["text"] == [4.0, float(len(_QUOTE))]
    finally:
        engine.dispose()


def test_batch_embeds_two_sessions_in_one_call(migrated_database: str) -> None:
    engine = create_database_engine(migrated_database)
    store = MemoryChunks()
    embedder = FixedEmbedder()
    first = _message()
    second = _message(
        bus_msg_id=11,
        event_id="evt-2",
        tenant_id="tenant-2",
        project_id="project-2",
        session_id="session-2",
        turn_id="4",
        text="another turn",
        speaker="9",
    )
    try:
        with engine.connect() as connection:
            _accept(connection, first)
            _accept(connection, second, tenant_id="tenant-2")
            vectorize_turns(connection, [first, second], embedder=embedder, store=store)
            one = store.get(chunk_point_id("evt-1"))
            two = store.get(chunk_point_id("evt-2"))
        assert embedder.calls == [(_QUOTE, "another turn")]
        assert one is not None and two is not None
        assert one.payload["tenant_id"] == _TENANT
        assert one.payload["project_id"] == "project-1"
        assert one.payload["session_id"] == "session-1"
        assert two.payload["tenant_id"] == "tenant-2"
        assert two.payload["project_id"] == "project-2"
        assert two.payload["session_id"] == "session-2"
        assert one.point_id != two.point_id
    finally:
        engine.dispose()


def test_same_turn_with_a_new_event_id_is_a_second_point(migrated_database: str) -> None:
    engine = create_database_engine(migrated_database)
    store = MemoryChunks()
    try:
        with engine.connect() as connection:
            first = _message()
            second = _message(bus_msg_id=11, event_id="evt-2")
            _accept(connection, first)
            _accept(connection, second)
            vectorize_turns(connection, [first, second], store=store)
        assert set(store.points) == {chunk_point_id("evt-1"), chunk_point_id("evt-2")}
    finally:
        engine.dispose()


def test_audio_update_keeps_text_bm25_and_payload(migrated_database: str) -> None:
    engine = create_database_engine(migrated_database)
    store = MemoryChunks()
    media = MemoryMedia()
    message = _message(
        media_object_id="media-9",
        media_start_offset_ms=15,
        media_end_offset_ms=40,
    )
    try:
        with engine.connect() as connection:
            _accept(connection, message)
            vectorize_turns(connection, [message], store=store, media=media)
            point = store.get(chunk_point_id("evt-1"))
        assert point is not None
        upserts = [call for call in store.calls if call[0] == "upsert"]
        updates = [call for call in store.calls if call[0] == "update_vector"]
        assert upserts == [("upsert", point.point_id, ("bm25", "text"))]
        assert updates == [("update_vector", point.point_id, "audio")]
        assert set(point.vectors) == {"text", "bm25", "audio"}
        assert point.vectors["text"] == [1.0, float(len(_QUOTE))]
        assert point.payload["quote"] == _QUOTE
        assert point.payload["ready"] is False
        assert point.payload["media_object_id"] == "media-9"
        assert point.payload["media_start_offset_ms"] == 15
        assert point.payload["media_end_offset_ms"] == 40
        assert "s3://" not in str(point.payload)
        assert media.calls == [("media-9", 15, 40)]
    finally:
        engine.dispose()


def test_audio_failure_leaves_the_text_step_done(migrated_database: str) -> None:
    engine = create_database_engine(migrated_database)
    store = MemoryChunks()
    media = MemoryMedia(error=OSError("storage down"))
    message = _message(
        media_object_id="media-9",
        media_start_offset_ms=0,
        media_end_offset_ms=10,
    )
    try:
        with engine.connect() as connection:
            _accept(connection, message)
            vectorize_turns(connection, [message], store=store, media=media)
            point = store.get(chunk_point_id("evt-1"))
            metadata = _metadata(connection, 10)
            assert _steps(connection, 10)["vectorize"][:2] == ("done", 1)
            assert _claim_next_name(connection) == "memory"
        assert point is not None
        assert "audio" not in point.vectors
        assert metadata["validation_passed"] is True
        assert metadata["audio_error"] == "audio read failed"
    finally:
        engine.dispose()


@pytest.mark.parametrize(
    ("error", "data", "phrase"),
    [
        (TimeoutError("timed out"), b"pcm-bytes", "audio read timed out"),
        (OSError("down"), b"pcm-bytes", "audio read failed"),
        (None, b"", "audio is empty"),
    ],
)
def test_audio_read_problems_keep_the_text_point(
    migrated_database: str,
    error: BaseException | None,
    data: bytes,
    phrase: str,
) -> None:
    engine = create_database_engine(migrated_database)
    store = MemoryChunks()
    media = MemoryMedia(data=data, error=error)
    message = _message(
        media_object_id="media-9",
        media_start_offset_ms=0,
        media_end_offset_ms=10,
    )
    try:
        with engine.connect() as connection:
            _accept(connection, message)
            vectorize_turns(connection, [message], store=store, media=media)
            point = store.get(chunk_point_id("evt-1"))
            metadata = _metadata(connection, 10)
            assert _steps(connection, 10)["vectorize"][0] == "done"
            assert _claim_next_name(connection) == "memory"
        assert point is not None
        assert "audio" not in point.vectors
        assert metadata["audio_error"] == phrase
        assert _QUOTE not in metadata["audio_error"]
    finally:
        engine.dispose()


def test_text_only_turn_does_not_read_storage(migrated_database: str) -> None:
    engine = create_database_engine(migrated_database)
    store = MemoryChunks()
    media = MemoryMedia()
    try:
        with engine.connect() as connection:
            _accept(connection, _message())
            vectorize_turns(connection, [_message()], store=store, media=media)
            point = store.get(chunk_point_id("evt-1"))
        assert media.calls == []
        assert point is not None
        assert "audio" not in point.vectors
        assert media.credentials not in str(point.payload)
    finally:
        engine.dispose()


def test_mixed_batch_reads_storage_only_for_the_media_turn(migrated_database: str) -> None:
    engine = create_database_engine(migrated_database)
    store = MemoryChunks()
    media = MemoryMedia()
    text_only = _message()
    with_media = _message(
        bus_msg_id=11,
        event_id="evt-2",
        session_id="session-2",
        media_object_id="media-2",
        media_start_offset_ms=5,
        media_end_offset_ms=9,
    )
    try:
        with engine.connect() as connection:
            _accept(connection, text_only)
            _accept(connection, with_media)
            vectorize_turns(connection, [text_only, with_media], store=store, media=media)
        assert media.calls == [("media-2", 5, 9)]
        assert "audio" not in store.points[chunk_point_id("evt-1")].vectors
        assert "audio" in store.points[chunk_point_id("evt-2")].vectors
    finally:
        engine.dispose()


def test_embedding_error_stores_nothing(migrated_database: str) -> None:
    engine = create_database_engine(migrated_database)
    store = MemoryChunks()
    embedder = FixedEmbedder(error="embedding failed")
    try:
        with engine.connect() as connection:
            _accept(connection, _message())
            _set_latest(connection, 40)
            vectorize_turns(connection, [_message()], embedder=embedder, store=store)
            step = _steps(connection, 10)["vectorize"]
            assert step[0] != "done"
            assert step[2] == "embedding failed"
            assert _latest(connection) == 40
            assert _claim_next_name(connection) is None
        assert store.points == {}
        assert len(embedder.calls) == 2
    finally:
        engine.dispose()


def test_bm25_failure_does_not_finish_the_step(migrated_database: str) -> None:
    engine = create_database_engine(migrated_database)
    store = MemoryChunks()
    try:
        with engine.connect() as connection:
            _accept(connection, _message())
            _set_latest(connection, 40)
            vectorize_turns(
                connection,
                [_message()],
                store=store,
                sparse=AlwaysFailSparse(),
            )
            step = _steps(connection, 10)["vectorize"]
            assert step[0] != "done"
            assert step[2] == "sparse encoding failed"
            assert _latest(connection) == 40
        assert store.points == {}
    finally:
        engine.dispose()


def test_bm25_failure_retries_the_item_and_stores_one_point(migrated_database: str) -> None:
    engine = create_database_engine(migrated_database)
    store = MemoryChunks()
    sparse = OnceFailSparse()
    try:
        with engine.connect() as connection:
            _accept(connection, _message())
            vectorize_turns(connection, [_message()], store=store, sparse=sparse)
            point = store.get(chunk_point_id("evt-1"))
            assert _steps(connection, 10)["vectorize"][0] == "done"
        assert len(sparse.calls) == 2
        assert sparse.calls[1] == (_QUOTE,)
        assert point is not None
        assert set(point.vectors) == {"text", "bm25"}
        assert len(store.points) == 1
    finally:
        engine.dispose()


def test_failed_batch_item_is_retried_alone(migrated_database: str) -> None:
    engine = create_database_engine(migrated_database)
    store = MemoryChunks()
    embedder = SecondItemFails()
    messages = [
        _message(bus_msg_id=10, event_id="evt-1", text="one"),
        _message(bus_msg_id=11, event_id="evt-2", session_id="session-2", text="two"),
        _message(bus_msg_id=12, event_id="evt-3", session_id="session-3", text="three"),
    ]
    try:
        with engine.connect() as connection:
            for message in messages:
                _accept(connection, message)
            vectorize_turns(connection, messages, embedder=embedder, store=store)
        assert embedder.calls == [("one", "two", "three"), ("two",)]
        first = chunk_point_id("evt-1")
        second = chunk_point_id("evt-2")
        third = chunk_point_id("evt-3")
        assert store.points[first].vectors["text"] == [0.0, 3.0]
        assert store.points[third].vectors["text"] == [2.0, 5.0]
        assert store.points[second].vectors["text"] == [9.0, 3.0]
        upsert_ids = [call[1] for call in store.calls if call[0] == "upsert"]
        assert upsert_ids.count(first) == 1
        assert upsert_ids.count(third) == 1
        assert upsert_ids.count(second) == 1
    finally:
        engine.dispose()


def test_failed_retry_does_not_mark_the_step_done(migrated_database: str) -> None:
    engine = create_database_engine(migrated_database)
    store = MemoryChunks()
    embedder = SecondItemFails()

    def fail_again(texts: Sequence[str]) -> list[Embedded]:
        embedder.calls.append(tuple(texts))
        if len(texts) == 1:
            raise EmbedError("embedding failed")
        return [
            Embedded(vector=(1.0, 1.0), error=None),
            Embedded(vector=None, error="embedding failed"),
        ]

    embedder.embed = fail_again  # type: ignore[method-assign]
    messages = [
        _message(bus_msg_id=10, event_id="evt-1", text="one"),
        _message(bus_msg_id=11, event_id="evt-2", text="two"),
    ]
    try:
        with engine.connect() as connection:
            for message in messages:
                _accept(connection, message)
            vectorize_turns(connection, messages, embedder=embedder, store=store)
            failed = _steps(connection, 11)["vectorize"]
            done = _steps(connection, 10)["vectorize"]
        assert done[0] == "done"
        assert failed[0] != "done"
        assert failed[2] == "embedding failed"
        assert chunk_point_id("evt-2") not in store.points
        stored = store.get(chunk_point_id("evt-1"))
        assert stored is not None
        assert stored.payload["ready"] is False
    finally:
        engine.dispose()


def test_store_that_does_not_acknowledge_leaves_the_step_open(
    migrated_database: str,
) -> None:
    engine = create_database_engine(migrated_database)
    store = MemoryChunks()
    store.fail_upsert = True
    try:
        with engine.connect() as connection:
            _accept(connection, _message())
            _set_latest(connection, 40)
            vectorize_turns(connection, [_message()], store=store)
            step = _steps(connection, 10)["vectorize"]
            assert step[0] != "done"
            assert step[2] == "point was not acknowledged"
            assert _latest(connection) == 40
        assert store.get(chunk_point_id("evt-1")) is None
    finally:
        engine.dispose()


@pytest.mark.parametrize(
    ("field", "value", "error"),
    [
        ("tenant_id", "other-tenant", "tenant does not match the run"),
        ("project_id", "other-project", "project does not match the run"),
    ],
)
def test_payload_identity_must_match_the_run(
    migrated_database: str,
    field: str,
    value: str,
    error: str,
) -> None:
    engine = create_database_engine(migrated_database)
    store = MemoryChunks()
    try:
        with engine.connect() as connection:
            _accept(connection, _message())
            vectorize_turns(connection, [_message(**{field: value})], store=store)
            step = _steps(connection, 10)["vectorize"]
        assert store.points == {}
        assert step[0] != "done"
        assert step[2] == error
    finally:
        engine.dispose()


@pytest.mark.parametrize(
    "overrides",
    [
        {"text": "   "},
        {"speaker": "  "},
        {"turn_id": ""},
        {"session_id": ""},
        {"start": "2026-10-31T09:00:02Z", "end": "2026-10-31T09:00:01Z"},
    ],
)
def test_invalid_turn_writes_no_point(migrated_database: str, overrides: dict[str, object]) -> None:
    engine = create_database_engine(migrated_database)
    store = MemoryChunks()
    embedder = FixedEmbedder()
    try:
        with engine.connect() as connection:
            _accept(connection, _message())
            vectorize_turns(
                connection,
                [_message(**overrides)],
                embedder=embedder,
                store=store,
            )
            metadata = _metadata(connection, 10)
            step = _steps(connection, 10)["vectorize"]
        assert store.points == {}
        assert embedder.calls == []
        assert step[0] != "done"
        assert step[2] is not None
        assert metadata.get("validation_passed") is not True
    finally:
        engine.dispose()


def test_other_event_and_other_tenant_are_left_alone(migrated_database: str) -> None:
    engine = create_database_engine(migrated_database)
    store = MemoryChunks()
    other_id = chunk_point_id("evt-other")
    other = ChunkPoint(
        point_id=other_id,
        vectors=named_vector_map(
            text=(8.0,),
            bm25=SparseVector(indices=(3,), values=(0.125,)),
        ),
        payload={"tenant_id": "tenant-other", "quote": "other", "ready": False},
    )
    store.points[other_id] = other
    try:
        with engine.connect() as connection:
            _accept(connection, _message())
            vectorize_turns(connection, [_message()], store=store)
        assert store.get(other_id) == other
        written = store.get(chunk_point_id("evt-1"))
        assert written is not None
        assert written.payload["tenant_id"] == _TENANT
    finally:
        engine.dispose()


def test_logs_carry_ids_and_omit_the_quote(
    migrated_database: str,
    caplog: pytest.LogCaptureFixture,
) -> None:
    engine = create_database_engine(migrated_database)
    caplog.set_level(logging.DEBUG, logger="delibero.vectorize")
    try:
        with engine.connect() as connection:
            _accept(connection, _message())
            vectorize_turns(connection, [_message()], store=MemoryChunks())
    finally:
        engine.dispose()

    stored = [record for record in caplog.records if record.message == "point stored"]
    assert stored
    fields = stored[-1].ceho_fields  # type: ignore[attr-defined]
    assert fields["event_id"] == "evt-1"
    assert fields["bus_msg_id"] == 10
    assert fields["session_id"] == "session-1"
    assert fields["turn_id"] == "18"
    assert fields["byte_count"] == len(_QUOTE.encode())
    assert _QUOTE not in caplog.text


def vectorize_turns(
    connection: Connection,
    messages: list[dict[str, object]],
    *,
    embedder: FixedEmbedder | SecondItemFails | None = None,
    sparse: FixedSparse | AlwaysFailSparse | OnceFailSparse | None = None,
    store: MemoryChunks,
    media: MemoryMedia | None = None,
    scale: float = 1.0,
) -> None:
    from delibero.vectorize import vectorize

    text = TextClients(
        embedder=embedder or FixedEmbedder(scale=scale),
        sparse=sparse or FixedSparse(),
        model_id=_MODEL,
        prompt_version=_PROMPT,
    )
    audio = None
    if media is not None:
        audio = AudioClients(embedder=FixedAudio(), media=media)
    vectorize(connection, messages, text=text, store=store, audio=audio)


def _accept(
    connection: Connection,
    message: dict[str, object],
    *,
    tenant_id: str | None = None,
) -> None:
    accept_message(
        connection,
        message,
        tenant_id=tenant_id or str(message["tenant_id"]),
        chunks=_NoChunks(),
    )


class _NoChunks:
    def quote_for_turn(self, *, session_id: str, turn_id: str) -> str | None:
        return None


def _message(**overrides: object) -> dict[str, object]:
    payload: dict[str, object] = {
        "turn_id": "18",
        "speaker": "7",
        "text": _QUOTE,
        "start": "2026-10-31T09:00:00Z",
        "end": "2026-10-31T09:00:01Z",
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
            "SELECT metadata FROM delibero.ingest_step "
            "WHERE run_id = :run_id AND step = 'vectorize'"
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


def _row_counts(connection: Connection) -> tuple[int, int, int]:
    row = connection.execute(
        text(
            "SELECT "
            "(SELECT count(*) FROM delibero.project), "
            "(SELECT count(*) FROM delibero.ingest_run), "
            "(SELECT count(*) FROM delibero.ingest_step)"
        )
    ).one()
    return (int(row[0]), int(row[1]), int(row[2]))


def _claim_next_name(connection: Connection) -> str | None:
    from delibero.ingest import claim_next

    claimed = claim_next(connection)
    if claimed is None:
        return None
    return claimed.step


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


def _only_point(body: Mapping[str, object]) -> Mapping[str, object]:
    points = body["points"]
    assert isinstance(points, list) and len(points) == 1
    point = points[0]
    assert isinstance(point, dict)
    return point


def _class_fields(tree: ast.AST, name: str) -> set[str]:
    for node in ast.walk(tree):
        if isinstance(node, ast.ClassDef) and node.name == name:
            return {
                item.target.id
                for item in node.body
                if isinstance(item, ast.AnnAssign) and isinstance(item.target, ast.Name)
            }
    raise AssertionError(name)


def _call_is_inside(call: ast.Call, tree: ast.AST, function: str) -> bool:
    for node in ast.walk(tree):
        if isinstance(node, ast.FunctionDef) and node.name == function:
            return any(item is call for item in ast.walk(node))
    return False
