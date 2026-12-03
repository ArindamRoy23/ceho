"""Write and validate session and user memory points for one vectorized chunk.

Memory runs as one agent call per chunk after the chunk's text point exists.
The call goes through Pydantic AI with ``pydantic_ai_litellm.LiteLLMModel``,
and text embeddings go through ``litellm.embedding``. Sparse ``bm25`` vectors
are computed locally from token counts. Validation runs before any Qdrant
write. A single validation error writes nothing and leaves the chunk intact.
This step never sets ``ready=True`` and never updates ``latest_bus_msg_id``.
"""

from __future__ import annotations

import hashlib
import json
import re
import uuid
from collections import Counter
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from typing import Any, Protocol

import litellm
from pydantic_ai import Agent, RunContext
from pydantic_ai.models import Model
from pydantic_ai_litellm import LiteLLMModel
from sqlalchemy import text
from sqlalchemy.engine import Connection

from ceho.logging import get_logger
from delibero.ingest import claim_step
from delibero.vectorize import (
    ChunkPoint,
    Embedded,
    EmbedError,
    StoreError,
    TextEmbedder,
    chunk_point_id,
)

logger = get_logger(__name__)

_NAMESPACE = uuid.uuid5(uuid.NAMESPACE_URL, "delibero/memories")
_TOKEN_RE = re.compile(r"[a-z0-9]+")
_ALLOWED_ROOT_KEYS = frozenset(
    {"session_id", "turn_id", "start_at", "end_at", "session_memory", "user_memories"}
)
_ALLOWED_SESSION_KEYS = frozenset({"text", "turns", "kind"})
_ALLOWED_USER_KEYS = frozenset({"speaker_id", "text", "turns", "hot_user_id", "kind"})
_ALLOWED_TURN_KEYS = frozenset({"session_id", "turn_id"})
_SYSTEM_PROMPT = (
    "You summarize a single published conversation turn into JSON with keys "
    "session_id, turn_id, start_at, end_at, session_memory, and user_memories. "
    "Only cite this turn's session_id and turn_id, and only emit a user memory "
    "for this turn's speaker_id. Return JSON only."
)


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


class LiteLLMTextEmbedder:
    """Text embeddings through ``litellm.embedding`` using ``DELIBERO_EMBEDDING_MODEL_ID``."""

    def __init__(self, *, model_id: str, api_key: str) -> None:
        self._model_id = model_id
        self._api_key = api_key

    def embed(self, texts: Sequence[str]) -> list[Embedded]:
        """Embed every text in one LiteLLM SDK call."""
        if not texts:
            return []
        try:
            response = litellm.embedding(
                model=self._model_id,
                input=list(texts),
                api_key=self._api_key,
            )
        except Exception as error:
            raise EmbedError("embedding failed") from error
        data = (
            response.get("data")
            if isinstance(response, Mapping)
            else getattr(response, "data", None)
        )
        if not isinstance(data, Sequence) or len(data) != len(texts):
            raise EmbedError("embedding response shape is invalid")
        ordered = sorted(
            data,
            key=lambda item: int(item["index"]) if isinstance(item, Mapping) else int(item.index),
        )
        results: list[Embedded] = []
        for item in ordered:
            raw_vector = (
                item.get("embedding")
                if isinstance(item, Mapping)
                else getattr(item, "embedding", None)
            )
            if not isinstance(raw_vector, Sequence) or not raw_vector:
                raise EmbedError("embedding vector is empty")
            results.append(Embedded(vector=tuple(float(value) for value in raw_vector), error=None))
        return results


