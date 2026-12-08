"""Orchestrate the memory step for one vectorized chunk.

Validation runs before any Qdrant write. A single validation error writes
nothing and leaves the chunk intact. This step never sets ``ready=True`` and
never updates ``latest_bus_msg_id``.
"""

from __future__ import annotations

from collections.abc import Mapping, Sequence

from sqlalchemy.engine import Connection

from delibero.logging import get_logger
from delibero.pipeline.memory.browser import (
    ScopedBrowser,
    earlier_turns_ready,
    latest_previous_text,
    ready_session_memories,
)
from delibero.pipeline.memory.points import build_chunk_context, build_memory_point, step_metadata
from delibero.pipeline.memory.repository import (
    RunState,
    fail_memory_step,
    load_run_state,
    mark_memory_done,
)
from delibero.pipeline.memory.types import (
    ChunkContext,
    ChunkReader,
    MemoryCaller,
    MemoryOutcome,
    MemoryRequest,
    MemoryStore,
    MemoryValidationError,
    ValidatedMemory,
)
from delibero.pipeline.memory.validation import validate_memory_response
from delibero.pipeline.steps import claim_step
from delibero.pipeline.vectorize.pipeline import TextEmbedder
from delibero.utils.embeddings import EmbedError
from delibero.utils.qdrant.store import MemoryPoint, StoreError, chunk_point_id

logger = get_logger(__name__)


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

    ready_prior = ready_session_memories(chunk, memories)
    if not earlier_turns_ready(chunk.turn_index, ready_prior):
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
    request = MemoryRequest(chunk=chunk, previous_session_memory=latest_previous_text(ready_prior))
    raw_or_outcome = _call_model(connection, chunk, request, caller, browser)
    if isinstance(raw_or_outcome, MemoryOutcome):
        return raw_or_outcome

    validated_or_outcome = _validate_or_fail(
        connection, chunk, raw_or_outcome, model_id, prompt_version
    )
    if isinstance(validated_or_outcome, MemoryOutcome):
        return validated_or_outcome

    meta = step_metadata(model_id, prompt_version, True)
    points_or_outcome = _embed_and_build_points(
        connection, chunk, validated_or_outcome, embedder, meta
    )
    if isinstance(points_or_outcome, MemoryOutcome):
        return points_or_outcome

    return _persist_and_finish(connection, chunk, points_or_outcome, memories, meta)


def _load_eligible_run(connection: Connection, message: Mapping[str, object]) -> RunState | None:
    run_id = message.get("bus_msg_id")
    if isinstance(run_id, bool) or not isinstance(run_id, int):
        return None
    run = load_run_state(connection, run_id)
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
    run: RunState,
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
        fail_memory_step(connection, run.run_id, "chunk is missing", None)
        return MemoryOutcome(status="failed", error="chunk is missing")

    chunk = build_chunk_context(chunk_point=chunk_point, message=message, run=run)
    if isinstance(chunk, str):
        if claim_step(connection, run_id=run.run_id, step="memory") is None:
            return MemoryOutcome(status="skipped")
        logger.error("memory failed", event_id=run.event_id, bus_msg_id=run.run_id, error=chunk)
        fail_memory_step(
            connection, run.run_id, chunk, step_metadata(model_id, prompt_version, False)
        )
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
        fail_memory_step(connection, chunk.bus_msg_id, "memory model timed out", None)
        return MemoryOutcome(status="failed", error="memory model timed out")
    except Exception:
        logger.exception("memory failed", **fields)
        fail_memory_step(connection, chunk.bus_msg_id, "memory model failed", None)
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
        fail_memory_step(
            connection, chunk.bus_msg_id, reason, step_metadata(model_id, prompt_version, False)
        )
        return MemoryOutcome(status="failed", error=reason)


def _embed_and_build_points(
    connection: Connection,
    chunk: ChunkContext,
    validated: ValidatedMemory,
    embedder: TextEmbedder,
    meta: Mapping[str, object],
) -> list[MemoryPoint] | MemoryOutcome:
    texts = [validated.session_text]
    if validated.user_memory is not None:
        texts.append(validated.user_memory.text)
    fields = _chunk_log_fields(chunk)
    try:
        embedded = list(embedder.embed(texts))
    except EmbedError:
        logger.exception("memory embedding failed", **fields)
        fail_memory_step(connection, chunk.bus_msg_id, "embedding failed", None)
        return MemoryOutcome(status="failed", error="embedding failed")

    if len(embedded) != len(texts) or any(
        item.error is not None or item.vector is None for item in embedded
    ):
        logger.error("memory embedding failed", error="embedding failed", **fields)
        fail_memory_step(connection, chunk.bus_msg_id, "embedding failed", None)
        return MemoryOutcome(status="failed", error="embedding failed")

    session_vec = embedded[0].vector
    assert session_vec is not None
    points = [
        build_memory_point(
            chunk=chunk,
            kind="session",
            speaker_id=None,
            hot_user_id=None,
            content=validated.session_text,
            dense_text=session_vec,
            metadata=meta,
        )
    ]
    if validated.user_memory is not None:
        user_vec = embedded[1].vector
        assert user_vec is not None
        points.append(
            build_memory_point(
                chunk=chunk,
                kind="user",
                speaker_id=validated.user_memory.speaker_id,
                hot_user_id=validated.user_memory.hot_user_id,
                content=validated.user_memory.text,
                dense_text=user_vec,
                metadata=meta,
            )
        )
    return points


def _persist_and_finish(
    connection: Connection,
    chunk: ChunkContext,
    points: Sequence[MemoryPoint],
    memories: MemoryStore,
    meta: Mapping[str, object],
) -> MemoryOutcome:
    fields = _chunk_log_fields(chunk)
    for point in points:
        try:
            memories.upsert(point)
        except StoreError:
            logger.exception("memory store failed", **fields)
            fail_memory_step(connection, chunk.bus_msg_id, "point was not acknowledged", None)
            return MemoryOutcome(status="failed", error="point was not acknowledged")
    mark_memory_done(connection, chunk.bus_msg_id, meta)
    logger.info("memory step done", point_count=len(points), **fields)
    return MemoryOutcome(status="done")


def _chunk_log_fields(chunk: ChunkContext) -> dict[str, str]:
    return {
        "event_id": chunk.event_id,
        "session_id": chunk.session_id,
        "turn_id": chunk.turn_id,
        "speaker_id": chunk.speaker_id,
    }
