"""Tenant-, project-, and readiness-enforced Qdrant browsing for memory calls."""

from __future__ import annotations

from collections.abc import Mapping, Sequence

from delibero.pipeline.memory.types import ChunkContext, ChunkReader, MemoryStore
from delibero.utils.qdrant.store import ChunkPoint, MemoryPoint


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


def ready_session_memories(chunk: ChunkContext, memories: MemoryStore) -> list[MemoryPoint]:
    """Return only ``ready=True`` session memories matching the chunk's scope and session."""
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


def earlier_turns_ready(turn_index: int, ready_memories: Sequence[MemoryPoint]) -> bool:
    """Return True when every prior turn in the session already has a ready session memory."""
    if turn_index == 0:
        return True
    ready_indices = {
        idx
        for point in ready_memories
        if isinstance((idx := point.payload.get("turn_index")), int) and not isinstance(idx, bool)
    }
    return all(expected in ready_indices for expected in range(turn_index))


def latest_previous_text(ready_memories: Sequence[MemoryPoint]) -> str | None:
    """Return the text of the most recent ready session memory by ``bus_msg_id``."""
    best_id: int | None = None
    best_text: str | None = None
    for point in ready_memories:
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