class PydanticAIMemoryCaller:
    """Run one Pydantic AI agent call through ``pydantic_ai_litellm.LiteLLMModel``."""

    def __init__(
        self,
        *,
        model_id: str,
        api_key: str,
        model: Model | None = None,
    ) -> None:
        selected: Model = model if model is not None else LiteLLMModel(model_id, api_key=api_key)
        self._agent: Agent[ScopedBrowser, str] = Agent(
            selected,
            deps_type=ScopedBrowser,
            output_type=str,
            system_prompt=_SYSTEM_PROMPT,
        )

        @self._agent.tool
        def browse_chunks(
            ctx: RunContext[ScopedBrowser], limit: int = 10
        ) -> list[dict[str, object]]:
            """Browse ready chunks for this tenant and project."""
            points = ctx.deps.browse_chunks(limit=limit)
            return [
                {
                    "session_id": point.payload.get("session_id"),
                    "turns": point.payload.get("turns"),
                    "speaker_id": point.payload.get("speaker_id"),
                    "quote": point.payload.get("quote"),
                }
                for point in points
            ]

        @self._agent.tool
        def browse_memories(
            ctx: RunContext[ScopedBrowser], limit: int = 10
        ) -> list[dict[str, object]]:
            """Browse ready memories for this tenant and project."""
            points = ctx.deps.browse_memories(limit=limit)
            return [
                {
                    "kind": point.payload.get("kind"),
                    "session_id": point.payload.get("session_id"),
                    "speaker_id": point.payload.get("speaker_id"),
                    "text": point.payload.get("text"),
                }
                for point in points
            ]

    def generate(self, request: MemoryRequest, browser: ScopedBrowser) -> object:
        """Invoke the agent once and decode its JSON output."""
        prompt = _build_prompt(request)
        try:
            result = self._agent.run_sync(prompt, deps=browser)
        except TimeoutError:
            raise
        except Exception as error:
            raise MemoryCallError("memory model call failed") from error
        raw = result.output
        if not isinstance(raw, str) or not raw.strip():
            raise MemoryCallError("empty memory response")
        try:
            return json.loads(raw)
        except json.JSONDecodeError as error:
            raise MemoryCallError("memory response is not valid JSON") from error


