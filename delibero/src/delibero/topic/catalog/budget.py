"""Split a memory list into successive calls without truncating one memory."""

from __future__ import annotations

import json
from collections.abc import Sequence

from delibero.topic.types import SessionMemory


def memory_payload(memory: SessionMemory) -> dict[str, object]:
    """The memory fields the router and the editor are allowed to see."""
    return {
        "memory_id": memory.memory_id,
        "session_id": memory.session_id,
        "speaker_id": memory.speaker_id,
        "bus_msg_id": memory.bus_msg_id,
        "text": memory.text,
    }


def slice_memories(
    memories: Sequence[SessionMemory],
    budget: int,
) -> list[list[SessionMemory]]:
    """Pack memories in ``bus_msg_id`` order. A single memory over the budget is its own call."""
    ordered = sorted(memories, key=lambda item: (item.bus_msg_id, item.memory_id))
    slices: list[list[SessionMemory]] = []
    current: list[SessionMemory] = []
    used = 0
    for memory in ordered:
        size = len(json.dumps(memory_payload(memory), sort_keys=True))
        if current and used + size > budget:
            slices.append(current)
            current = []
            used = 0
        current.append(memory)
        used += size
    if current:
        slices.append(current)
    return slices
