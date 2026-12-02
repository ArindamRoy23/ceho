"""Write one session memory, and at most one user memory, for a chunk.

The call is one agent completion per chunk, after the chunk point exists.
Validation runs before any memory write. ``ready`` stays false and
``latest_bus_msg_id`` does not move. A later turn of the same session waits
until every smaller ``turn_index``, starting at 0, has a ready session memory.
"""

from __future__ import annotations

import json
import uuid
import zlib
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from typing import Literal, Protocol

from pydantic import BaseModel, ConfigDict, ValidationError
from sqlalchemy import text
from sqlalchemy.engine import Connection

from ceho.logging import get_logger
from delibero.ingest import claim_step
from delibero.vectorize import EmbedError, StoreError, TextEmbedder, chunk_point_id

logger = get_logger(__name__)

MEMORIES = "memories"
_NAMESPACE = uuid.uuid5(uuid.NAMESPACE_URL, "delibero/memories")
_CALL_FAILED = "memory call failed"
_INVALID = "memory validation failed"
_NOT_ACKNOWLEDGED = "point was not acknowledged"
_EMBEDDING_FAILED = "embedding failed"


class MemoryError(Exception):
    """The memory model call failed before a draft existed."""


class MemoryModel(Protocol):
    """One structured completion. The handler validates the object it returns."""

    def complete(self, request: MemoryRequest) -> object:
        """Return a draft, or raise ``MemoryError``."""


class MemoryStore(Protocol):
    """Chunks and memories the step can read, plus acknowledged memory writes."""

    def points(self) -> Sequence[StoredPoint]:
        """Return every point, including other tenants. The handler filters."""

    def upsert(self, point: MemoryPoint) -> None:
        """Store one memory point and wait for acknowledgement."""


@dataclass(frozen=True)
class StoredPoint:
    """One chunk or memory the handler is allowed to filter itself."""

    point_id: str
    kind: str
    text: str
    tenant_id: str
    project_id: str
    session_id: str
    turn_id: str
    turn_index: int
    event_id: str
    bus_msg_id: int
    ready: bool
    speaker_id: str


@dataclass(frozen=True)
class SparseVector:
    """A named sparse vector. Indices are unique and sorted."""

    indices: tuple[int, ...]
    values: tuple[float, ...]


@dataclass(frozen=True)
class MemoryPoint:
    """One memory as the store receives it. There is no audio vector."""

    point_id: str
    text_vector: tuple[float, ...]
    bm25: SparseVector
    payload: Mapping[str, object]


@dataclass(frozen=True)
class MemoryRequest:
    """What the agent is allowed to see for one chunk."""

    quote: str
    session_id: str
    turn_id: str
    speaker_id: str
    start_at: str
    end_at: str
    turn_index: int
    previous_event_id: str | None
    previous_text: str | None
    visible: tuple[tuple[str, str, str], ...]


@dataclass(frozen=True)
class ChunkContext:
    """The chunk a draft has to match. The model does not choose these."""

    session_id: str
    turn_id: str
    speaker_id: str
    start_at: str
    end_at: str
    linked_user_id: str | None


class _TurnRef(BaseModel):
    model_config = ConfigDict(extra="forbid")

    session_id: str | int
    turn_id: str | int


class _SessionBody(BaseModel):
    model_config = ConfigDict(extra="forbid")

    text: str
    turns: list[_TurnRef]
    kind: Literal["session"] | None = None


class _UserBody(BaseModel):
    model_config = ConfigDict(extra="forbid")

    speaker_id: str | int
    text: str
    turns: list[_TurnRef]
    hot_user_id: str | int | None = None
    kind: Literal["user"] | None = None


class MemoryDraft(BaseModel):
    """The object in the design. Unknown fields are rejected."""

    model_config = ConfigDict(extra="forbid")

    session_id: str | int
    turn_id: str | int
    start_at: str
    end_at: str
    session_memory: _SessionBody
    user_memories: list[_UserBody]


@dataclass(frozen=True)
class _Item:
    run_id: int
    event_id: str
    tenant_id: str
    project_id: str
    session_id: str
    turn_id: str
    speaker_id: str
    quote: str
    start_at: str
    end_at: str
    turn_index: int
    linked_user_id: str | None


