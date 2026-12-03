"""Write and validate session and user memory points for one vectorized chunk.

Validation runs before any Qdrant write. A single validation error writes
nothing and leaves the chunk intact. Sparse ``bm25`` vectors are computed
locally from token counts. This step never sets ``ready=True`` and never
updates ``latest_bus_msg_id``.
"""

from __future__ import annotations

import hashlib
import json
import re
import uuid
from collections import Counter
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from typing import Protocol

from sqlalchemy import select, update
from sqlalchemy.engine import Connection
from sqlalchemy.orm import aliased
from sqlalchemy.sql.base import Executable

from ceho.logging import get_logger
from delibero.ingest import claim_step
from delibero.models import IngestRun, IngestStep, Project
from delibero.vectorize import ChunkPoint, EmbedError, StoreError, TextEmbedder, chunk_point_id

logger = get_logger(__name__)

_NAMESPACE = uuid.uuid5(uuid.NAMESPACE_URL, "delibero/memories")
_TOKEN_RE = re.compile(r"[a-z0-9]+")
_ALLOWED_ROOT_KEYS = frozenset(
    {"session_id", "turn_id", "start_at", "end_at", "session_memory", "user_memories"}
)
_ALLOWED_SESSION_KEYS = frozenset({"text", "turns", "kind"})
_ALLOWED_USER_KEYS = frozenset({"speaker_id", "text", "turns", "hot_user_id", "kind"})
_ALLOWED_TURN_KEYS = frozenset({"session_id", "turn_id"})


class MemoryValidationError(ValueError):
    """Raised when a model response violates the memory contract."""


class MemoryCallError(Exception):
    """Raised when the memory model call fails or returns unusable output."""


@dataclass(frozen=True)
class SparseVector:
    """A local token-frequency sparse vector for Qdrant's ``bm25`` slot."""

    indices: tuple[int, ...]
    values: tuple[float, ...]


@dataclass(frozen=True)
class MemoryPoint:
    """One point for the ``memories`` collection. No ``audio`` vector exists."""

    point_id: str
    dense_text: tuple[float, ...]
    sparse_bm25: SparseVector
    payload: Mapping[str, object]


@dataclass(frozen=True)
class ChunkContext:
    """The immutable chunk identity against which the response is validated."""

    point_id: str
    event_id: str
    bus_msg_id: int
    tenant_id: str
    project_id: str
    session_id: str
    turn_id: str
    turn_index: int
    speaker_id: str
    hot_user_id: str | None
    quote: str
    start_at: str
    end_at: str


@dataclass(frozen=True)
class MemoryRequest:
    """Input passed to the memory model for one chunk."""

    chunk: ChunkContext
    previous_session_memory: str | None


@dataclass(frozen=True)
class ValidatedUserMemory:
    """Validated user memory for the chunk's single valid speaker."""

    speaker_id: str
    hot_user_id: str | None
    text: str


@dataclass(frozen=True)
class ValidatedMemory:
    """Validated memory output ready to embed and upsert."""

    session_text: str
    user_memory: ValidatedUserMemory | None


@dataclass(frozen=True)
class MemoryOutcome:
    """Result of attempting the memory step for one message."""

    status: str
    error: str | None = None


@dataclass(frozen=True)
class _RunState:
    run_id: int
    event_id: str
    tenant_id: str
    project_id: str
    run_status: str
    vectorize_status: str | None
    memory_status: str | None
    memory_attempts: int | None


class ChunkReader(Protocol):
    """Read chunk points and browse ready chunks for one tenant and project."""

    def get_chunk(self, point_id: str) -> ChunkPoint | None:
        """Return the stored chunk point, or None when absent."""

    def browse_chunks(
        self,
        *,
        tenant_id: str,
        project_id: str,
        limit: int = 20,
    ) -> Sequence[ChunkPoint]:
        """Return ready chunk points for this tenant and project."""


