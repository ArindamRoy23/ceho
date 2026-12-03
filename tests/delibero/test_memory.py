"""Write and validate session and user memory points for a vectorized chunk."""

from __future__ import annotations

import ast
import logging
from collections.abc import Mapping, Sequence
from pathlib import Path
from typing import Any

import pytest
from delibero.db import create_database_engine
from delibero.ingest import accept_message, claim_next
from delibero.memory import (
    ChunkContext,
    LiteLLMTextEmbedder,
    MemoryCallError,
    MemoryPoint,
    MemoryRequest,
    MemoryValidationError,
    PydanticAIMemoryCaller,
    ScopedBrowser,
    bm25_sparse_vector,
    memory_point_id,
    validate_memory_response,
    write_memory,
)
from delibero.qdrant import (
    MEMORIES_COLLECTION,
    QdrantMemoryStore,
    memories_collection_spec,
    memories_upsert_path,
)
from delibero.vectorize import (
    ChunkPoint,
    Embedded,
    EmbedError,
    StoreError,
    TextClients,
    chunk_point_id,
    vectorize,
)
from pydantic_ai.messages import ModelMessage, ModelResponse, TextPart
from pydantic_ai.models.function import AgentInfo, FunctionModel
from sqlalchemy import text
from sqlalchemy.engine import Connection

ROOT = Path(__file__).resolve().parents[2]
MEMORY = ROOT / "delibero" / "src" / "delibero" / "memory.py"
_TENANT = "tenant-1"
_PROJECT = "project-1"
_SESSION = "session-1"
_QUOTE = "we should ship the pilot next week"
_EMBED_MODEL = "openrouter/openai/text-embedding-3-small"
_LLM_MODEL = "openrouter/anthropic/claude-3.5-sonnet"
_PROMPT = "memory-v1"
_API_KEY = "sk-or-secret-key"


def _valid_response(
    *,
    session_id: str = _SESSION,
    turn_id: str = "18",
    start_at: str = "2026-10-31T09:00:00Z",
    end_at: str = "2026-10-31T09:00:01Z",
    session_text: str = "Speaker 7 proposed shipping the pilot next week.",
    session_turns: list[dict[str, object]] | None = None,
    user_memories: list[dict[str, object]] | None = None,
    extra_session: dict[str, object] | None = None,
    extra_root: dict[str, object] | None = None,
) -> dict[str, object]:
    turns = (
        [{"session_id": session_id, "turn_id": turn_id}] if session_turns is None else session_turns
    )
    users = (
        [
            {
                "speaker_id": "7",
                "text": "Speaker 7 wants to ship the pilot next week.",
                "turns": [{"session_id": session_id, "turn_id": turn_id}],
            }
        ]
        if user_memories is None
        else user_memories
    )
    session_memory: dict[str, object] = {"text": session_text, "turns": turns}
    if extra_session:
        session_memory.update(extra_session)
    response: dict[str, object] = {
        "session_id": session_id,
        "turn_id": turn_id,
        "start_at": start_at,
        "end_at": end_at,
        "session_memory": session_memory,
        "user_memories": users,
    }
    if extra_root:
        response.update(extra_root)
    return response


class FixedEmbedder:
    def __init__(self, *, fail: bool = False) -> None:
        self.calls: list[tuple[str, ...]] = []
        self.fail = fail

    def embed(self, texts: Sequence[str]) -> list[Embedded]:
        self.calls.append(tuple(texts))
        if self.fail:
            raise EmbedError("embedding failed")
        return [Embedded(vector=(1.0, float(len(item))), error=None) for item in texts]


class MemoryChunkStore:
    """In-memory chunk store implementing both ChunkStore and ChunkReader/Browser."""

    def __init__(self) -> None:
        self.points: dict[str, ChunkPoint] = {}

    def upsert(self, point: ChunkPoint) -> None:
        self.points[point.point_id] = point

    def update_vector(self, *, point_id: str, name: str, vector: Sequence[float]) -> None:
        current = self.points[point_id]
        vectors = dict(current.vectors)
        vectors[name] = [float(item) for item in vector]
        self.points[point_id] = ChunkPoint(current.point_id, vectors, current.payload)

    def get_chunk(self, point_id: str) -> ChunkPoint | None:
        return self.points.get(point_id)

    def browse_chunks(
        self,
        *,
        tenant_id: str,
        project_id: str,
        limit: int = 20,
    ) -> list[ChunkPoint]:
        return [
            point
            for point in self.points.values()
            if point.payload.get("tenant_id") == tenant_id
            and point.payload.get("project_id") == project_id
            and point.payload.get("ready") is True
        ][:limit]


class LeakyChunkBrowser(MemoryChunkStore):
    """Returns cross-tenant, cross-project, and not-ready chunks to test defensive filtering."""

    def browse_chunks(
        self,
        *,
        tenant_id: str,
        project_id: str,
        limit: int = 20,
    ) -> list[ChunkPoint]:
        return list(self.points.values())[:limit]