def memory_point_id(event_id: str, kind: str, speaker_id: str) -> str:
    """UUIDv5 of the event id, the kind, and the speaker id."""
    return str(uuid.uuid5(_NAMESPACE, f"{event_id}\n{kind}\n{speaker_id}"))


def sparse_bm25(text: str) -> SparseVector:
    """Term frequencies for the named ``bm25`` vector. This is not a model call."""
    counts: dict[int, int] = {}
    for token in text.lower().split():
        index = zlib.crc32(token.encode()) & 0x7FFFFFFF
        counts[index] = counts.get(index, 0) + 1
    indices = tuple(sorted(counts))
    return SparseVector(indices=indices, values=tuple(float(counts[index]) for index in indices))


def memories_collection_spec(*, text_size: int) -> dict[str, object]:
    """Dense ``text`` and sparse ``bm25``. There is no audio vector."""
    return {
        "vectors": {"text": {"size": text_size, "distance": "Cosine"}},
        "sparse_vectors": {"bm25": {"modifier": "idf"}},
    }


def memory_upsert_path(collection: str = MEMORIES) -> str:
    """The full-point path. The write waits for acknowledgement."""
    return f"/collections/{collection}/points?wait=true"


def memory_upsert_body(point: MemoryPoint) -> dict[str, object]:
    """One memory point. The vector map is ``text`` and ``bm25`` only."""
    if "audio" in point.payload or "citation" in point.payload:
        raise StoreError("refusing a memory point with audio or a citation")
    vector: dict[str, object] = {
        "text": [float(value) for value in point.text_vector],
        "bm25": {
            "indices": list(point.bm25.indices),
            "values": [float(value) for value in point.bm25.values],
        },
    }
    if set(vector) != {"text", "bm25"}:
        raise StoreError("refusing a memory point that is not text and bm25")
    return {
        "points": [
            {
                "id": point.point_id,
                "vector": vector,
                "payload": dict(point.payload),
            }
        ]
    }


def previous_session_memory(
    points: Sequence[StoredPoint],
    *,
    tenant_id: str,
    project_id: str,
    session_id: str,
) -> StoredPoint | None:
    """The latest ready session memory for this session, or none."""
    ready = [
        point
        for point in points
        if point.kind == "session"
        and point.ready
        and point.tenant_id == tenant_id
        and point.project_id == project_id
        and point.session_id == session_id
    ]
    if not ready:
        return None
    return max(ready, key=lambda point: point.bus_msg_id)


def visible_points(
    points: Sequence[StoredPoint],
    *,
    tenant_id: str,
    project_id: str,
) -> tuple[StoredPoint, ...]:
    """Ready points of this tenant and project. Other projects are absent."""
    return tuple(
        point
        for point in points
        if point.ready and point.tenant_id == tenant_id and point.project_id == project_id
    )


def validate_draft(context: ChunkContext, draft: MemoryDraft) -> str | None:
    """Return a reason when the draft must not be written. This does not store."""
    if _id_text(draft.session_id) != context.session_id:
        return "session_id differs from the chunk"
    if _id_text(draft.turn_id) != context.turn_id:
        return "turn_id differs from the chunk"
    if draft.start_at != context.start_at or draft.end_at != context.end_at:
        return "span differs from the chunk"
    session = draft.session_memory
    if session.kind not in {None, "session"}:
        return "kind is not session"
    if not session.text.strip():
        return "session memory text is empty"
    if not _cites_only_this_turn(session.turns, context):
        return "session memory cites the wrong turn"
    if len(draft.user_memories) > 1:
        return "more than one user memory"
    if not draft.user_memories:
        return None
    user = draft.user_memories[0]
    if user.kind not in {None, "user"}:
        return "kind is not user"
    if _id_text(user.speaker_id) != context.speaker_id:
        return "speaker is not the turn speaker"
    if not user.text.strip():
        return "user memory text is empty"
    if not _cites_only_this_turn(user.turns, context):
        return "user memory cites the wrong turn"
    return _user_link(context, user.hot_user_id)


