"""A failed Qdrant page does not return a partial memory list."""

from __future__ import annotations

from collections.abc import Mapping

import pytest
from delibero.topic.run.memories import MemoryReadError, QdrantMemorySource

_TENANT = "tenant-1"
_PROJECT = "project-1"


def test_second_page_failure_raises_and_discards_the_first_page() -> None:
    points = [_point(f"mem-{index}", bus_msg_id=150) for index in range(128)]
    transport = _Transport(
        [
            _Response(200, True, {"result": {"points": points, "next_page_offset": "next"}}),
            _Response(500, False, {}),
        ]
    )
    with pytest.raises(MemoryReadError, match="memory page failed"):
        QdrantMemorySource(transport).memories_for(
            tenant_id=_TENANT,
            project_id=_PROJECT,
            after_bus_msg_id=100,
            through_bus_msg_id=200,
        )


def test_unparsed_memory_fails_the_pass() -> None:
    transport = _Transport(
        [
            _Response(
                200,
                True,
                {
                    "result": {
                        "points": [
                            _point("mem-1", bus_msg_id=150),
                            {
                                "id": "mem-2",
                                "payload": {
                                    "text": 12,
                                    "session_id": "s4",
                                    "bus_msg_id": 151,
                                    "kind": "session",
                                },
                            },
                        ],
                        "next_page_offset": None,
                    }
                },
            )
        ]
    )
    with pytest.raises(MemoryReadError, match="memory is invalid"):
        QdrantMemorySource(transport).memories_for(
            tenant_id=_TENANT,
            project_id=_PROJECT,
            after_bus_msg_id=100,
            through_bus_msg_id=200,
        )


def test_memory_scroll_requests_only_the_open_bus_range() -> None:
    transport = _Transport(
        [
            _Response(
                200,
                True,
                {"result": {"points": [_point("mem-1", bus_msg_id=150)], "next_page_offset": None}},
            )
        ]
    )
    memories = QdrantMemorySource(transport).memories_for(
        tenant_id=_TENANT,
        project_id=_PROJECT,
        after_bus_msg_id=100,
        through_bus_msg_id=200,
    )
    assert [memory.memory_id for memory in memories] == ["mem-1"]
    assert transport.calls[0][1].endswith("/collections/memories/points/scroll")
    window = _must(transport.calls[0][2], "bus_msg_id")
    assert window == {"key": "bus_msg_id", "range": {"gt": 100, "lte": 200}}
    assert all("chunks" not in path for _, path, _body in transport.calls)


def test_speakers_are_read_only_for_memories_that_lack_one() -> None:
    transport = _Transport(
        [
            _Response(
                200,
                True,
                {
                    "result": {
                        "points": [_point("mem-1", bus_msg_id=150, speaker="", chunk_id="chunk-1")],
                        "next_page_offset": None,
                    }
                },
            ),
            _Response(
                200,
                True,
                {"result": [{"id": "chunk-1", "payload": {"speaker_id": "7"}}]},
            ),
        ]
    )
    memories = QdrantMemorySource(transport).memories_for(
        tenant_id=_TENANT,
        project_id=_PROJECT,
        after_bus_msg_id=None,
        through_bus_msg_id=200,
    )
    assert memories[0].speaker_id == "7"
    method, path, body = transport.calls[1]
    assert method == "POST"
    assert path.endswith("/collections/chunks/points")
    assert "scroll" not in path
    assert body["ids"] == ["chunk-1"]


class _Response:
    def __init__(self, status_code: int, acknowledged: bool, body: Mapping[str, object]) -> None:
        self.status_code = status_code
        self.acknowledged = acknowledged
        self.body = body


class _Transport:
    def __init__(self, responses: list[_Response]) -> None:
        self._responses = responses
        self.calls: list[tuple[str, str, Mapping[str, object]]] = []

    def request(self, method: str, path: str, body: Mapping[str, object]) -> _Response:
        self.calls.append((method, path, body))
        return self._responses.pop(0)


def _point(
    memory_id: str,
    *,
    bus_msg_id: int,
    speaker: str = "7",
    chunk_id: str = "chunk-1",
) -> dict[str, object]:
    return {
        "id": memory_id,
        "payload": {
            "text": "agreed",
            "session_id": "s4",
            "bus_msg_id": bus_msg_id,
            "speaker_id": speaker,
            "chunk_id": chunk_id,
            "kind": "session",
            "ready": True,
        },
    }


def _must(body: Mapping[str, object], key: str) -> object:
    point_filter = body["filter"]
    assert isinstance(point_filter, dict)
    must = point_filter["must"]
    assert isinstance(must, list)
    for item in must:
        assert isinstance(item, dict)
        if item.get("key") == key:
            return item
    raise AssertionError(key)
