"""Memory generation package for Delibero.

Public entrypoints and domain types are re-exported here while each concern
lives in its own module:

- ``types``: domain dataclasses, errors, protocols, and deterministic IDs
- ``browser``: tenant/project/readiness-scoped Qdrant browsing and ordering
- ``agent``: Pydantic AI + ``LiteLLMModel`` memory caller
- ``validation``: pure model-response validation against chunk identity
- ``points``: chunk context extraction and memory-point construction
- ``repository``: SQLAlchemy run/step persistence
- ``pipeline``: ``write_memory`` orchestration
"""

from delibero.memory.agent import PydanticAIMemoryCaller
from delibero.memory.browser import ScopedBrowser
from delibero.memory.pipeline import write_memory
from delibero.memory.types import (
    ChunkContext,
    ChunkReader,
    MemoryBrowser,
    MemoryCaller,
    MemoryCallError,
    MemoryOutcome,
    MemoryPoint,
    MemoryRequest,
    MemoryStore,
    MemoryValidationError,
    ValidatedMemory,
    ValidatedUserMemory,
    memory_point_id,
)
from delibero.memory.validation import validate_memory_response

__all__ = [
    "ChunkContext",
    "ChunkReader",
    "MemoryBrowser",
    "MemoryCallError",
    "MemoryCaller",
    "MemoryOutcome",
    "MemoryPoint",
    "MemoryRequest",
    "MemoryStore",
    "MemoryValidationError",
    "PydanticAIMemoryCaller",
    "ScopedBrowser",
    "ValidatedMemory",
    "ValidatedUserMemory",
    "memory_point_id",
    "validate_memory_response",
    "write_memory",
]