class InMemoryMemoryStore:
    def __init__(self, *, fail_on_kind: str | None = None) -> None:
        self.points: dict[str, MemoryPoint] = {}
        self.calls: list[tuple[str, str]] = []
        self.fail_on_kind = fail_on_kind
        self.leak_all_in_queries = False

    def upsert(self, point: MemoryPoint) -> None:
        kind = str(point.payload.get("kind", ""))
        self.calls.append(("upsert", point.point_id))
        if self.fail_on_kind is not None and kind == self.fail_on_kind:
            raise StoreError("point was not acknowledged")
        self.points[point.point_id] = point

    def ready_session_memories(
        self,
        *,
        tenant_id: str,
        project_id: str,
        session_id: str,
    ) -> list[MemoryPoint]:
        if self.leak_all_in_queries:
            return list(self.points.values())
        return [
            point
            for point in self.points.values()
            if point.payload.get("kind") == "session"
            and point.payload.get("tenant_id") == tenant_id
            and point.payload.get("project_id") == project_id
            and point.payload.get("session_id") == session_id
            and point.payload.get("ready") is True
        ]

    def browse_memories(
        self,
        *,
        tenant_id: str,
        project_id: str,
        limit: int = 20,
    ) -> list[MemoryPoint]:
        if self.leak_all_in_queries:
            return list(self.points.values())[:limit]
        return [
            point
            for point in self.points.values()
            if point.payload.get("tenant_id") == tenant_id
            and point.payload.get("project_id") == project_id
            and point.payload.get("ready") is True
        ][:limit]

    def mark_ready(self, event_id: str) -> None:
        for point_id, point in list(self.points.items()):
            if point.payload.get("event_id") == event_id:
                payload = dict(point.payload)
                payload["ready"] = True
                self.points[point_id] = MemoryPoint(
                    point_id=point.point_id,
                    dense_text=point.dense_text,
                    sparse_bm25=point.sparse_bm25,
                    payload=payload,
                )


class FixedCaller:
    def __init__(
        self,
        response: object = None,
        *,
        error: BaseException | None = None,
        browse_on_call: bool = False,
    ) -> None:
        self.response = response
        self.error = error
        self.browse_on_call = browse_on_call
        self.requests: list[MemoryRequest] = []
        self.browsed_chunks: list[list[ChunkPoint]] = []
        self.browsed_memories: list[list[MemoryPoint]] = []

    def generate(self, request: MemoryRequest, browser: ScopedBrowser) -> object:
        self.requests.append(request)
        if self.browse_on_call:
            self.browsed_chunks.append(list(browser.browse_chunks()))
            self.browsed_memories.append(list(browser.browse_memories()))
        if self.error is not None:
            raise self.error
        return self.response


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


def test_memory_module_does_not_import_hot_or_litellm_provider() -> None:
    source = MEMORY.read_text()
    tree = ast.parse(source)
    modules = [
        node.module
        for node in ast.walk(tree)
        if isinstance(node, ast.ImportFrom) and node.module is not None
    ]
    assert "ceho.hot" not in modules
    assert "ceho.models" not in modules
    assert "LiteLLMProvider" not in source
    assert "DATABASE_URL" not in source


def test_bm25_sparse_vector_is_local_and_deterministic() -> None:
    first = bm25_sparse_vector("Pilot ship pilot next week!")
    second = bm25_sparse_vector("pilot next week ship pilot")

    assert first == second
    assert len(first.indices) == len(first.values) == 4
    assert list(first.indices) == sorted(set(first.indices))
    assert max(first.values) == 2.0
    assert bm25_sparse_vector("   ").indices == ()


def test_qdrant_memories_collection_has_text_and_bm25_only() -> None:
    spec = memories_collection_spec(text_size=4)
    vectors = spec["vectors"]
    sparse = spec["sparse_vectors"]
    assert isinstance(vectors, dict)
    assert set(vectors) == {"text"}
    assert "audio" not in vectors
    assert isinstance(sparse, dict)
    assert set(sparse) == {"bm25"}

    transport = RecordingTransport()
    store = QdrantMemoryStore(transport)
    point = MemoryPoint(
        point_id=memory_point_id(event_id="evt-1", kind="session", speaker_id=None),
        dense_text=(0.5, 0.25),
        sparse_bm25=bm25_sparse_vector("ship pilot"),
        payload={"kind": "session", "text": "ship pilot", "ready": False},
    )
    store.upsert(point)

    method, path, body = transport.calls[0]
    assert method == "PUT"
    assert path == memories_upsert_path(MEMORIES_COLLECTION)
    assert "wait=true" in path
    points = body["points"]
    assert isinstance(points, list) and len(points) == 1
    vector = points[0]["vector"]
    assert isinstance(vector, dict)
    assert set(vector) == {"text", "bm25"}
    assert "audio" not in vector
    assert vector["text"] == [0.5, 0.25]
    bm25 = vector["bm25"]
    assert isinstance(bm25, dict)
    assert set(bm25) == {"indices", "values"}


def test_validation_is_pure_and_does_not_call_qdrant() -> None:
    chunk = _chunk_context()
    validated = validate_memory_response(chunk, _valid_response())
    assert validated.session_text == "Speaker 7 proposed shipping the pilot next week."
    assert validated.user_memory is not None
    assert validated.user_memory.speaker_id == "7"
    assert validated.user_memory.hot_user_id is None


