"""Chunk-context extraction, local BM25 sparse vectors, and memory-point building."""

from __future__ import annotations

import hashlib
import re
from collections import Counter
from collections.abc import Mapping, Sequence

from delibero.memory.repository import RunState
from delibero.memory.types import ChunkContext, MemoryPoint, SparseVector, memory_point_id
from delibero.memory.validation import id_str, time_str
from delibero.vectorize import ChunkPoint

_TOKEN_RE = re.compile(r"[a-z0-9]+")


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
    session_id = id_str(payload.get("session_id"))
    speaker_id = id_str(payload.get("speaker_id"))
    quote = payload.get("quote")
    start_at = time_str(payload.get("start_at"))
    end_at = time_str(payload.get("end_at"))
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
    turn_id = id_str(turns[0].get("turn_id"))
    if turn_id is None or id_str(turns[0].get("session_id")) != session_id:
        return "chunk turn pair is invalid"

    msg_payload = message.get("payload")
    payload_map: Mapping[str, object] = msg_payload if isinstance(msg_payload, Mapping) else {}
    raw_index = payload_map.get("turn_index", message.get("turn_index", 0))
    if isinstance(raw_index, bool) or not isinstance(raw_index, int) or raw_index < 0:
        return "turn_index is invalid"
    hot_user_id = id_str(payload_map.get("hot_user_id", message.get("hot_user_id")))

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
    """Build one ``ready=False`` memory point with dense text and local BM25 vectors."""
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


def step_metadata(model_id: str, prompt_version: str, validation_passed: bool) -> dict[str, object]:
    """Build the shared provenance metadata stored on both step details and memory points."""
    return {
        "model_id": model_id,
        "prompt_version": prompt_version,
        "validation_passed": validation_passed,
    }
