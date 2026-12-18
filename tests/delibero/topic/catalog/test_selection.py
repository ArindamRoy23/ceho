"""The target bus id stops at an unfinished message, and the delta is ready session memory."""

from __future__ import annotations

from datetime import datetime, timedelta, timezone

from delibero.topic.catalog.selection import quiet_elapsed, select_delta, target_bus_id
from delibero.topic.types import IngestMark, SessionMemory

_NOW = datetime(2026, 12, 9, 14, 0, tzinfo=timezone.utc)


def test_unfinished_message_blocks_later_finished_ids() -> None:
    marks = [
        IngestMark(100, "done", _NOW),
        IngestMark(102, "accepted", None),
        IngestMark(104, "done", _NOW),
        IngestMark(105, "done", _NOW),
    ]

    assert target_bus_id(marks) == 100


def test_target_is_the_latest_done_id_when_nothing_is_unfinished() -> None:
    marks = [
        IngestMark(102, "done", _NOW),
        IngestMark(104, "done", _NOW),
        IngestMark(105, "done", _NOW),
    ]

    assert target_bus_id(marks) == 105


def test_quiet_window_uses_the_latest_finish() -> None:
    marks = [IngestMark(105, "done", _NOW)]

    assert quiet_elapsed(marks, now=_NOW + timedelta(seconds=59), quiet_seconds=60) is False
    assert quiet_elapsed(marks, now=_NOW + timedelta(seconds=60), quiet_seconds=60) is True


def test_delta_keeps_ready_session_memories_above_the_fingerprint() -> None:
    memories = [
        _memory("old", 100),
        _memory("kept", 102),
        _memory("later", 106),
        _memory("user", 103, kind="user"),
        _memory("pending", 103, ready=False),
        _memory("other", 103, project_id="other"),
    ]

    selected = select_delta(
        memories,
        tenant_id="tenant-1",
        project_id="project-1",
        fingerprint=100,
        target=105,
    )

    assert [item.memory_id for item in selected] == ["kept"]


def _memory(
    memory_id: str,
    bus_msg_id: int,
    *,
    kind: str = "session",
    ready: bool = True,
    project_id: str = "project-1",
) -> SessionMemory:
    return SessionMemory(
        memory_id=memory_id,
        session_id="s4",
        speaker_id="7",
        bus_msg_id=bus_msg_id,
        text="text",
        tenant_id="tenant-1",
        project_id=project_id,
        kind=kind,
        ready=ready,
    )