class MemoryStore(Protocol):
    """Acknowledged writes and scoped reads on the ``memories`` collection."""

    def upsert(self, point: MemoryPoint) -> None:
        """Store one memory point and wait for acknowledgement."""

    def ready_session_memories(
        self,
        *,
        tenant_id: str,
        project_id: str,
        session_id: str,
    ) -> Sequence[MemoryPoint]:
        """Return ``ready=True`` session memories for one session."""

    def browse_memories(
        self,
        *,
        tenant_id: str,
        project_id: str,
        limit: int = 20,
    ) -> Sequence[MemoryPoint]:
        """Return ``ready=True`` memory points for this tenant and project."""


class ScopedBrowser:
    """Tenant-, project-, and readiness-enforced tool browser over Qdrant points.

    Even if a backing store returns points from another tenant, another
    project, or with ``ready`` not true, this wrapper drops them before the
    model sees them.
    """

    def __init__(
        self,
        *,
        tenant_id: str,
        project_id: str,
        chunks: ChunkReader,
        memories: MemoryStore,
    ) -> None:
        self._tenant_id = tenant_id
        self._project_id = project_id
        self._chunks = chunks
        self._memories = memories

    def browse_chunks(self, limit: int = 20) -> list[ChunkPoint]:
        """Return only ready chunk points belonging to this tenant and project."""
        raw = self._chunks.browse_chunks(
            tenant_id=self._tenant_id,
            project_id=self._project_id,
            limit=limit,
        )
        return [point for point in raw if self._matches_scope(point.payload)]

    def browse_memories(self, limit: int = 20) -> list[MemoryPoint]:
        """Return only ready memory points belonging to this tenant and project."""
        raw = self._memories.browse_memories(
            tenant_id=self._tenant_id,
            project_id=self._project_id,
            limit=limit,
        )
        return [point for point in raw if self._matches_scope(point.payload)]

    def _matches_scope(self, payload: Mapping[str, object]) -> bool:
        return (
            payload.get("ready") is True
            and payload.get("tenant_id") == self._tenant_id
            and payload.get("project_id") == self._project_id
        )


class MemoryCaller(Protocol):
    """Call the memory agent once for one chunk."""

    def generate(self, request: MemoryRequest, browser: ScopedBrowser) -> object:
        """Return the parsed JSON object or raw JSON text from the model."""


def memory_point_id(*, event_id: str, kind: str, speaker_id: str | None) -> str:
    """Return the deterministic UUIDv5 for one memory point."""
    return str(uuid.uuid5(_NAMESPACE, f"{event_id}:{kind}:{speaker_id or ''}"))


def bm25_sparse_vector(content: str) -> SparseVector:
    """Build a local deterministic sparse token vector with no model call."""
    counts = Counter(_TOKEN_RE.findall(content.lower()))
    if not counts:
        return SparseVector(indices=(), values=())
    by_index: dict[int, float] = {}
    for token, count in counts.items():
        digest = hashlib.blake2b(token.encode("utf-8"), digest_size=4).digest()
        index = int.from_bytes(digest, "big")
        by_index[index] = by_index.get(index, 0.0) + float(count)
    ordered = sorted(by_index.items())
    return SparseVector(
        indices=tuple(index for index, _ in ordered),
        values=tuple(value for _, value in ordered),
    )


def validate_memory_response(chunk: ChunkContext, raw: object) -> ValidatedMemory:
    """Purely validate a model response against the chunk. Calls no external store."""
    payload = _decode_response_object(raw)
    if set(payload.keys()) - _ALLOWED_ROOT_KEYS:
        raise MemoryValidationError("memory response contains disallowed fields")
    _validate_chunk_headers(chunk, payload)
    session_text = _validate_session_memory(chunk, payload.get("session_memory"))
    user_memory = _validate_user_memories(chunk, payload.get("user_memories"))
    return ValidatedMemory(session_text=session_text, user_memory=user_memory)


