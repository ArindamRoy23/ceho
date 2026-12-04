"""Pure validation of memory agent responses against chunk identity."""

from __future__ import annotations

import json
from collections.abc import Mapping, Sequence

from delibero.memory.types import (
    ChunkContext,
    MemoryValidationError,
    ValidatedMemory,
    ValidatedUserMemory,
)

_ALLOWED_ROOT_KEYS = frozenset(
    {"session_id", "turn_id", "start_at", "end_at", "session_memory", "user_memories"}
)
_ALLOWED_SESSION_KEYS = frozenset({"text", "turns", "kind"})
_ALLOWED_USER_KEYS = frozenset({"speaker_id", "text", "turns", "hot_user_id", "kind"})
_ALLOWED_TURN_KEYS = frozenset({"session_id", "turn_id"})


def validate_memory_response(chunk: ChunkContext, raw: object) -> ValidatedMemory:
    """Purely validate a model response against the chunk. Calls no external store."""
    payload = _decode_response_object(raw)
    if set(payload.keys()) - _ALLOWED_ROOT_KEYS:
        raise MemoryValidationError("memory response contains disallowed fields")
    _validate_chunk_headers(chunk, payload)
    session_text = _validate_session_memory(chunk, payload.get("session_memory"))
    user_memory = _validate_user_memories(chunk, payload.get("user_memories"))
    return ValidatedMemory(session_text=session_text, user_memory=user_memory)


def id_str(value: object) -> str | None:
    """Coerce an identifier field to a non-empty string, or return None."""
    if isinstance(value, bool):
        return None
    if isinstance(value, int):
        return str(value)
    if isinstance(value, str):
        stripped = value.strip()
        return stripped or None
    return None


def time_str(value: object) -> str | None:
    """Coerce a timestamp field to a non-empty string, or return None."""
    if isinstance(value, str) and value.strip():
        return value.strip()
    if isinstance(value, (int, float)) and not isinstance(value, bool):
        return str(value)
    return None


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
    if id_str(raw.get("session_id")) != chunk.session_id:
        raise MemoryValidationError("session_id does not match chunk")
    if id_str(raw.get("turn_id")) != chunk.turn_id:
        raise MemoryValidationError("turn_id does not match chunk")
    if time_str(raw.get("start_at")) != chunk.start_at:
        raise MemoryValidationError("start_at does not match chunk")
    if time_str(raw.get("end_at")) != chunk.end_at:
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
    if id_str(entry.get("speaker_id")) != chunk.speaker_id:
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
    model_value = id_str(entry.get("hot_user_id"))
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
        id_str(entry.get("session_id")) != chunk.session_id
        or id_str(entry.get("turn_id")) != chunk.turn_id
    ):
        raise MemoryValidationError(f"{label} turn does not match chunk")