def remember(
    connection: Connection,
    messages: Sequence[Mapping[str, object]],
    *,
    model: MemoryModel,
    embedder: TextEmbedder,
    store: MemoryStore,
    model_id: str,
    prompt_version: str,
) -> None:
    """Claim each eligible memory step, validate one draft, and upsert.

    A turn whose earlier ``turn_index`` has no ready session memory is left
    pending. Another session in the same call is not held for it.
    """
    if not messages:
        return
    logger.info("memory started", batch_size=len(messages))
    for message in messages:
        _remember_one(
            connection,
            message,
            model=model,
            embedder=embedder,
            store=store,
            model_id=model_id,
            prompt_version=prompt_version,
        )


def _remember_one(
    connection: Connection,
    message: Mapping[str, object],
    *,
    model: MemoryModel,
    embedder: TextEmbedder,
    store: MemoryStore,
    model_id: str,
    prompt_version: str,
) -> None:
    run_id = message.get("bus_msg_id")
    if isinstance(run_id, bool) or not isinstance(run_id, int):
        return
    if _waiting(store, message):
        return
    if not _chunk_exists(store, message):
        logger.debug("memory waiting", bus_msg_id=run_id, reason="chunk missing")
        return
    claimed = claim_step(connection, run_id=run_id, step="memory")
    if claimed is None:
        return
    item = _prepare(connection, message)
    if isinstance(item, str):
        logger.error("memory failed", bus_msg_id=run_id, error=item)
        _fail(connection, run_id, item, _metadata(model_id, prompt_version, passed=False))
        return
    logger.debug(
        "item accepted",
        event_id=item.event_id,
        bus_msg_id=item.run_id,
        session_id=item.session_id,
        turn_id=item.turn_id,
        speaker_id=item.speaker_id,
        byte_count=len(item.quote.encode()),
    )
    draft = _draft(model, store, item)
    if isinstance(draft, str):
        passed = draft == _INVALID
        metadata = _metadata(model_id, prompt_version, passed=False) if passed else None
        _fail(connection, item.run_id, draft, metadata)
        return
    vectors = _embed(connection, embedder, item, draft)
    if vectors is None:
        return
    if not _store_points(connection, store, item, draft, vectors, model_id, prompt_version):
        return
    metadata = _metadata(model_id, prompt_version, passed=True)
    _mark_done(connection, item.run_id, metadata)
    logger.info(
        "step done",
        event_id=item.event_id,
        bus_msg_id=item.run_id,
        session_id=item.session_id,
        turn_id=item.turn_id,
        speaker_id=item.speaker_id,
    )


def _waiting(store: MemoryStore, message: Mapping[str, object]) -> bool:
    index = _turn_index(message)
    if index is None or index < 0:
        return False
    session_id = _identifier(message.get("session_id"))
    tenant_id = _identifier(message.get("tenant_id"))
    project_id = _identifier(message.get("project_id"))
    if session_id is None or tenant_id is None or project_id is None:
        return False
    points = store.points()
    for earlier in range(index):
        chunks = [
            point
            for point in points
            if point.kind == "chunk"
            and point.turn_index == earlier
            and point.session_id == session_id
            and point.tenant_id == tenant_id
            and point.project_id == project_id
        ]
        if len(chunks) != 1 or not _session_ready(points, chunks[0].event_id, tenant_id):
            logger.debug(
                "memory waiting",
                bus_msg_id=message.get("bus_msg_id"),
                session_id=session_id,
                turn_index=index,
                waiting_for=earlier,
            )
            return True
    return False


def _chunk_exists(store: MemoryStore, message: Mapping[str, object]) -> bool:
    event_id = _identifier(message.get("event_id"))
    tenant_id = _identifier(message.get("tenant_id"))
    project_id = _identifier(message.get("project_id"))
    if event_id is None or tenant_id is None or project_id is None:
        return False
    return any(
        point.kind == "chunk"
        and point.event_id == event_id
        and point.tenant_id == tenant_id
        and point.project_id == project_id
        for point in store.points()
    )


def _session_ready(points: Sequence[StoredPoint], event_id: str, tenant_id: str) -> bool:
    return any(
        point.kind == "session"
        and point.event_id == event_id
        and point.ready
        and point.tenant_id == tenant_id
        for point in points
    )


