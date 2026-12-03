"""Domain types, errors, protocols, and deterministic IDs for memory generation."""

from __future__ import annotations

import uuid
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from typing import Protocol

from delibero.vectorize import ChunkPoint

_NAMESPACE = uuid.uuid5(uuid.NAMESPACE_URL, "delibero/memories")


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


class MemoryBrowser(Protocol):
    """Scoped read-only browse interface exposed to the memory agent."""

    def browse_chunks(self, limit: int = 20) -> list[ChunkPoint]:
        """Return ready chunks for the active tenant and project."""

    def browse_memories(self, limit: int = 20) -> list[MemoryPoint]:
        """Return ready memories for the active tenant and project."""


class MemoryCaller(Protocol):
    """Call the memory agent once for one chunk."""

    def generate(self, request: MemoryRequest, browser: MemoryBrowser) -> object:
        """Return the parsed JSON object or raw JSON text from the model."""


def memory_point_id(*, event_id: str, kind: str, speaker_id: str | None) -> str:
    """Return the deterministic UUIDv5 for one memory point."""
    return str(uuid.uuid5(_NAMESPACE, f"{event_id}:{kind}:{speaker_id or ''}"))