def write_memory(
    connection: Connection,
    message: Mapping[str, object],
    *,
    caller: MemoryCaller,
    embedder: TextEmbedder,
    chunks: ChunkReader,
    memories: MemoryStore,
    model_id: str,
    prompt_version: str,
) -> MemoryOutcome:
    """Run the memory step for one vectorized chunk."""
    run = _load_eligible_run(connection, message)
    if run is None:
        return MemoryOutcome(status="skipped")

    chunk_or_outcome = _resolve_chunk(connection, run, message, chunks, model_id, prompt_version)
    if isinstance(chunk_or_outcome, MemoryOutcome):
        return chunk_or_outcome
    chunk = chunk_or_outcome

    ready_prior = _filtered_ready_session_memories(chunk, memories)
    if not _earlier_turns_ready(chunk.turn_index, ready_prior):
        logger.debug(
            "memory waiting for earlier turn",
            event_id=chunk.event_id,
            session_id=chunk.session_id,
            turn_id=chunk.turn_id,
            turn_index=chunk.turn_index,
            speaker_id=chunk.speaker_id,
        )
        return MemoryOutcome(status="waiting")

    if claim_step(connection, run_id=run.run_id, step="memory") is None:
        return MemoryOutcome(status="skipped")

    browser = ScopedBrowser(
        tenant_id=chunk.tenant_id,
        project_id=chunk.project_id,
        chunks=chunks,
        memories=memories,
    )
    request = MemoryRequest(chunk=chunk, previous_session_memory=_latest_previous_text(ready_prior))
    raw_or_outcome = _call_model(connection, chunk, request, caller, browser)
    if isinstance(raw_or_outcome, MemoryOutcome):
        return raw_or_outcome

    validated_or_outcome = _validate_or_fail(
        connection, chunk, raw_or_outcome, model_id, prompt_version
    )
    if isinstance(validated_or_outcome, MemoryOutcome):
        return validated_or_outcome

    step_meta = _metadata(model_id, prompt_version, True)
    points_or_outcome = _embed_and_build_points(
        connection, chunk, validated_or_outcome, embedder, step_meta
    )
    if isinstance(points_or_outcome, MemoryOutcome):
        return points_or_outcome

    return _persist_and_finish(connection, chunk, points_or_outcome, memories, step_meta)


def _load_eligible_run(connection: Connection, message: Mapping[str, object]) -> _RunState | None:
    run_id = message.get("bus_msg_id")
    if isinstance(run_id, bool) or not isinstance(run_id, int):
        return None
    run = _load_run_state(connection, run_id)
    if run is None:
        return None
    if (
        run.run_status != "accepted"
        or run.vectorize_status != "done"
        or run.memory_status != "pending"
        or run.memory_attempts != 0
    ):
        return None
    return run


def _resolve_chunk(
    connection: Connection,
    run: _RunState,
    message: Mapping[str, object],
    chunks: ChunkReader,
    model_id: str,
    prompt_version: str,
) -> ChunkContext | MemoryOutcome:
    chunk_point = chunks.get_chunk(chunk_point_id(run.event_id))
    if chunk_point is None:
        if claim_step(connection, run_id=run.run_id, step="memory") is None:
            return MemoryOutcome(status="skipped")
        logger.error(
            "memory failed", event_id=run.event_id, bus_msg_id=run.run_id, error="chunk is missing"
        )
        _fail_step(connection, run.run_id, "chunk is missing", None)
        return MemoryOutcome(status="failed", error="chunk is missing")

    chunk = _build_chunk_context(chunk_point=chunk_point, message=message, run=run)
    if isinstance(chunk, str):
        if claim_step(connection, run_id=run.run_id, step="memory") is None:
            return MemoryOutcome(status="skipped")
        logger.error("memory failed", event_id=run.event_id, bus_msg_id=run.run_id, error=chunk)
        _fail_step(connection, run.run_id, chunk, _metadata(model_id, prompt_version, False))
        return MemoryOutcome(status="failed", error=chunk)
    return chunk


def _call_model(
    connection: Connection,
    chunk: ChunkContext,
    request: MemoryRequest,
    caller: MemoryCaller,
    browser: ScopedBrowser,
) -> object | MemoryOutcome:
    fields = _chunk_log_fields(chunk)
    logger.info("memory started", **fields)
    try:
        return caller.generate(request, browser)
    except TimeoutError:
        logger.warning("memory model timed out", error="memory model timed out", **fields)
        _fail_step(connection, chunk.bus_msg_id, "memory model timed out", None)
        return MemoryOutcome(status="failed", error="memory model timed out")
    except Exception:
        logger.exception("memory failed", **fields)
        _fail_step(connection, chunk.bus_msg_id, "memory model failed", None)
        return MemoryOutcome(status="failed", error="memory model failed")


