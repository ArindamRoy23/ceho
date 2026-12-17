"""Choose the target bus id, the quiet period, and the memory delta."""

from __future__ import annotations

from collections.abc import Sequence
from datetime import datetime, timezone

from delibero.topic.types import IngestMark, SessionMemory


def target_bus_id(marks: Sequence[IngestMark]) -> int | None:
    """Greatest finished bus id that does not pass an unfinished message for the project."""
    unfinished = [mark.bus_msg_id for mark in marks if mark.status == "accepted"]
    ceiling = min(unfinished) if unfinished else None
    done = [
        mark.bus_msg_id
        for mark in marks
        if mark.status == "done" and (ceiling is None or mark.bus_msg_id < ceiling)
    ]
    if not done:
        return None
    return max(done)


def quiet_elapsed(
    marks: Sequence[IngestMark],
    *,
    now: datetime,
    quiet_seconds: float,
) -> bool:
    """True when no run for the project has finished inside the quiet window."""
    finished = [_finished_at(mark) for mark in marks]
    moments = [moment for moment in finished if moment is not None]
    if not moments:
        return False
    return (now - max(moments)).total_seconds() >= quiet_seconds


def select_delta(
    memories: Sequence[SessionMemory],
    *,
    tenant_id: str,
    project_id: str,
    fingerprint: int | None,
    target: int,
) -> list[SessionMemory]:
    """Ready session memories for this project above the fingerprint and at or under the target."""
    selected = [
        memory
        for memory in memories
        if _in_delta(
            memory,
            tenant_id=tenant_id,
            project_id=project_id,
            fingerprint=fingerprint,
            target=target,
        )
    ]
    selected.sort(key=lambda item: (item.bus_msg_id, item.memory_id))
    return selected


def _in_delta(
    memory: SessionMemory,
    *,
    tenant_id: str,
    project_id: str,
    fingerprint: int | None,
    target: int,
) -> bool:
    if memory.kind != "session" or not memory.ready:
        return False
    if memory.tenant_id != tenant_id or memory.project_id != project_id:
        return False
    if memory.bus_msg_id > target:
        return False
    return fingerprint is None or memory.bus_msg_id > fingerprint


def _finished_at(mark: IngestMark) -> datetime | None:
    moment = mark.finished_at
    if mark.status not in {"done", "failed"} or not isinstance(moment, datetime):
        return None
    if moment.tzinfo is None:
        return moment.replace(tzinfo=timezone.utc)
    return moment