def memory_point_id(*, event_id: str, kind: str, speaker_id: str | None) -> str:
    """Return the deterministic UUIDv5 for one memory point."""
    key = f"{event_id}:{kind}:{speaker_id or ''}"
    return str(uuid.uuid5(_NAMESPACE, key))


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
    if isinstance(raw, str):
        if not raw.strip():
            raise MemoryValidationError("memory response is empty")
        try:
            raw = json.loads(raw)
        except json.JSONDecodeError as error:
            raise MemoryValidationError("memory response is not valid JSON") from error
    if not isinstance(raw, Mapping):
        raise MemoryValidationError("memory response must be an object")
    unknown_root = set(raw.keys()) - _ALLOWED_ROOT_KEYS
    if unknown_root:
        raise MemoryValidationError("memory response contains disallowed fields")
    if _id_str(raw.get("session_id")) != chunk.session_id:
        raise MemoryValidationError("session_id does not match chunk")
    if _id_str(raw.get("turn_id")) != chunk.turn_id:
        raise MemoryValidationError("turn_id does not match chunk")
    if _time_str(raw.get("start_at")) != chunk.start_at:
        raise MemoryValidationError("start_at does not match chunk")
    if _time_str(raw.get("end_at")) != chunk.end_at:
        raise MemoryValidationError("end_at does not match chunk")

    session_raw = raw.get("session_memory")
    session_text = _validate_session_memory(chunk, session_raw)

    users_raw = raw.get("user_memories")
    user_memory = _validate_user_memories(chunk, users_raw)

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
    """Run the memory step for one vectorized chunk.

    Enforces per-session producer ordering before claiming the step, validates
    before any Qdrant write, upserts with ``ready=False``, and never updates
    ``latest_bus_msg_id``.
    """
    run_id = message.get("bus_msg_id")
    if isinstance(run_id, bool) or not isinstance(run_id, int):
        return MemoryOutcome(status="skipped")

    run_row = _load_run_state(connection, run_id)
    if run_row is None:
        return MemoryOutcome(status="skipped")
    if run_row["run_status"] != "accepted":
        return MemoryOutcome(status="skipped")
    if run_row["vectorize_status"] != "done":
        return MemoryOutcome(status="skipped")
    if run_row["memory_status"] != "pending" or int(run_row["memory_attempts"]) != 0:
        return MemoryOutcome(status="skipped")

    event_id = str(run_row["event_id"])
    tenant_id = str(run_row["tenant_id"])
    project_id = str(run_row["project_id"])
    expected_chunk_id = chunk_point_id(event_id)
    chunk_point = chunks.get_chunk(expected_chunk_id)
    if chunk_point is None:
        claimed = claim_step(connection, run_id=run_id, step="memory")
        if claimed is None:
            return MemoryOutcome(status="skipped")
        logger.error(
            "memory failed", event_id=event_id, bus_msg_id=run_id, error="chunk is missing"
        )
        _fail_step(connection, run_id, "chunk is missing", None)
        return MemoryOutcome(status="failed", error="chunk is missing")

    chunk = _build_chunk_context(
        chunk_point=chunk_point,
        message=message,
        run_id=run_id,
        event_id=event_id,
        tenant_id=tenant_id,
        project_id=project_id,
    )
    if isinstance(chunk, str):
        claimed = claim_step(connection, run_id=run_id, step="memory")
        if claimed is None:
            return MemoryOutcome(status="skipped")
        logger.error("memory failed", event_id=event_id, bus_msg_id=run_id, error=chunk)
        _fail_step(connection, run_id, chunk, _metadata(model_id, prompt_version, False))
        return MemoryOutcome(status="failed", error=chunk)

    ready_prior = _filtered_ready_session_memories(
        memories.ready_session_memories(
            tenant_id=chunk.tenant_id,
            project_id=chunk.project_id,
            session_id=chunk.session_id,
        ),
        tenant_id=chunk.tenant_id,
        project_id=chunk.project_id,
        session_id=chunk.session_id,
    )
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

    claimed = claim_step(connection, run_id=run_id, step="memory")
    if claimed is None:
        return MemoryOutcome(status="skipped")

    previous_text = _latest_previous_text(ready_prior)
    browser = ScopedBrowser(
        tenant_id=chunk.tenant_id,
        project_id=chunk.project_id,
        chunks=chunks,
        memories=memories,
    )
    request = MemoryRequest(chunk=chunk, previous_session_memory=previous_text)
    logger.info(
        "memory started",
        event_id=chunk.event_id,
        session_id=chunk.session_id,
        turn_id=chunk.turn_id,
        speaker_id=chunk.speaker_id,
    )

    try:
        raw_response = caller.generate(request, browser)
    except TimeoutError:
        logger.warning(
            "memory model timed out",
            event_id=chunk.event_id,
            session_id=chunk.session_id,
            turn_id=chunk.turn_id,
            speaker_id=chunk.speaker_id,
            error="memory model timed out",
        )
        _fail_step(connection, run_id, "memory model timed out", None)
        return MemoryOutcome(status="failed", error="memory model timed out")
    except Exception:
        logger.exception(
            "memory failed",
            event_id=chunk.event_id,
            session_id=chunk.session_id,
            turn_id=chunk.turn_id,
            speaker_id=chunk.speaker_id,
        )
        _fail_step(connection, run_id, "memory model failed", None)
        return MemoryOutcome(status="failed", error="memory model failed")

    try:
        validated = validate_memory_response(chunk, raw_response)
    except MemoryValidationError as error:
        reason = str(error)
        logger.error(
            "memory validation failed",
            event_id=chunk.event_id,
            session_id=chunk.session_id,
            turn_id=chunk.turn_id,
            speaker_id=chunk.speaker_id,
            error=reason,
        )
        _fail_step(connection, run_id, reason, _metadata(model_id, prompt_version, False))
        return MemoryOutcome(status="failed", error=reason)

    texts_to_embed = [validated.session_text]
    if validated.user_memory is not None:
        texts_to_embed.append(validated.user_memory.text)
    try:
        embedded = list(embedder.embed(texts_to_embed))
    except EmbedError:
        logger.exception(
            "memory embedding failed",
            event_id=chunk.event_id,
            session_id=chunk.session_id,
            turn_id=chunk.turn_id,
            speaker_id=chunk.speaker_id,
        )
        _fail_step(connection, run_id, "embedding failed", None)
        return MemoryOutcome(status="failed", error="embedding failed")

    if len(embedded) != len(texts_to_embed) or any(
        item.error is not None or item.vector is None for item in embedded
    ):
        logger.error(
            "memory embedding failed",
            event_id=chunk.event_id,
            session_id=chunk.session_id,
            turn_id=chunk.turn_id,
            speaker_id=chunk.speaker_id,
            error="embedding failed",
        )
        _fail_step(connection, run_id, "embedding failed", None)
        return MemoryOutcome(status="failed", error="embedding failed")

    step_meta = _metadata(model_id, prompt_version, True)
    session_vector = embedded[0].vector
    assert session_vector is not None
    points: list[MemoryPoint] = [
        _build_memory_point(
            chunk=chunk,
            kind="session",
            speaker_id=None,
            hot_user_id=None,
            content=validated.session_text,
            dense_text=session_vector,
            metadata=step_meta,
        )
    ]
    if validated.user_memory is not None:
        user_vector = embedded[1].vector
        assert user_vector is not None
        points.append(
            _build_memory_point(
                chunk=chunk,
                kind="user",
                speaker_id=validated.user_memory.speaker_id,
                hot_user_id=validated.user_memory.hot_user_id,
                content=validated.user_memory.text,
                dense_text=user_vector,
                metadata=step_meta,
            )
        )

    for point in points:
        try:
            memories.upsert(point)
        except StoreError:
            logger.exception(
                "memory store failed",
                event_id=chunk.event_id,
                session_id=chunk.session_id,
                turn_id=chunk.turn_id,
                speaker_id=chunk.speaker_id,
            )
            _fail_step(connection, run_id, "point was not acknowledged", None)
            return MemoryOutcome(status="failed", error="point was not acknowledged")

    _mark_done(connection, run_id, step_meta)
    logger.info(
        "memory step done",
        event_id=chunk.event_id,
        session_id=chunk.session_id,
        turn_id=chunk.turn_id,
        speaker_id=chunk.speaker_id,
        point_count=len(points),
    )
    return MemoryOutcome(status="done")