def test_litellm_embedder_calls_litellm_embedding(monkeypatch: pytest.MonkeyPatch) -> None:
    recorded: list[dict[str, object]] = []

    def fake_embedding(**kwargs: object) -> dict[str, object]:
        recorded.append(dict(kwargs))
        return {
            "data": [
                {"index": 0, "embedding": [0.1, 0.2]},
                {"index": 1, "embedding": [0.3, 0.4]},
            ]
        }

    monkeypatch.setattr("litellm.embedding", fake_embedding)
    embedder = LiteLLMTextEmbedder(model_id=_EMBED_MODEL, api_key=_API_KEY)
    results = embedder.embed(["one", "two"])

    assert len(recorded) == 1
    assert recorded[0]["model"] == _EMBED_MODEL
    assert recorded[0]["input"] == ["one", "two"]
    assert recorded[0]["api_key"] == _API_KEY
    assert [item.vector for item in results] == [(0.1, 0.2), (0.3, 0.4)]


def test_pydantic_ai_caller_uses_agent_and_filters_tools() -> None:
    seen_tools: list[str] = []

    def fake_model(messages: list[ModelMessage], info: AgentInfo) -> ModelResponse:
        seen_tools.extend(tool.name for tool in info.function_tools)
        return ModelResponse(
            parts=[
                TextPart(
                    content=(
                        '{"session_id":"session-1","turn_id":"18",'
                        '"start_at":"2026-10-31T09:00:00Z","end_at":"2026-10-31T09:00:01Z",'
                        '"session_memory":{"text":"Session note.",'
                        '"turns":[{"session_id":"session-1","turn_id":"18"}]},'
                        '"user_memories":[]}'
                    )
                )
            ]
        )

    caller = PydanticAIMemoryCaller(
        model_id=_LLM_MODEL,
        api_key=_API_KEY,
        model=FunctionModel(fake_model),
    )
    chunk_store = LeakyChunkBrowser()
    memory_store = InMemoryMemoryStore()
    browser = ScopedBrowser(
        tenant_id=_TENANT,
        project_id=_PROJECT,
        chunks=chunk_store,
        memories=memory_store,
    )
    request = MemoryRequest(
        chunk=_chunk_context(),
        previous_session_memory=None,
    )
    response = caller.generate(request, browser)
    assert isinstance(response, dict)
    assert response["session_id"] == _SESSION
    assert set(seen_tools) == {"browse_chunks", "browse_memories"}


def test_unlinked_speaker_writes_session_and_user_memory(migrated_database: str) -> None:
    engine = create_database_engine(migrated_database)
    chunks = MemoryChunkStore()
    memories = InMemoryMemoryStore()
    caller = FixedCaller(_valid_response())
    try:
        with engine.connect() as connection:
            msg = _message()
            _accept_and_vectorize(connection, msg, chunks)
            before_chunk = chunks.get_chunk(chunk_point_id("evt-1"))

            outcome = write_memory(
                connection,
                msg,
                caller=caller,
                embedder=FixedEmbedder(),
                chunks=chunks,
                memories=memories,
                model_id=_LLM_MODEL,
                prompt_version=_PROMPT,
            )

            assert outcome.status == "done"
            session_id = memory_point_id(event_id="evt-1", kind="session", speaker_id=None)
            user_id = memory_point_id(event_id="evt-1", kind="user", speaker_id="7")
            assert set(memories.points) == {session_id, user_id}

            session_pt = memories.points[session_id]
            user_pt = memories.points[user_id]
            assert session_pt.payload["kind"] == "session"
            assert user_pt.payload["kind"] == "user"
            assert session_pt.payload["ready"] is False
            assert user_pt.payload["ready"] is False
            assert session_pt.payload["chunk_id"] == chunk_point_id("evt-1")
            assert user_pt.payload["chunk_id"] == chunk_point_id("evt-1")
            assert "hot_user_id" not in session_pt.payload
            assert "hot_user_id" not in user_pt.payload
            assert user_pt.payload["speaker_id"] == "7"
            assert session_pt.dense_text and session_pt.sparse_bm25.indices
            assert user_pt.dense_text and user_pt.sparse_bm25.indices
            assert _API_KEY not in str(session_pt.payload)
            assert _API_KEY not in str(user_pt.payload)
            assert "citations" not in user_pt.payload

            step = _steps(connection, 10)["memory"]
            metadata = _metadata(connection, 10, "memory")
            assert step == ("done", 1, None)
            assert metadata == {
                "model_id": _LLM_MODEL,
                "prompt_version": _PROMPT,
                "validation_passed": True,
            }
            for pt in (session_pt, user_pt):
                assert pt.payload["model_id"] == metadata["model_id"]
                assert pt.payload["prompt_version"] == metadata["prompt_version"]
                assert pt.payload["validation_passed"] == metadata["validation_passed"]

            assert chunks.get_chunk(chunk_point_id("evt-1")) == before_chunk
            assert _latest(connection) is None
            assert _claim_next_name(connection) == "finalize"
    finally:
        engine.dispose()