def _validate_or_fail(
    connection: Connection,
    chunk: ChunkContext,
    raw_response: object,
    model_id: str,
    prompt_version: str,
) -> ValidatedMemory | MemoryOutcome:
    try:
        return validate_memory_response(chunk, raw_response)
    except MemoryValidationError as error:
        reason = str(error)
        logger.error("memory validation failed", error=reason, **_chunk_log_fields(chunk))
        _fail_step(connection, chunk.bus_msg_id, reason, _metadata(model_id, prompt_version, False))
        return MemoryOutcome(status="failed", error=reason)


def _embed_and_build_points(
    connection: Connection,
    chunk: ChunkContext,
    validated: ValidatedMemory,
    embedder: TextEmbedder,
    step_meta: Mapping[str, object],
) -> list[MemoryPoint] | MemoryOutcome:
    texts = [validated.session_text]
    if validated.user_memory is not None:
        texts.append(validated.user_memory.text)
    fields = _chunk_log_fields(chunk)
    try:
        embedded = list(embedder.embed(texts))
    except EmbedError:
        logger.exception("memory embedding failed", **fields)
        _fail_step(connection, chunk.bus_msg_id, "embedding failed", None)
        return MemoryOutcome(status="failed", error="embedding failed")

    if len(embedded) != len(texts) or any(
        item.error is not None or item.vector is None for item in embedded
    ):
        logger.error("memory embedding failed", error="embedding failed", **fields)
        _fail_step(connection, chunk.bus_msg_id, "embedding failed", None)
        return MemoryOutcome(status="failed", error="embedding failed")

    session_vec = embedded[0].vector
    assert session_vec is not None
    points = [
        _build_memory_point(
            chunk=chunk,
            kind="session",
            speaker_id=None,
            hot_user_id=None,
            content=validated.session_text,
            dense_text=session_vec,
            metadata=step_meta,
        )
    ]
    if validated.user_memory is not None:
        user_vec = embedded[1].vector
        assert user_vec is not None
        points.append(
            _build_memory_point(
                chunk=chunk,
                kind="user",
                speaker_id=validated.user_memory.speaker_id,
                hot_user_id=validated.user_memory.hot_user_id,
                content=validated.user_memory.text,
                dense_text=user_vec,
                metadata=step_meta,
            )
        )
    return points


def _persist_and_finish(
    connection: Connection,
    chunk: ChunkContext,
    points: Sequence[MemoryPoint],
    memories: MemoryStore,
    step_meta: Mapping[str, object],
) -> MemoryOutcome:
    fields = _chunk_log_fields(chunk)
    for point in points:
        try:
            memories.upsert(point)
        except StoreError:
            logger.exception("memory store failed", **fields)
            _fail_step(connection, chunk.bus_msg_id, "point was not acknowledged", None)
            return MemoryOutcome(status="failed", error="point was not acknowledged")
    _mark_done(connection, chunk.bus_msg_id, step_meta)
    logger.info("memory step done", point_count=len(points), **fields)
    return MemoryOutcome(status="done")


def _decode_response_object(raw: object) -> Mapping[str, object]:
    if isinstance(raw, str):
        if not raw.strip():
            raise MemoryValidationError("memory response is empty")
        try:
            raw = json.loads(raw)
        except json.JSONDecodeError as error:
            raise MemoryValidationError("memory response is not valid JSON") from error
    if not isinstance(raw, Mapping):
        raise MemoryValidationError("memory response must be an object")
    return raw


def _validate_chunk_headers(chunk: ChunkContext, raw: Mapping[str, object]) -> None:
    if _id_str(raw.get("session_id")) != chunk.session_id:
        raise MemoryValidationError("session_id does not match chunk")
    if _id_str(raw.get("turn_id")) != chunk.turn_id:
        raise MemoryValidationError("turn_id does not match chunk")
    if _time_str(raw.get("start_at")) != chunk.start_at:
        raise MemoryValidationError("start_at does not match chunk")
    if _time_str(raw.get("end_at")) != chunk.end_at:
        raise MemoryValidationError("end_at does not match chunk")