def _validate_session_memory(chunk: ChunkContext, raw: object) -> str:
    if not isinstance(raw, Mapping):
        raise MemoryValidationError("session_memory is required")
    unknown = set(raw.keys()) - _ALLOWED_SESSION_KEYS
    if unknown:
        raise MemoryValidationError("session_memory contains disallowed fields")
    if "kind" in raw and raw.get("kind") != "session":
        raise MemoryValidationError("session_memory kind must be session")
    content = raw.get("text")
    if not isinstance(content, str) or not content.strip():
        raise MemoryValidationError("session_memory text is empty")
    _validate_turns(chunk, raw.get("turns"), "session_memory")
    return content.strip()


def _validate_user_memories(
    chunk: ChunkContext,
    raw: object,
) -> ValidatedUserMemory | None:
    if not isinstance(raw, Sequence) or isinstance(raw, (str, bytes)):
        raise MemoryValidationError("user_memories must be an array")
    if len(raw) == 0:
        return None
    if len(raw) > 1:
        raise MemoryValidationError("at most one user memory is allowed per turn")
    entry = raw[0]
    if not isinstance(entry, Mapping):
        raise MemoryValidationError("user memory entry must be an object")
    unknown = set(entry.keys()) - _ALLOWED_USER_KEYS
    if unknown:
        raise MemoryValidationError("user memory contains disallowed fields")
    if "kind" in entry and entry.get("kind") != "user":
        raise MemoryValidationError("user memory kind must be user")
    speaker_id = _id_str(entry.get("speaker_id"))
    if speaker_id is None or speaker_id != chunk.speaker_id:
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
    session_id = _id_str(entry.get("session_id"))
    turn_id = _id_str(entry.get("turn_id"))
    if session_id != chunk.session_id or turn_id != chunk.turn_id:
        raise MemoryValidationError(f"{label} turn does not match chunk")