def _draft(model: MemoryModel, store: MemoryStore, item: _Item) -> MemoryDraft | str:
    points = store.points()
    previous = previous_session_memory(
        points,
        tenant_id=item.tenant_id,
        project_id=item.project_id,
        session_id=item.session_id,
    )
    visible = tuple(
        (point.event_id, point.kind, point.text)
        for point in visible_points(points, tenant_id=item.tenant_id, project_id=item.project_id)
    )
    request = MemoryRequest(
        quote=item.quote,
        session_id=item.session_id,
        turn_id=item.turn_id,
        speaker_id=item.speaker_id,
        start_at=item.start_at,
        end_at=item.end_at,
        turn_index=item.turn_index,
        previous_event_id=None if previous is None else previous.event_id,
        previous_text=None if previous is None else previous.text,
        visible=visible,
    )
    context = ChunkContext(
        session_id=item.session_id,
        turn_id=item.turn_id,
        speaker_id=item.speaker_id,
        start_at=item.start_at,
        end_at=item.end_at,
        linked_user_id=item.linked_user_id,
    )
    failure = _CALL_FAILED
    for attempt in (1, 2):
        try:
            raw = model.complete(request)
        except MemoryError:
            failure = _CALL_FAILED
            if attempt == 1:
                _retry_or_error(item, failure, attempt)
                continue
            logger.exception(
                "memory failed",
                event_id=item.event_id,
                bus_msg_id=item.run_id,
                session_id=item.session_id,
                turn_id=item.turn_id,
                speaker_id=item.speaker_id,
                error=failure,
            )
            return failure
        else:
            parsed = _parse(raw)
            if isinstance(parsed, str):
                failure = parsed
                _retry_or_error(item, failure, attempt)
            else:
                reason = validate_draft(context, parsed)
                if reason is None:
                    return parsed
                failure = _INVALID
                logger.debug(
                    "memory rejected",
                    event_id=item.event_id,
                    bus_msg_id=item.run_id,
                    reason=reason,
                )
                _retry_or_error(item, failure, attempt)
        if attempt == 1 and failure == _CALL_FAILED:
            continue
    return failure


def _parse(raw: object) -> MemoryDraft | str:
    if isinstance(raw, MemoryDraft):
        draft = raw
    else:
        try:
            draft = MemoryDraft.model_validate(raw)
        except ValidationError:
            return _INVALID
    return draft


def _retry_or_error(item: _Item, failure: str, attempt: int) -> None:
    if attempt == 1:
        logger.warning(
            "item retried",
            event_id=item.event_id,
            bus_msg_id=item.run_id,
            session_id=item.session_id,
            turn_id=item.turn_id,
            speaker_id=item.speaker_id,
            error=failure,
        )
        return
    logger.error(
        "memory failed",
        event_id=item.event_id,
        bus_msg_id=item.run_id,
        session_id=item.session_id,
        turn_id=item.turn_id,
        speaker_id=item.speaker_id,
        error=failure,
    )


def _embed(
    connection: Connection,
    embedder: TextEmbedder,
    item: _Item,
    draft: MemoryDraft,
) -> list[tuple[float, ...]] | None:
    texts = [draft.session_memory.text]
    texts.extend(user.text for user in draft.user_memories)
    failure = _embed_once(embedder, texts)
    if isinstance(failure, str):
        logger.warning(
            "item retried",
            event_id=item.event_id,
            bus_msg_id=item.run_id,
            session_id=item.session_id,
            turn_id=item.turn_id,
            speaker_id=item.speaker_id,
            error=failure,
        )
        failure = _embed_once(embedder, texts)
    if isinstance(failure, str):
        logger.error(
            "memory failed",
            event_id=item.event_id,
            bus_msg_id=item.run_id,
            session_id=item.session_id,
            turn_id=item.turn_id,
            speaker_id=item.speaker_id,
            error=failure,
        )
        _fail(connection, item.run_id, failure, None)
        return None
    return failure