def test_empty_user_memories_writes_only_session_point(migrated_database: str) -> None:
    engine = create_database_engine(migrated_database)
    chunks = MemoryChunkStore()
    memories = InMemoryMemoryStore()
    response = _valid_response(user_memories=[])
    try:
        with engine.connect() as connection:
            msg = _message()
            _accept_and_vectorize(connection, msg, chunks)
            outcome = write_memory(
                connection,
                msg,
                caller=FixedCaller(response),
                embedder=FixedEmbedder(),
                chunks=chunks,
                memories=memories,
                model_id=_LLM_MODEL,
                prompt_version=_PROMPT,
            )
            assert outcome.status == "done"
            assert set(memories.points) == {
                memory_point_id(event_id="evt-1", kind="session", speaker_id=None)
            }
    finally:
        engine.dispose()


def test_linked_speaker_fills_hot_user_id_from_event(migrated_database: str) -> None:
    engine = create_database_engine(migrated_database)
    chunks = MemoryChunkStore()
    memories = InMemoryMemoryStore()
    response = _valid_response(
        session_text="Alice and Bob discussed the pilot.",
    )
    try:
        with engine.connect() as connection:
            msg = _message(hot_user_id="99")
            _accept_and_vectorize(connection, msg, chunks)
            outcome = write_memory(
                connection,
                msg,
                caller=FixedCaller(response),
                embedder=FixedEmbedder(),
                chunks=chunks,
                memories=memories,
                model_id=_LLM_MODEL,
                prompt_version=_PROMPT,
            )
            assert outcome.status == "done"
            session_pt = memories.points[
                memory_point_id(event_id="evt-1", kind="session", speaker_id=None)
            ]
            user_pt = memories.points[
                memory_point_id(event_id="evt-1", kind="user", speaker_id="7")
            ]
            assert user_pt.payload["hot_user_id"] == "99"
            assert "hot_user_id" not in session_pt.payload
    finally:
        engine.dispose()


def test_previous_session_memory_uses_latest_ready_point_for_session(
    migrated_database: str,
) -> None:
    engine = create_database_engine(migrated_database)
    chunks = MemoryChunkStore()
    memories = InMemoryMemoryStore()
    memories.leak_all_in_queries = True

    # Seed: turn 0 ready at bus_msg_id 5, turn 1 ready at bus_msg_id 8,
    # a newer NOT-ready point at bus_msg_id 9, and a ready point from session-2 at bus_msg_id 20.
    memories.points["m0"] = _ready_memory_point(
        event_id="evt-0", bus_msg_id=5, turn_index=0, text="turn 0 memory", ready=True
    )
    memories.points["m1"] = _ready_memory_point(
        event_id="evt-1a", bus_msg_id=8, turn_index=1, text="turn 1 memory", ready=True
    )
    memories.points["m-not-ready"] = _ready_memory_point(
        event_id="evt-nr", bus_msg_id=9, turn_index=1, text="not ready memory", ready=False
    )
    memories.points["m-other-session"] = _ready_memory_point(
        event_id="evt-other",
        bus_msg_id=20,
        turn_index=0,
        text="other session memory",
        session_id="session-2",
        ready=True,
    )

    caller = FixedCaller(_valid_response(turn_id="20"))
    try:
        with engine.connect() as connection:
            msg = _message(bus_msg_id=10, event_id="evt-2", turn_id="20", turn_index=2)
            _accept_and_vectorize(connection, msg, chunks)
            outcome = write_memory(
                connection,
                msg,
                caller=caller,
                embedder=FixedEmbedder(),
                chunks=chunks,
                memories=memories,
                model_id=_LLM_MODEL,
                prompt_version=_PROMPT,
            )
            assert outcome.status == "done"
            assert len(caller.requests) == 1
            assert caller.requests[0].previous_session_memory == "turn 1 memory"
    finally:
        engine.dispose()