def _validate_session_memory(chunk: ChunkContext, raw: object) -> str:
    if not isinstance(raw, Mapping):
        raise MemoryValidationError("session_memory is required")
    if set(raw.keys()) - _ALLOWED_SESSION_KEYS:
        raise MemoryValidationError("session_memory contains disallowed fields")
    if "kind" in raw and raw.get("kind") != "session":
        raise MemoryValidationError("session_memory kind must be session")
    content = raw.get("text")
    if not isinstance(content, str) or not content.strip():
        raise MemoryValidationError("session_memory text is empty")
    _validate_turns(chunk, raw.get("turns"), "session_memory")
    return content.strip()


def _validate_user_memories(chunk: ChunkContext, raw: object) -> ValidatedUserMemory | None:
    if not isinstance(raw, Sequence) or isinstance(raw, (str, bytes)):
        raise MemoryValidationError("user_memories must be an array")
    if len(raw) == 0:
        return None
    if len(raw) > 1:
        raise MemoryValidationError("at most one user memory is allowed per turn")
    entry = raw[0]
    if not isinstance(entry, Mapping):
        raise MemoryValidationError("user memory entry must be an object")
    if set(entry.keys()) - _ALLOWED_USER_KEYS:
        raise MemoryValidationError("user memory contains disallowed fields")
    if "kind" in entry and entry.get("kind") != "user":
        raise MemoryValidationError("user memory kind must be user")
    if _id_str(entry.get("speaker_id")) != chunk.speaker_id:
        raise MemoryValidationError("user memory speaker_id does not match turn speaker")
    content = entry.get("text")
    if not isinstance(content, str) or not content.strip():
        raise MemoryValidationError("user memory text is empty")
    _validate_turns(chunk, entry.get("turns"), "user_memory")
    resolved_hot_user = _validate_hot_user_id(chunk.hot_user_id, entry)
    return ValidatedUserMemory(
        speaker_id=chunk.speaker_id,
        hot_user_id=resolved_hot_user,
        text=content.strip(),
    )


def _validate_hot_user_id(
    linked_hot_user_id: str | None,
    entry: Mapping[str, object],
) -> str | None:
    if "hot_user_id" not in entry or entry.get("hot_user_id") is None:
        return linked_hot_user_id
    model_value = _id_str(entry.get("hot_user_id"))
    if model_value is None:
        raise MemoryValidationError("hot_user_id is invalid")
    if linked_hot_user_id is None:
        raise MemoryValidationError("hot_user_id is forbidden for an unlinked speaker")
    if model_value != linked_hot_user_id:
        raise MemoryValidationError("hot_user_id contradicts linked speaker")
    return linked_hot_user_id


def _validate_turns(chunk: ChunkContext, raw_turns: object, label: str) -> None:
    if not isinstance(raw_turns, Sequence) or isinstance(raw_turns, (str, bytes)):
        raise MemoryValidationError(f"{label} turns must be an array")
    if len(raw_turns) != 1:
        raise MemoryValidationError(f"{label} turns must name only this chunk's turn")
    entry = raw_turns[0]
    if not isinstance(entry, Mapping):
        raise MemoryValidationError(f"{label} turn must be an object")
    if set(entry.keys()) - _ALLOWED_TURN_KEYS:
        raise MemoryValidationError(f"{label} turn contains disallowed fields")
    if (
        _id_str(entry.get("session_id")) != chunk.session_id
        or _id_str(entry.get("turn_id")) != chunk.turn_id
    ):
        raise MemoryValidationError(f"{label} turn does not match chunk")