def _embed_once(
    embedder: TextEmbedder,
    texts: Sequence[str],
) -> list[tuple[float, ...]] | str:
    try:
        results = list(embedder.embed(texts))
    except EmbedError:
        return _EMBEDDING_FAILED
    if len(results) != len(texts) or any(
        result.error or result.vector is None for result in results
    ):
        return _EMBEDDING_FAILED
    return [tuple(result.vector or ()) for result in results]


def _store_points(
    connection: Connection,
    store: MemoryStore,
    item: _Item,
    draft: MemoryDraft,
    vectors: Sequence[tuple[float, ...]],
    model_id: str,
    prompt_version: str,
) -> bool:
    metadata = _metadata(model_id, prompt_version, passed=True)
    session_point = _point(
        item,
        kind="session",
        speaker_id=item.speaker_id,
        text=draft.session_memory.text,
        vector=vectors[0],
        metadata=metadata,
        hot_user_id=None,
    )
    user_point = None
    if draft.user_memories:
        user_point = _point(
            item,
            kind="user",
            speaker_id=item.speaker_id,
            text=draft.user_memories[0].text,
            vector=vectors[1],
            metadata=metadata,
            hot_user_id=item.linked_user_id,
        )
    try:
        _upsert(store, session_point)
        if user_point is not None:
            _upsert(store, user_point)
    except StoreError:
        logger.exception(
            "memory failed",
            event_id=item.event_id,
            bus_msg_id=item.run_id,
            session_id=item.session_id,
            turn_id=item.turn_id,
            speaker_id=item.speaker_id,
            error=_NOT_ACKNOWLEDGED,
        )
        _fail(connection, item.run_id, _NOT_ACKNOWLEDGED, None)
        return False
    logger.info(
        "point stored",
        event_id=item.event_id,
        bus_msg_id=item.run_id,
        session_id=item.session_id,
        turn_id=item.turn_id,
        speaker_id=item.speaker_id,
    )
    return True


def _point(
    item: _Item,
    *,
    kind: str,
    speaker_id: str,
    text: str,
    vector: tuple[float, ...],
    metadata: Mapping[str, object],
    hot_user_id: str | None,
) -> MemoryPoint:
    payload: dict[str, object] = {
        "kind": kind,
        "text": text,
        "tenant_id": item.tenant_id,
        "project_id": item.project_id,
        "session_id": item.session_id,
        "chunk_id": chunk_point_id(item.event_id),
        "speaker_id": speaker_id,
        "event_id": item.event_id,
        "bus_msg_id": item.run_id,
        "ready": False,
    }
    if hot_user_id is not None:
        payload["hot_user_id"] = hot_user_id
    payload.update(metadata)
    return MemoryPoint(
        point_id=memory_point_id(item.event_id, kind, speaker_id),
        text_vector=vector,
        bm25=sparse_bm25(text),
        payload=payload,
    )


def _upsert(store: MemoryStore, point: MemoryPoint) -> None:
    memory_upsert_body(point)
    store.upsert(point)


def _cites_only_this_turn(turns: Sequence[_TurnRef], context: ChunkContext) -> bool:
    if len(turns) != 1:
        return False
    turn = turns[0]
    return (
        _id_text(turn.session_id) == context.session_id
        and _id_text(turn.turn_id) == context.turn_id
    )


def _user_link(context: ChunkContext, supplied: object) -> str | None:
    value = _id_text(supplied)
    if context.linked_user_id is None:
        if value is not None:
            return "hot user was not linked"
        return None
    if value is not None and value != context.linked_user_id:
        return "hot user differs from the link"
    return None