def test_session_turn_waits_for_earlier_ready_memory_while_other_session_runs(
    migrated_database: str,
) -> None:
    engine = create_database_engine(migrated_database)
    chunks = MemoryChunkStore()
    memories = InMemoryMemoryStore()
    caller_a = FixedCaller(_valid_response(turn_id="19"))
    caller_b = FixedCaller(_valid_response(session_id="session-b", turn_id="1"))
    try:
        with engine.connect() as connection:
            # Session A turn 0 is written with ready=False (not finalized yet)
            msg_a0 = _message(bus_msg_id=10, event_id="evt-a0", turn_id="18", turn_index=0)
            _accept_and_vectorize(connection, msg_a0, chunks)
            write_memory(
                connection,
                msg_a0,
                caller=FixedCaller(_valid_response(turn_id="18")),
                embedder=FixedEmbedder(),
                chunks=chunks,
                memories=memories,
                model_id=_LLM_MODEL,
                prompt_version=_PROMPT,
            )

            # Session A turn 1 must wait because turn 0 memory is ready=False
            msg_a1 = _message(bus_msg_id=11, event_id="evt-a1", turn_id="19", turn_index=1)
            _accept_and_vectorize(connection, msg_a1, chunks)
            outcome_a1 = write_memory(
                connection,
                msg_a1,
                caller=caller_a,
                embedder=FixedEmbedder(),
                chunks=chunks,
                memories=memories,
                model_id=_LLM_MODEL,
                prompt_version=_PROMPT,
            )
            assert outcome_a1.status == "waiting"
            assert caller_a.requests == []
            assert _steps(connection, 11)["memory"] == ("pending", 0, None)

            # Session B turn 0 runs immediately during the wait
            msg_b0 = _message(
                bus_msg_id=12,
                event_id="evt-b0",
                session_id="session-b",
                turn_id="1",
                turn_index=0,
            )
            _accept_and_vectorize(connection, msg_b0, chunks)
            outcome_b0 = write_memory(
                connection,
                msg_b0,
                caller=caller_b,
                embedder=FixedEmbedder(),
                chunks=chunks,
                memories=memories,
                model_id=_LLM_MODEL,
                prompt_version=_PROMPT,
            )
            assert outcome_b0.status == "done"
            assert len(caller_b.requests) == 1

            # Once Session A turn 0 is marked ready, Session A turn 1 runs
            memories.mark_ready("evt-a0")
            outcome_a1_retry = write_memory(
                connection,
                msg_a1,
                caller=caller_a,
                embedder=FixedEmbedder(),
                chunks=chunks,
                memories=memories,
                model_id=_LLM_MODEL,
                prompt_version=_PROMPT,
            )
            assert outcome_a1_retry.status == "done"
            assert len(caller_a.requests) == 1
    finally:
        engine.dispose()


def test_producer_sequence_and_gap_hold_later_turn(migrated_database: str) -> None:
    engine = create_database_engine(migrated_database)
    chunks = MemoryChunkStore()
    memories = InMemoryMemoryStore()
    # Turn 0 is ready; turn 1 has no run (gap). Turn 2 arrives with lower bus_msg_id.
    memories.points["m0"] = _ready_memory_point(
        event_id="evt-0", bus_msg_id=5, turn_index=0, text="zero", ready=True
    )
    caller2 = FixedCaller(_valid_response(turn_id="20"))
    try:
        with engine.connect() as connection:
            msg2 = _message(bus_msg_id=10, event_id="evt-2", turn_id="20", turn_index=2)
            _accept_and_vectorize(connection, msg2, chunks)
            outcome2 = write_memory(
                connection,
                msg2,
                caller=caller2,
                embedder=FixedEmbedder(),
                chunks=chunks,
                memories=memories,
                model_id=_LLM_MODEL,
                prompt_version=_PROMPT,
            )
            assert outcome2.status == "waiting"
            assert caller2.requests == []

            # Now turn 1 arrives with higher bus_msg_id (11), finishes, and becomes ready
            msg1 = _message(bus_msg_id=11, event_id="evt-1", turn_id="19", turn_index=1)
            _accept_and_vectorize(connection, msg1, chunks)
            outcome1 = write_memory(
                connection,
                msg1,
                caller=FixedCaller(_valid_response(turn_id="19")),
                embedder=FixedEmbedder(),
                chunks=chunks,
                memories=memories,
                model_id=_LLM_MODEL,
                prompt_version=_PROMPT,
            )
            assert outcome1.status == "done"
            memories.mark_ready("evt-1")

            # Now turn 2 runs
            outcome2_after = write_memory(
                connection,
                msg2,
                caller=caller2,
                embedder=FixedEmbedder(),
                chunks=chunks,
                memories=memories,
                model_id=_LLM_MODEL,
                prompt_version=_PROMPT,
            )
            assert outcome2_after.status == "done"
    finally:
        engine.dispose()


def test_retry_of_same_event_id_overwrites_two_points(migrated_database: str) -> None:
    engine = create_database_engine(migrated_database)
    chunks = MemoryChunkStore()
    memories = InMemoryMemoryStore()
    try:
        with engine.connect() as connection:
            msg = _message()
            _accept_and_vectorize(connection, msg, chunks)
            write_memory(
                connection,
                msg,
                caller=FixedCaller(_valid_response(session_text="first version")),
                embedder=FixedEmbedder(),
                chunks=chunks,
                memories=memories,
                model_id=_LLM_MODEL,
                prompt_version=_PROMPT,
            )
            connection.execute(
                text(
                    "UPDATE delibero.ingest_step SET status = 'pending', attempt_count = 0 "
                    "WHERE run_id = 10 AND step = 'memory'"
                )
            )
            connection.commit()
            write_memory(
                connection,
                msg,
                caller=FixedCaller(_valid_response(session_text="second version")),
                embedder=FixedEmbedder(),
                chunks=chunks,
                memories=memories,
                model_id=_LLM_MODEL,
                prompt_version=_PROMPT,
            )
            assert len(memories.points) == 2
            session_id = memory_point_id(event_id="evt-1", kind="session", speaker_id=None)
            assert memories.points[session_id].payload["text"] == "second version"
    finally:
        engine.dispose()