def _build_chunk_context(
    *,
    chunk_point: ChunkPoint,
    message: Mapping[str, object],
    run_id: int,
    event_id: str,
    tenant_id: str,
    project_id: str,
) -> ChunkContext | str:
    payload = chunk_point.payload
    if payload.get("ready") is not False:
        return "chunk point is not in ready=false state"
    if payload.get("tenant_id") != tenant_id or payload.get("project_id") != project_id:
        return "chunk identity does not match the run"
    if payload.get("event_id") != event_id:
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
        event_id=event_id,
        bus_msg_id=run_id,
        tenant_id=tenant_id,
        project_id=project_id,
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
    candidates: Sequence[MemoryPoint],
    *,
    tenant_id: str,
    project_id: str,
    session_id: str,
) -> list[MemoryPoint]:
    return [
        point
        for point in candidates
        if point.payload.get("kind") == "session"
        and point.payload.get("ready") is True
        and point.payload.get("tenant_id") == tenant_id
        and point.payload.get("project_id") == project_id
        and point.payload.get("session_id") == session_id
    ]


def _earlier_turns_ready(turn_index: int, ready_session_memories: Sequence[MemoryPoint]) -> bool:
    if turn_index == 0:
        return True
    ready_indices: set[int] = set()
    for point in ready_session_memories:
        idx = point.payload.get("turn_index")
        if isinstance(idx, int) and not isinstance(idx, bool):
            ready_indices.add(idx)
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
    }
    if kind == "user" and hot_user_id is not None:
        payload["hot_user_id"] = hot_user_id
    payload.update(metadata)
    return MemoryPoint(
        point_id=memory_point_id(event_id=chunk.event_id, kind=kind, speaker_id=speaker_id),
        dense_text=dense_text,
        sparse_bm25=bm25_sparse_vector(content),
        payload=payload,
    )


def _metadata(model_id: str, prompt_version: str, validation_passed: bool) -> dict[str, object]:
    return {
        "model_id": model_id,
        "prompt_version": prompt_version,
        "validation_passed": validation_passed,
    }


def _build_prompt(request: MemoryRequest) -> str:
    chunk = request.chunk
    body: dict[str, object] = {
        "session_id": chunk.session_id,
        "turn_id": chunk.turn_id,
        "speaker_id": chunk.speaker_id,
        "start_at": chunk.start_at,
        "end_at": chunk.end_at,
        "quote": chunk.quote,
        "previous_session_memory": request.previous_session_memory,
    }
    return json.dumps(body, sort_keys=True)


def _load_run_state(connection: Connection, run_id: int) -> Mapping[str, Any] | None:
    scope = None if connection.in_transaction() else connection.begin()
    try:
        row = (
            connection.execute(
                text(
                    "SELECT r.event_id, r.project_id, r.status AS run_status, p.tenant_id, "
                    "v.status AS vectorize_status, m.status AS memory_status, "
                    "m.attempt_count AS memory_attempts "
                    "FROM delibero.ingest_run AS r "
                    "JOIN delibero.project AS p ON p.project_id = r.project_id "
                    "LEFT JOIN delibero.ingest_step AS v "
                    "  ON v.run_id = r.bus_msg_id AND v.step = 'vectorize' "
                    "LEFT JOIN delibero.ingest_step AS m "
                    "  ON m.run_id = r.bus_msg_id AND m.step = 'memory' "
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
    return None if row is None else dict(row)


def _mark_done(connection: Connection, run_id: int, metadata: Mapping[str, object]) -> None:
    _write(
        connection,
        "UPDATE delibero.ingest_step "
        "SET status = 'done', metadata = CAST(:metadata AS jsonb) "
        "WHERE run_id = :run_id AND step = 'memory' AND status = 'pending'",
        {"run_id": run_id, "metadata": json.dumps(metadata)},
    )


def _fail_step(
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