def _prepare(connection: Connection, message: Mapping[str, object]) -> _Item | str:
    run_id = message.get("bus_msg_id")
    if isinstance(run_id, bool) or not isinstance(run_id, int):
        return "bus_msg_id is invalid"
    row = _run(connection, run_id)
    if row is None:
        return "run is missing"
    if _identifier(message.get("tenant_id")) != row["tenant_id"]:
        return "tenant does not match the run"
    if _identifier(message.get("project_id")) != row["project_id"]:
        return "project does not match the run"
    if _identifier(message.get("event_id")) != row["event_id"]:
        return "event does not match the run"
    payload = message.get("payload")
    if not isinstance(payload, Mapping):
        return "payload is invalid"
    session_id = _identifier(message.get("session_id")) or _identifier(payload.get("session_id"))
    turn_id = _identifier(payload.get("turn_id"))
    speaker_id = _speaker(payload.get("speaker"))
    quote = payload.get("text")
    start = payload.get("start")
    end = payload.get("end")
    index = _turn_index(message)
    if (
        session_id is None
        or turn_id is None
        or speaker_id is None
        or not isinstance(quote, str)
        or not quote.strip()
        or not isinstance(start, str)
        or not isinstance(end, str)
        or index is None
    ):
        return "turn is required"
    return _Item(
        run_id=run_id,
        event_id=str(row["event_id"]),
        tenant_id=str(row["tenant_id"]),
        project_id=str(row["project_id"]),
        session_id=session_id,
        turn_id=turn_id,
        speaker_id=speaker_id,
        quote=quote,
        start_at=start.strip(),
        end_at=end.strip(),
        turn_index=index,
        linked_user_id=_identifier(payload.get("hot_user_id")),
    )


def _turn_index(message: Mapping[str, object]) -> int | None:
    payload = message.get("payload")
    value = payload.get("turn_index") if isinstance(payload, Mapping) else None
    if isinstance(value, bool) or not isinstance(value, int):
        return None
    return value


def _run(connection: Connection, run_id: int) -> Mapping[str, object] | None:
    scope = None if connection.in_transaction() else connection.begin()
    try:
        row = (
            connection.execute(
                text(
                    "SELECT r.event_id, r.project_id, p.tenant_id "
                    "FROM delibero.ingest_run AS r "
                    "JOIN delibero.project AS p ON p.project_id = r.project_id "
                    "WHERE r.bus_msg_id = :run_id"
                ),
                {"run_id": run_id},
            )
            .mappings()
            .one_or_none()
        )
    except Exception:
        if scope is not None:
            scope.rollback()
        logger.exception("memory failed", bus_msg_id=run_id)
        raise
    else:
        if scope is not None:
            scope.commit()
    if row is None:
        return None
    return dict(row)


def _metadata(model_id: str, prompt_version: str, *, passed: bool) -> dict[str, object]:
    return {
        "model_id": model_id,
        "prompt_version": prompt_version,
        "validation_passed": passed,
    }


def _mark_done(connection: Connection, run_id: int, metadata: Mapping[str, object]) -> None:
    _write(
        connection,
        "UPDATE delibero.ingest_step "
        "SET status = 'done', metadata = CAST(:metadata AS jsonb) "
        "WHERE run_id = :run_id AND step = 'memory' AND status = 'pending'",
        {"run_id": run_id, "metadata": json.dumps(metadata)},
    )


def _fail(
    connection: Connection,
    run_id: int,
    error: str,
    metadata: Mapping[str, object] | None,
) -> None:
    if metadata is None:
        _write(
            connection,
            "UPDATE delibero.ingest_step "
            "SET status = 'failed', last_error = :error "
            "WHERE run_id = :run_id AND step = 'memory' AND status = 'pending'",
            {"run_id": run_id, "error": error},
        )
        return
    _write(
        connection,
        "UPDATE delibero.ingest_step "
        "SET status = 'failed', last_error = :error, metadata = CAST(:metadata AS jsonb) "
        "WHERE run_id = :run_id AND step = 'memory' AND status = 'pending'",
        {"run_id": run_id, "error": error, "metadata": json.dumps(metadata)},
    )


def _write(connection: Connection, statement: str, params: Mapping[str, object]) -> None:
    scope = connection.begin_nested() if connection.in_transaction() else connection.begin()
    try:
        connection.execute(text(statement), dict(params))
    except Exception:
        scope.rollback()
        logger.exception("memory failed", bus_msg_id=params.get("run_id"))
        raise
    else:
        scope.commit()


def _speaker(value: object) -> str | None:
    return _identifier(value)


def _id_text(value: object) -> str | None:
    return _identifier(value)


def _identifier(value: object) -> str | None:
    if isinstance(value, bool):
        return None
    if isinstance(value, int):
        return str(value)
    if isinstance(value, str):
        stripped = value.strip()
        return stripped or None
    return None