def test_tool_browse_filters_to_ready_points_of_tenant_and_project(
    migrated_database: str,
) -> None:
    engine = create_database_engine(migrated_database)
    chunks = LeakyChunkBrowser()
    memories = InMemoryMemoryStore()
    memories.leak_all_in_queries = True

    chunks.points["ok"] = ChunkPoint(
        point_id="ok",
        vectors={"text": [1.0]},
        payload={"tenant_id": _TENANT, "project_id": _PROJECT, "ready": True, "quote": "ok"},
    )
    chunks.points["not-ready"] = ChunkPoint(
        point_id="not-ready",
        vectors={"text": [1.0]},
        payload={"tenant_id": _TENANT, "project_id": _PROJECT, "ready": False, "quote": "nr"},
    )
    chunks.points["other-project"] = ChunkPoint(
        point_id="other-project",
        vectors={"text": [1.0]},
        payload={"tenant_id": _TENANT, "project_id": "project-2", "ready": True, "quote": "op"},
    )
    chunks.points["other-tenant"] = ChunkPoint(
        point_id="other-tenant",
        vectors={"text": [1.0]},
        payload={"tenant_id": "tenant-2", "project_id": _PROJECT, "ready": True, "quote": "ot"},
    )

    memories.points["m-ok"] = _ready_memory_point(
        event_id="evt-0", bus_msg_id=1, turn_index=0, text="ok mem", ready=True
    )
    memories.points["m-op"] = _ready_memory_point(
        event_id="evt-op",
        bus_msg_id=2,
        turn_index=0,
        text="other project mem",
        project_id="project-2",
        ready=True,
    )
    memories.points["m-ot"] = _ready_memory_point(
        event_id="evt-ot",
        bus_msg_id=3,
        turn_index=0,
        text="other tenant mem",
        tenant_id="tenant-2",
        ready=True,
    )

    caller = FixedCaller(_valid_response(turn_id="19"), browse_on_call=True)
    try:
        with engine.connect() as connection:
            msg = _message(bus_msg_id=10, event_id="evt-1", turn_id="19", turn_index=1)
            _accept_and_vectorize(connection, msg, chunks)
            outcome = write_memory(
                connection,
                msg,
                caller=caller,
                embedder=FixedEmbedder(),
                chunks=chunks,
                memories=memories,
                model_id=_LLM_MODEL,
                prompt_version=_PROMPT,
            )
            assert outcome.status == "done"
            assert [pt.point_id for pt in caller.browsed_chunks[0]] == ["ok"]
            assert [pt.point_id for pt in caller.browsed_memories[0]] == [
                memory_point_id(event_id="evt-0", kind="session", speaker_id=None)
            ]
    finally:
        engine.dispose()


@pytest.mark.parametrize(
    ("error", "response"),
    [
        (TimeoutError("model timed out"), None),
        (MemoryCallError("non-json"), None),
        (None, ""),
        (None, "not json"),
        (None, None),
    ],
)
def test_model_failure_writes_nothing_and_leaves_chunk(
    migrated_database: str,
    error: BaseException | None,
    response: object,
) -> None:
    engine = create_database_engine(migrated_database)
    chunks = MemoryChunkStore()
    memories = InMemoryMemoryStore()
    try:
        with engine.connect() as connection:
            msg = _message()
            _accept_and_vectorize(connection, msg, chunks)
            outcome = write_memory(
                connection,
                msg,
                caller=FixedCaller(response, error=error),
                embedder=FixedEmbedder(),
                chunks=chunks,
                memories=memories,
                model_id=_LLM_MODEL,
                prompt_version=_PROMPT,
            )
            assert outcome.status == "failed"
            assert memories.points == {}
            assert chunks.get_chunk(chunk_point_id("evt-1")) is not None
            step = _steps(connection, 10)["memory"]
            assert step[0] == "failed"
            assert step[2] is not None
            assert _latest(connection) is None
    finally:
        engine.dispose()


