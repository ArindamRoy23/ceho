"""Pure validation of memory text. The chunk supplies every identity field."""

from __future__ import annotations

import json
from collections.abc import Mapping

from delibero.memory.types import (
    ChunkContext,
    MemoryValidationError,
    ValidatedMemory,
    ValidatedUserMemory,
)

_ALLOWED_ROOT_KEYS = frozenset({"session_memory", "user_memory"})


def validate_memory_response(chunk: ChunkContext, raw: object) -> ValidatedMemory:
    """Accept memory text and attach it to ``chunk``. Calls no external store."""
    payload = _decode_response_object(raw)
    if set(payload.keys()) - _ALLOWED_ROOT_KEYS:
        raise MemoryValidationError("memory response contains disallowed fields")
    session_text = _required_text(payload.get("session_memory"), "session_memory")
    user_memory = _optional_user_memory(chunk, payload)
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


def _required_text(value: object, label: str) -> str:
    if not isinstance(value, str):
        raise MemoryValidationError(f"{label} must be text")
    stripped = value.strip()
    if not stripped:
        raise MemoryValidationError(f"{label} text is empty")
    return stripped


def _optional_user_memory(
    chunk: ChunkContext,
    payload: Mapping[str, object],
) -> ValidatedUserMemory | None:
    if "user_memory" not in payload or payload.get("user_memory") is None:
        return None
    text = _required_text(payload.get("user_memory"), "user_memory")
    return ValidatedUserMemory(
        speaker_id=chunk.speaker_id,
        hot_user_id=chunk.hot_user_id,
        text=text,
    )