def _build_chunk_context(
    *,
    chunk_point: ChunkPoint,
    message: Mapping[str, object],
    run: _RunState,
) -> ChunkContext | str:
    payload = chunk_point.payload
    if payload.get("ready") is not False:
        return "chunk point is not in ready=false state"
    if payload.get("tenant_id") != run.tenant_id or payload.get("project_id") != run.project_id:
        return "chunk identity does not match the run"
    if payload.get("event_id") != run.event_id:
        return "chunk event_id does not match the run"
    session_id = _id_str(payload.get("session_id"))
    speaker_id = _id_str(payload.get("speaker_id"))
    quote = payload.get("quote")
    start_at = _time_str(payload.get("start_at"))
    end_at = _time_str(payload.get("end_at"))
    turns = payload.get("turns")
    if (
        session_id is None
        or speaker_id is None
        or not isinstance(quote, str)
        or not quote.strip()
        or start_at is None
        or end_at is None
        or not isinstance(turns, Sequence)
        or len(turns) != 1
        or not isinstance(turns[0], Mapping)
    ):
        return "chunk payload is incomplete"
    turn_id = _id_str(turns[0].get("turn_id"))
    if turn_id is None or _id_str(turns[0].get("session_id")) != session_id:
        return "chunk turn pair is invalid"

    msg_payload = message.get("payload")
    payload_map: Mapping[str, object] = msg_payload if isinstance(msg_payload, Mapping) else {}
    raw_index = payload_map.get("turn_index", message.get("turn_index", 0))
    if isinstance(raw_index, bool) or not isinstance(raw_index, int) or raw_index < 0:
        return "turn_index is invalid"
    hot_user_id = _id_str(payload_map.get("hot_user_id", message.get("hot_user_id")))

    return ChunkContext(
        point_id=chunk_point.point_id,
        event_id=run.event_id,
        bus_msg_id=run.run_id,
        tenant_id=run.tenant_id,
        project_id=run.project_id,
        session_id=session_id,
        turn_id=turn_id,
        turn_index=raw_index,
        speaker_id=speaker_id,
        hot_user_id=hot_user_id,
        quote=quote,
        start_at=start_at,
        end_at=end_at,
    )


def _filtered_ready_session_memories(
    chunk: ChunkContext,
    memories: MemoryStore,
) -> list[MemoryPoint]:
    candidates = memories.ready_session_memories(
        tenant_id=chunk.tenant_id,
        project_id=chunk.project_id,
        session_id=chunk.session_id,
    )
    return [
        point
        for point in candidates
        if point.payload.get("kind") == "session"
        and point.payload.get("ready") is True
        and point.payload.get("tenant_id") == chunk.tenant_id
        and point.payload.get("project_id") == chunk.project_id
        and point.payload.get("session_id") == chunk.session_id
    ]


def _earlier_turns_ready(turn_index: int, ready_session_memories: Sequence[MemoryPoint]) -> bool:
    if turn_index == 0:
        return True
    ready_indices = {
        idx
        for point in ready_session_memories
        if isinstance((idx := point.payload.get("turn_index")), int) and not isinstance(idx, bool)
    }
    return all(expected in ready_indices for expected in range(turn_index))


def _latest_previous_text(ready_session_memories: Sequence[MemoryPoint]) -> str | None:
    best_id: int | None = None
    best_text: str | None = None
    for point in ready_session_memories:
        msg_id = point.payload.get("bus_msg_id")
        content = point.payload.get("text")
        if isinstance(msg_id, bool) or not isinstance(msg_id, int):
            continue
        if not isinstance(content, str) or not content.strip():
            continue
        if best_id is None or msg_id > best_id:
            best_id = msg_id
            best_text = content
    return best_text


def _build_memory_point(
    *,
    chunk: ChunkContext,
    kind: str,
    speaker_id: str | None,
    hot_user_id: str | None,
    content: str,
    dense_text: tuple[float, ...],
    metadata: Mapping[str, object],
) -> MemoryPoint:
    payload: dict[str, object] = {
        "kind": kind,
        "text": content,
        "tenant_id": chunk.tenant_id,
        "project_id": chunk.project_id,
        "session_id": chunk.session_id,
        "chunk_id": chunk.point_id,
        "speaker_id": speaker_id,
        "turns": [{"session_id": chunk.session_id, "turn_id": chunk.turn_id}],
        "turn_index": chunk.turn_index,
        "event_id": chunk.event_id,
        "bus_msg_id": chunk.bus_msg_id,
        "ready": False,
        **metadata,
    }
    if kind == "user" and hot_user_id is not None:
        payload["hot_user_id"] = hot_user_id
    return MemoryPoint(
        point_id=memory_point_id(event_id=chunk.event_id, kind=kind, speaker_id=speaker_id),
        dense_text=dense_text,
        sparse_bm25=bm25_sparse_vector(content),
        payload=payload,
    )