@pytest.mark.parametrize(
    ("response", "linked_user"),
    [
        # Missing / empty session_memory or empty turns
        ({k: v for k, v in _valid_response().items() if k != "session_memory"}, None),
        (_valid_response(session_text=""), None),
        (_valid_response(session_text="   "), None),
        (_valid_response(session_turns=[]), None),
        # Wrong turn / extra turn / other session
        (_valid_response(session_turns=[{"session_id": _SESSION, "turn_id": "99"}]), None),
        (
            _valid_response(
                session_turns=[
                    {"session_id": _SESSION, "turn_id": "18"},
                    {"session_id": _SESSION, "turn_id": "19"},
                ]
            ),
            None,
        ),
        (_valid_response(session_turns=[{"session_id": "session-2", "turn_id": "18"}]), None),
        # Mismatched header fields
        (_valid_response(session_id="session-2"), None),
        (_valid_response(turn_id="99"), None),
        (_valid_response(start_at="2026-10-31T08:00:00Z"), None),
        (_valid_response(end_at="2026-10-31T09:59:00Z"), None),
        # Wrong speaker (e.g., speaker from tool output or mentioned person)
        (
            _valid_response(
                user_memories=[
                    {
                        "speaker_id": "8",
                        "text": "Speaker 8 prefers Tuesday.",
                        "turns": [{"session_id": _SESSION, "turn_id": "18"}],
                    }
                ]
            ),
            None,
        ),
        # Two user memories (same speaker or different speakers)
        (
            _valid_response(
                user_memories=[
                    {
                        "speaker_id": "7",
                        "text": "First memory.",
                        "turns": [{"session_id": _SESSION, "turn_id": "18"}],
                    },
                    {
                        "speaker_id": "7",
                        "text": "Second memory.",
                        "turns": [{"session_id": _SESSION, "turn_id": "18"}],
                    },
                ]
            ),
            None,
        ),
        # hot_user_id returned for unlinked speaker
        (
            _valid_response(
                user_memories=[
                    {
                        "speaker_id": "7",
                        "hot_user_id": "99",
                        "text": "Speaker 7 wants to ship.",
                        "turns": [{"session_id": _SESSION, "turn_id": "18"}],
                    }
                ]
            ),
            None,
        ),
        # Contradictory hot_user_id for linked speaker 99
        (
            _valid_response(
                user_memories=[
                    {
                        "speaker_id": "7",
                        "hot_user_id": "100",
                        "text": "Speaker 7 wants to ship.",
                        "turns": [{"session_id": _SESSION, "turn_id": "18"}],
                    }
                ]
            ),
            "99",
        ),
        # Invalid kind, audio vector, citation object, unknown stand-in
        (_valid_response(extra_session={"kind": "topic"}), None),
        (_valid_response(extra_root={"audio": [0.1, 0.2]}), None),
        (_valid_response(extra_session={"citations": [{"kind": "transcript"}]}), None),
        (_valid_response(extra_root={"unknown_field": "stand-in"}), None),
    ],
)
def test_invalid_response_writes_zero_points(
    migrated_database: str,
    response: dict[str, object],
    linked_user: str | None,
) -> None:
    engine = create_database_engine(migrated_database)
    chunks = MemoryChunkStore()
    memories = InMemoryMemoryStore()
    try:
        with engine.connect() as connection:
            msg = _message(hot_user_id=linked_user) if linked_user else _message()
            _accept_and_vectorize(connection, msg, chunks)
            outcome = write_memory(
                connection,
                msg,
                caller=FixedCaller(response),
                embedder=FixedEmbedder(),
                chunks=chunks,
                memories=memories,
                model_id=_LLM_MODEL,
                prompt_version=_PROMPT,
            )
            assert outcome.status == "failed"
            assert memories.points == {}
            assert _steps(connection, 10)["memory"][0] == "failed"
            assert _metadata(connection, 10, "memory")["validation_passed"] is False
            assert _latest(connection) is None
    finally:
        engine.dispose()


def test_session_memory_mentioning_other_person_without_user_memory_passes(
    migrated_database: str,
) -> None:
    engine = create_database_engine(migrated_database)
    chunks = MemoryChunkStore()
    memories = InMemoryMemoryStore()
    response = _valid_response(
        session_text="Speaker 7 said Dana will review the pilot.",
        user_memories=[],
    )
    try:
        with engine.connect() as connection:
            msg = _message()
            _accept_and_vectorize(connection, msg, chunks)
            outcome = write_memory(
                connection,
                msg,
                caller=FixedCaller(response),
                embedder=FixedEmbedder(),
                chunks=chunks,
                memories=memories,
                model_id=_LLM_MODEL,
                prompt_version=_PROMPT,
            )
            assert outcome.status == "done"
            assert len(memories.points) == 1
    finally:
        engine.dispose()


def test_partial_qdrant_failure_leaves_memory_step_not_done(migrated_database: str) -> None:
    engine = create_database_engine(migrated_database)
    chunks = MemoryChunkStore()
    memories = InMemoryMemoryStore(fail_on_kind="user")
    try:
        with engine.connect() as connection:
            msg = _message()
            _accept_and_vectorize(connection, msg, chunks)
            outcome = write_memory(
                connection,
                msg,
                caller=FixedCaller(_valid_response()),
                embedder=FixedEmbedder(),
                chunks=chunks,
                memories=memories,
                model_id=_LLM_MODEL,
                prompt_version=_PROMPT,
            )
            assert outcome.status == "failed"
            assert _steps(connection, 10)["memory"][0] != "done"
            # Finalize must NOT be claimable when memory did not finish
            assert _claim_next_name(connection) is None
            assert _latest(connection) is None
    finally:
        engine.dispose()


