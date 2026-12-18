"""Citation and speaker-token checks for one editor call."""

from __future__ import annotations

import re
from collections.abc import Mapping, Sequence

from delibero.topic.report.document import Citation
from delibero.topic.types import DraftError, SessionMemory

_BRACE = re.compile(r"\{[^{}]*\}|\{")
_SPEAKER = re.compile(r"^\{@speaker:([^{}:]+)\}$")


def allowed_memories(
    memories: Sequence[SessionMemory],
    *,
    tenant_id: str,
    project_id: str,
) -> dict[str, SessionMemory]:
    """Session memories in this call that belong to this project."""
    allowed: dict[str, SessionMemory] = {}
    for memory in memories:
        if memory.kind != "session" or not memory.ready:
            continue
        if memory.tenant_id != tenant_id or memory.project_id != project_id:
            continue
        allowed[memory.memory_id] = memory
    return allowed


def speaker_ids(memories: Sequence[SessionMemory]) -> set[str]:
    """Speaker ids the editor may mention, taken from the allowed memories."""
    return {memory.speaker_id for memory in memories if memory.speaker_id}


def parse_citations(
    value: object,
    memories: Sequence[SessionMemory],
    *,
    tenant_id: str,
    project_id: str,
) -> list[Citation]:
    """Accept session-memory citations that belong to this call. Anything else fails."""
    if not isinstance(value, list):
        raise DraftError("citations are invalid")
    allowed = allowed_memories(memories, tenant_id=tenant_id, project_id=project_id)
    parsed: list[Citation] = []
    seen: set[tuple[str, str]] = set()
    for item in value:
        citation = _one_citation(item, allowed)
        key = (citation["kind"], citation["id"])
        if key in seen:
            raise DraftError("duplicate citation")
        seen.add(key)
        parsed.append(citation)
    return parsed


def check_tokens(markdown: str, speakers: set[str]) -> None:
    """Reject a speaker token the call did not provide, and any brace that is not one."""
    for match in _BRACE.finditer(markdown):
        parsed = _SPEAKER.fullmatch(match.group(0))
        if parsed is None or parsed.group(1) not in speakers:
            raise DraftError("speaker token is invalid")


def require_markdown(value: object, speakers: set[str]) -> str:
    """Return markdown that is non-empty, one line, and free of unknown person tokens."""
    if not isinstance(value, str) or value.strip() == "":
        raise DraftError("markdown is empty")
    if "\n" in value or "\r" in value:
        raise DraftError("markdown is invalid")
    check_tokens(value, speakers)
    return value


def _one_citation(item: object, allowed: Mapping[str, SessionMemory]) -> Citation:
    if not isinstance(item, Mapping) or set(item) != {"kind", "id"}:
        raise DraftError("citation is invalid")
    kind = item.get("kind")
    memory_id = item.get("id")
    if kind != "session_memory":
        raise DraftError("citation kind must be session_memory")
    if not isinstance(memory_id, str) or memory_id not in allowed:
        raise DraftError("citation is not in this call")
    return {"kind": "session_memory", "id": memory_id}
