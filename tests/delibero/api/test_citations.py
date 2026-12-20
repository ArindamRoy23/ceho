"""Citation resolution from Delibero's own Qdrant points."""

from __future__ import annotations

from collections.abc import Mapping
from datetime import UTC, datetime

from delibero.api.citations import resolve_memories, transcript_turns
from delibero.utils.qdrant.transport import QdrantHttpResponse

NOW = datetime(2026, 12, 18, 9, 0, tzinfo=UTC)
MEMORY = "11111111-1111-5111-8111-111111111111"
CHUNK = "22222222-2222-5222-8222-222222222222"
OTHER = "33333333-3333-5333-8333-333333333333"


class _Qdrant:
    def __init__(
        self,
        memories: Mapping[str, Mapping[str, object]] | None = None,
        chunks: Mapping[str, Mapping[str, object]] | None = None,
    ) -> None:
        self.memories = dict(memories or {})
        self.chunks = dict(chunks or {})
        self.calls: list[tuple[str, str]] = []

    def request(self, method: str, path: str, body: Mapping[str, object]) -> QdrantHttpResponse:
        self.calls.append((method, path))
        if path.endswith("/points/scroll"):
            return QdrantHttpResponse(200, True, "", {"result": {"points": self._scroll(body)}})
        collection = "memories" if "/memories/" in path else "chunks"
        store = self.memories if collection == "memories" else self.chunks
        identifiers = body.get("ids", [])
        keys = identifiers if isinstance(identifiers, list) else []
        rows = [{"id": key, "payload": dict(store[str(key)])} for key in keys if str(key) in store]
        return QdrantHttpResponse(200, True, "", {"result": rows})

    def _scroll(self, body: Mapping[str, object]) -> list[dict[str, object]]:
        wanted = _filter_values(body.get("filter"))
        matched: list[dict[str, object]] = []
        for point_id, payload in self.chunks.items():
            if not _matches(payload, wanted):
                continue
            matched.append({"id": point_id, "payload": dict(payload)})
        return matched


def _filter_values(raw: object) -> dict[str, object]:
    values: dict[str, object] = {}
    if not isinstance(raw, Mapping):
        return values
    must = raw.get("must")
    if not isinstance(must, list):
        return values
    for item in must:
        if isinstance(item, Mapping) and isinstance(item.get("key"), str):
            match = item.get("match")
            if isinstance(match, Mapping):
                values[str(item["key"])] = match.get("value")
    return values


def _matches(payload: Mapping[str, object], wanted: Mapping[str, object]) -> bool:
    for key, value in wanted.items():
        if key == "turns[].session_id":
            turns = payload.get("turns")
            if not isinstance(turns, list) or not any(
                isinstance(turn, Mapping) and turn.get("session_id") == value for turn in turns
            ):
                return False
            continue
        if key == "turns[].turn_id":
            turns = payload.get("turns")
            if not isinstance(turns, list) or not any(
                isinstance(turn, Mapping) and str(turn.get("turn_id")) == str(value)
                for turn in turns
            ):
                return False
            continue
        if payload.get(key) != value:
            return False
    return True


def _memory(**overrides: object) -> dict[str, object]:
    payload: dict[str, object] = {
        "tenant_id": "1",
        "project_id": "10",
        "kind": "session",
        "ready": True,
        "text": "A garden proposal",
        "chunk_id": CHUNK,
        "turns": [{"session_id": "3", "turn_id": "4"}],
    }
    payload.update(overrides)
    return payload


def _chunk(**overrides: object) -> dict[str, object]:
    payload: dict[str, object] = {
        "tenant_id": "1",
        "project_id": "10",
        "session_id": "3",
        "speaker_id": "22",
        "turns": [{"session_id": "3", "turn_id": "4"}],
        "quote": "We planted native herbs.",
        "start_at": NOW.isoformat(),
        "end_at": NOW.isoformat(),
        "media_object_id": "8",
        "media_start_offset_ms": 100,
        "media_end_offset_ms": 900,
        "ready": True,
    }
    payload.update(overrides)
    return payload


def test_ready_session_memory_returns_text_and_supporting_turns() -> None:
    store = _Qdrant({MEMORY: _memory()}, {CHUNK: _chunk()})

    rows = resolve_memories(store, [MEMORY], tenant_id="1", project_id="10")

    assert rows == [
        {
            "id": MEMORY,
            "memory": "A garden proposal",
            "turns": [
                {
                    "session_id": "3",
                    "turn_id": "4",
                    "speaker_id": "22",
                    "quote": "We planted native herbs.",
                    "start_at": "2026-12-18T09:00:00.000Z",
                    "end_at": "2026-12-18T09:00:00.000Z",
                    "audio_available": True,
                }
            ],
        }
    ]


def test_unresolved_memory_keeps_its_id_with_empty_support() -> None:
    store = _Qdrant({}, {})

    rows = resolve_memories(store, [MEMORY], tenant_id="1", project_id="10")

    assert rows == [{"id": MEMORY, "memory": None, "turns": []}]


def test_user_memory_and_cross_project_memory_are_not_support() -> None:
    store = _Qdrant(
        {
            MEMORY: _memory(kind="user"),
            OTHER: _memory(project_id="11"),
        },
        {CHUNK: _chunk()},
    )

    rows = resolve_memories(store, [MEMORY, OTHER], tenant_id="1", project_id="10")

    assert rows == [
        {"id": MEMORY, "memory": None, "turns": []},
        {"id": OTHER, "memory": None, "turns": []},
    ]


def test_missing_chunk_withholds_memory_text() -> None:
    store = _Qdrant({MEMORY: _memory()}, {})

    rows = resolve_memories(store, [MEMORY], tenant_id="1", project_id="10")

    assert rows == [{"id": MEMORY, "memory": None, "turns": []}]


def test_not_ready_chunk_is_not_support() -> None:
    store = _Qdrant({MEMORY: _memory()}, {CHUNK: _chunk(ready=False)})

    rows = resolve_memories(store, [MEMORY], tenant_id="1", project_id="10")

    assert rows == [{"id": MEMORY, "memory": None, "turns": []}]


def test_ambiguous_turn_pair_returns_empty_support() -> None:
    store = _Qdrant(
        {MEMORY: _memory()},
        {CHUNK: _chunk(), OTHER: _chunk()},
    )

    rows = resolve_memories(store, [MEMORY], tenant_id="1", project_id="10")

    assert rows[0]["memory"] is None
    assert rows[0]["turns"] == []


def test_transcript_lookup_returns_the_ready_chunk_quote() -> None:
    store = _Qdrant(chunks={CHUNK: _chunk()})

    turns = transcript_turns(store, tenant_id="1", project_id="10", session_id="3", turn_id="4")

    assert len(turns) == 1
    assert turns[0].quote == "We planted native herbs."
    assert turns[0].media_object_id == "8"


def test_transcript_lookup_in_another_project_is_empty() -> None:
    store = _Qdrant(chunks={CHUNK: _chunk()})

    turns = transcript_turns(store, tenant_id="1", project_id="11", session_id="3", turn_id="4")

    assert turns == []


def test_missing_media_pointer_leaves_audio_unavailable() -> None:
    store = _Qdrant(
        {MEMORY: _memory()},
        {CHUNK: _chunk(media_object_id=None, media_start_offset_ms=None, media_end_offset_ms=None)},
    )

    rows = resolve_memories(store, [MEMORY], tenant_id="1", project_id="10")

    turns = rows[0]["turns"]
    assert isinstance(turns, list)
    assert turns[0]["audio_available"] is False
    assert turns[0]["quote"] == "We planted native herbs."
