"""Memory generation package for Delibero.

Public entrypoints and domain types are re-exported here while each concern
lives in its own module:

- ``types``: domain dataclasses, errors, and protocols
- ``browser``: tenant/project/readiness-scoped Qdrant browsing and ordering
- ``agent``: Pydantic AI + ``LiteLLMModel`` memory caller
- ``validation``: pure check that the model returned memory text only
- ``points``: chunk context extraction and memory-point construction
- ``repository``: SQLAlchemy run/step persistence
- ``pipeline``: ``write_memory`` orchestration
"""

from delibero.pipeline.memory.agent import PydanticAIMemoryCaller
from delibero.pipeline.memory.browser import ScopedBrowser
from delibero.pipeline.memory.pipeline import write_memory
from delibero.pipeline.memory.types import (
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
)
from delibero.pipeline.memory.validation import validate_memory_response
from delibero.utils.qdrant.store import memory_point_id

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