def _load_run_state(connection: Connection, run_id: int) -> _RunState | None:
    vectorize_step = aliased(IngestStep)
    memory_step = aliased(IngestStep)
    statement = (
        select(
            IngestRun.event_id,
            IngestRun.project_id,
            IngestRun.status.label("run_status"),
            Project.tenant_id,
            vectorize_step.status.label("vectorize_status"),
            memory_step.status.label("memory_status"),
            memory_step.attempt_count.label("memory_attempts"),
        )
        .join(Project, Project.project_id == IngestRun.project_id)
        .outerjoin(
            vectorize_step,
            (vectorize_step.run_id == IngestRun.bus_msg_id) & (vectorize_step.step == "vectorize"),
        )
        .outerjoin(
            memory_step,
            (memory_step.run_id == IngestRun.bus_msg_id) & (memory_step.step == "memory"),
        )
        .where(IngestRun.bus_msg_id == run_id)
    )
    scope = None if connection.in_transaction() else connection.begin()
    try:
        row = connection.execute(statement).mappings().one_or_none()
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
    attempts = row["memory_attempts"]
    return _RunState(
        run_id=run_id,
        event_id=str(row["event_id"]),
        tenant_id=str(row["tenant_id"]),
        project_id=str(row["project_id"]),
        run_status=str(row["run_status"]),
        vectorize_status=None if row["vectorize_status"] is None else str(row["vectorize_status"]),
        memory_status=None if row["memory_status"] is None else str(row["memory_status"]),
        memory_attempts=None if attempts is None else int(attempts),
    )


def _mark_done(connection: Connection, run_id: int, metadata: Mapping[str, object]) -> None:
    statement = (
        update(IngestStep)
        .where(
            IngestStep.run_id == run_id,
            IngestStep.step == "memory",
            IngestStep.status == "pending",
        )
        .values(status="done", details=dict(metadata))
    )
    _execute_write(connection, statement, run_id=run_id)


def _fail_step(
    connection: Connection,
    run_id: int,
    error: str,
    metadata: Mapping[str, object] | None,
) -> None:
    values: dict[str, object] = {"status": "failed", "last_error": error}
    if metadata is not None:
        values["details"] = dict(metadata)
    statement = (
        update(IngestStep)
        .where(
            IngestStep.run_id == run_id,
            IngestStep.step == "memory",
            IngestStep.status == "pending",
        )
        .values(**values)
    )
    _execute_write(connection, statement, run_id=run_id)


def _execute_write(connection: Connection, statement: Executable, *, run_id: int) -> None:
    scope = connection.begin_nested() if connection.in_transaction() else connection.begin()
    try:
        connection.execute(statement)
    except Exception:
        scope.rollback()
        logger.exception("memory failed", bus_msg_id=run_id)
        raise
    else:
        scope.commit()


def _metadata(model_id: str, prompt_version: str, validation_passed: bool) -> dict[str, object]:
    return {
        "model_id": model_id,
        "prompt_version": prompt_version,
        "validation_passed": validation_passed,
    }


def _chunk_log_fields(chunk: ChunkContext) -> dict[str, str]:
    return {
        "event_id": chunk.event_id,
        "session_id": chunk.session_id,
        "turn_id": chunk.turn_id,
        "speaker_id": chunk.speaker_id,
    }


def _id_str(value: object) -> str | None:
    if isinstance(value, bool):
        return None
    if isinstance(value, int):
        return str(value)
    if isinstance(value, str):
        stripped = value.strip()
        return stripped or None
    return None


def _time_str(value: object) -> str | None:
    if isinstance(value, str) and value.strip():
        return value.strip()
    if isinstance(value, (int, float)) and not isinstance(value, bool):
        return str(value)
    return None
