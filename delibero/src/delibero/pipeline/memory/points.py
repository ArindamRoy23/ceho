"""Chunk-context extraction and memory-point building."""

from __future__ import annotations

from collections.abc import Mapping, Sequence

from delibero.pipeline.memory.repository import RunState
from delibero.pipeline.memory.types import ChunkContext
from delibero.utils.qdrant.store import ChunkPoint, MemoryPoint, memory_point_id
from delibero.utils.values import identifier, time_text


def build_chunk_context(
    *,
    chunk_point: ChunkPoint,
    message: Mapping[str, object],
    run: RunState,
) -> ChunkContext | str:
    """Extract and verify chunk identity against the run; return an error string on mismatch."""
    payload = chunk_point.payload
    if payload.get("ready") is not False:
        return "chunk point is not in ready=false state"
    if payload.get("tenant_id") != run.tenant_id or payload.get("project_id") != run.project_id:
        return "chunk identity does not match the run"
    if payload.get("event_id") != run.event_id:
        return "chunk event_id does not match the run"
    session_id = identifier(payload.get("session_id"))
    speaker_id = identifier(payload.get("speaker_id"))
    quote = payload.get("quote")
    start_at = time_text(payload.get("start_at"))
    end_at = time_text(payload.get("end_at"))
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
    turn_id = identifier(turns[0].get("turn_id"))
    if turn_id is None or identifier(turns[0].get("session_id")) != session_id:
        return "chunk turn pair is invalid"

    msg_payload = message.get("payload")
    payload_map: Mapping[str, object] = msg_payload if isinstance(msg_payload, Mapping) else {}
    raw_index = payload_map.get("turn_index", message.get("turn_index", 0))
    if isinstance(raw_index, bool) or not isinstance(raw_index, int) or raw_index < 0:
        return "turn_index is invalid"
    hot_user_id = identifier(payload_map.get("hot_user_id", message.get("hot_user_id")))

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


def build_memory_point(
    *,
    chunk: ChunkContext,
    kind: str,
    speaker_id: str | None,
    hot_user_id: str | None,
    content: str,
    dense_text: tuple[float, ...],
    metadata: Mapping[str, object],
) -> MemoryPoint:
    """Build one ``ready=False`` memory point with dense ``text`` vector only."""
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
        payload=payload,
    )


def step_metadata(model_id: str, prompt_version: str, validation_passed: bool) -> dict[str, object]:
    """Build the shared provenance metadata stored on both step details and memory points."""
    return {
        "model_id": model_id,
        "prompt_version": prompt_version,
        "validation_passed": validation_passed,
    }