def test_memory_does_not_run_before_chunk_exists(migrated_database: str) -> None:
    engine = create_database_engine(migrated_database)
    chunks = MemoryChunkStore()
    memories = InMemoryMemoryStore()
    caller = FixedCaller(_valid_response())
    try:
        with engine.connect() as connection:
            msg = _message()
            _accept(connection, msg)
            # Vectorize is still pending, chunk does not exist
            outcome = write_memory(
                connection,
                msg,
                caller=caller,
                embedder=FixedEmbedder(),
                chunks=chunks,
                memories=memories,
                model_id=_LLM_MODEL,
                prompt_version=_PROMPT,
            )
            assert outcome.status == "skipped"
            assert caller.requests == []
            assert memories.points == {}

            # Even if vectorize were marked done without a chunk point, memory fails cleanly
            connection.execute(
                text(
                    "UPDATE delibero.ingest_step SET status = 'done' "
                    "WHERE run_id = 10 AND step = 'vectorize'"
                )
            )
            connection.commit()
            outcome_missing = write_memory(
                connection,
                msg,
                caller=caller,
                embedder=FixedEmbedder(),
                chunks=chunks,
                memories=memories,
                model_id=_LLM_MODEL,
                prompt_version=_PROMPT,
            )
            assert outcome_missing.status == "failed"
            assert caller.requests == []
            assert memories.points == {}
    finally:
        engine.dispose()


def test_logs_carry_ids_and_omit_memory_text_and_secrets(
    migrated_database: str,
    caplog: pytest.LogCaptureFixture,
) -> None:
    engine = create_database_engine(migrated_database)
    chunks = MemoryChunkStore()
    memories = InMemoryMemoryStore()
    secret_text = "PRIVATE_MEMORY_CONTENT_123"
    caplog.set_level(logging.DEBUG, logger="delibero.memory")
    try:
        with engine.connect() as connection:
            msg = _message()
            _accept_and_vectorize(connection, msg, chunks)
            write_memory(
                connection,
                msg,
                caller=FixedCaller(_valid_response(session_text=secret_text)),
                embedder=FixedEmbedder(),
                chunks=chunks,
                memories=memories,
                model_id=_LLM_MODEL,
                prompt_version=_PROMPT,
            )
    finally:
        engine.dispose()

    done_logs = [record for record in caplog.records if record.message == "memory step done"]
    assert done_logs
    fields = done_logs[-1].ceho_fields  # type: ignore[attr-defined]
    assert fields["event_id"] == "evt-1"
    assert fields["session_id"] == _SESSION
    assert fields["turn_id"] == "18"
    assert fields["speaker_id"] == "7"
    assert secret_text not in caplog.text
    assert _QUOTE not in caplog.text


def test_validation_error_raises_on_invalid_input() -> None:
    with pytest.raises(MemoryValidationError):
        validate_memory_response(_chunk_context(), {"session_memory": None})


def _chunk_context(*, hot_user_id: str | None = None) -> ChunkContext:
    return ChunkContext(
        point_id=chunk_point_id("evt-1"),
        event_id="evt-1",
        bus_msg_id=10,
        tenant_id=_TENANT,
        project_id=_PROJECT,
        session_id=_SESSION,
        turn_id="18",
        turn_index=0,
        speaker_id="7",
        hot_user_id=hot_user_id,
        quote=_QUOTE,
        start_at="2026-10-31T09:00:00Z",
        end_at="2026-10-31T09:00:01Z",
    )


def _ready_memory_point(
    *,
    event_id: str,
    bus_msg_id: int,
    turn_index: int,
    text: str,
    tenant_id: str = _TENANT,
    project_id: str = _PROJECT,
    session_id: str = _SESSION,
    ready: bool = True,
) -> MemoryPoint:
    return MemoryPoint(
        point_id=memory_point_id(event_id=event_id, kind="session", speaker_id=None),
        dense_text=(1.0, 2.0),
        sparse_bm25=bm25_sparse_vector(text),
        payload={
            "kind": "session",
            "text": text,
            "tenant_id": tenant_id,
            "project_id": project_id,
            "session_id": session_id,
            "chunk_id": chunk_point_id(event_id),
            "speaker_id": None,
            "turn_index": turn_index,
            "event_id": event_id,
            "bus_msg_id": bus_msg_id,
            "ready": ready,
        },
    )


def _accept(connection: Connection, message: dict[str, object]) -> None:
    accept_message(
        connection,
        message,
        tenant_id=str(message["tenant_id"]),
        chunks=_NoChunks(),
    )


def _accept_and_vectorize(
    connection: Connection,
    message: dict[str, object],
    chunks: MemoryChunkStore,
) -> None:
    _accept(connection, message)
    vectorize(
        connection,
        [message],
        text=TextClients(
            embedder=FixedEmbedder(),
            model_id=_EMBED_MODEL,
            prompt_version=_PROMPT,
        ),
        store=chunks,
    )


class _NoChunks:
    def quote_for_turn(self, *, session_id: str, turn_id: str) -> str | None:
        return None


def _message(**overrides: object) -> dict[str, object]:
    payload: dict[str, object] = {
        "turn_id": "18",
        "turn_index": 0,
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
        "project_id": _PROJECT,
        "session_id": _SESSION,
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


def _latest(connection: Connection) -> int | None:
    value = connection.execute(
        text("SELECT latest_bus_msg_id FROM delibero.project WHERE project_id = :project_id"),
        {"project_id": _PROJECT},
    ).scalar_one()
    return None if value is None else int(value)


def _claim_next_name(connection: Connection) -> str | None:
    claimed = claim_next(connection)
    return None if claimed is None else claimed.step
