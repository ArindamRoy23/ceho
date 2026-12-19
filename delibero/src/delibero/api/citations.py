"""Resolve report session-memory citations through Delibero's Qdrant points."""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from datetime import UTC, datetime
from uuid import UUID

from delibero.api.types import TurnCitation
from delibero.logging import get_logger
from delibero.utils.qdrant.store import (
    COLLECTION,
    MEMORIES_COLLECTION,
    QdrantResponse,
    QdrantTransport,
    StoreError,
)

logger = get_logger(__name__)


class CitationStoreError(Exception):
    """Qdrant could not resolve the requested citation safely."""


def resolve_memories(
    transport: QdrantTransport,
    memory_ids: Sequence[str],
    *,
    tenant_id: str,
    project_id: str,
) -> list[dict[str, object]]:
    """Return citation rows in document order. Unresolved ids stay empty."""
    memories = _retrieve(transport, MEMORIES_COLLECTION, memory_ids)
    result: list[dict[str, object]] = []
    for memory_id in memory_ids:
        result.append(
            _resolve_one(
                transport,
                memory_id,
                memories.get(memory_id),
                tenant_id=tenant_id,
                project_id=project_id,
            )
        )
    return result


def transcript_turns(
    transport: QdrantTransport,
    *,
    tenant_id: str,
    project_id: str,
    session_id: str,
    turn_id: str,
) -> list[TurnCitation]:
    """Resolve one pair only when exactly one ready chunk supports it."""
    matches = _matching_chunks(
        transport,
        tenant_id=tenant_id,
        project_id=project_id,
        session_id=session_id,
        turn_id=turn_id,
    )
    if len(matches) != 1:
        if len(matches) > 1:
            logger.warning(
                "citation is ambiguous",
                project_id=project_id,
                session_id=session_id,
                turn_id=turn_id,
            )
        else:
            logger.debug(
                "citation is empty",
                project_id=project_id,
                session_id=session_id,
                turn_id=turn_id,
            )
        return []
    turn = _turn_from_chunk(matches[0], session_id, turn_id)
    return [] if turn is None else [turn]


def media_for_turn(
    citations: Sequence[Mapping[str, object]],
    turns: Sequence[TurnCitation],
    *,
    session_id: str,
    turn_id: str,
) -> tuple[str, int, int] | None:
    """Return the unique media span for a cited turn, or None."""
    found: list[tuple[str, int, int]] = []
    for turn in turns:
        if turn.session_id != session_id or turn.turn_id != turn_id:
            continue
        if (
            turn.media_object_id is None
            or turn.media_start_offset_ms is None
            or turn.media_end_offset_ms is None
        ):
            continue
        found.append((turn.media_object_id, turn.media_start_offset_ms, turn.media_end_offset_ms))
    if len(found) != 1:
        return None
    _ = citations
    return found[0]


def _resolve_one(
    transport: QdrantTransport,
    memory_id: str,
    row: Mapping[str, object] | None,
    *,
    tenant_id: str,
    project_id: str,
) -> dict[str, object]:
    empty: dict[str, object] = {"id": memory_id, "memory": None, "turns": []}
    payload = _payload(row)
    if not _memory_in_scope(payload, tenant_id, project_id):
        logger.debug("citation is empty", project_id=project_id, memory_id=memory_id)
        return empty
    text = payload.get("text")
    chunk_id = payload.get("chunk_id")
    if not isinstance(text, str) or not text.strip() or not _uuid(chunk_id):
        return empty
    chunks = _retrieve(transport, COLLECTION, [str(chunk_id)])
    chunk_row = chunks.get(str(chunk_id))
    chunk = _payload(chunk_row)
    if chunk_row is None or not _chunk_in_scope(chunk, tenant_id, project_id):
        logger.debug("citation is empty", project_id=project_id, memory_id=memory_id)
        return empty
    pairs = _pairs(chunk)
    turns: list[dict[str, object]] = []
    seen: set[tuple[str, str]] = set()
    for session_id, turn_id in pairs:
        if (session_id, turn_id) in seen:
            continue
        seen.add((session_id, turn_id))
        resolved = transcript_turns(
            transport,
            tenant_id=tenant_id,
            project_id=project_id,
            session_id=session_id,
            turn_id=turn_id,
        )
        if len(resolved) != 1:
            logger.debug("citation is empty", project_id=project_id, memory_id=memory_id)
            return empty
        turns.append(_public_turn(resolved[0]))
    return {"id": memory_id, "memory": text, "turns": turns}


def _matching_chunks(
    transport: QdrantTransport,
    *,
    tenant_id: str,
    project_id: str,
    session_id: str,
    turn_id: str,
) -> list[Mapping[str, object]]:
    response = _request(
        transport,
        "POST",
        f"/collections/{COLLECTION}/points/scroll",
        {
            "filter": {
                "must": [
                    _match("tenant_id", tenant_id),
                    _match("project_id", project_id),
                    _match("ready", True),
                    _match("turns[].session_id", session_id),
                    _match("turns[].turn_id", turn_id),
                ]
            },
            "limit": 2,
            "with_payload": True,
            "with_vector": False,
        },
    )
    rows = _scroll_rows(response)
    return [
        _payload(row)
        for row in rows
        if _chunk_in_scope(_payload(row), tenant_id, project_id)
        and _has_turn(_payload(row), session_id, turn_id)
    ]


def _retrieve(
    transport: QdrantTransport,
    collection: str,
    point_ids: Sequence[str],
) -> dict[str, Mapping[str, object]]:
    found: dict[str, Mapping[str, object]] = {}
    for start in range(0, len(point_ids), 128):
        batch = [item for item in point_ids[start : start + 128] if item]
        if not batch:
            continue
        response = _request(
            transport,
            "POST",
            f"/collections/{collection}/points",
            {"ids": batch, "with_payload": True, "with_vector": False},
        )
        if response.status_code == 404:
            continue
        if response.status_code >= 300 or not response.acknowledged:
            raise CitationStoreError("citation lookup failed")
        body = getattr(response, "body", None)
        result = body.get("result") if isinstance(body, Mapping) else None
        if not isinstance(result, list):
            raise CitationStoreError("citation response is invalid")
        for row in result:
            if not isinstance(row, Mapping) or row.get("id") is None:
                raise CitationStoreError("citation response is invalid")
            found[str(row["id"])] = row
    return found


def _request(
    transport: QdrantTransport,
    method: str,
    path: str,
    body: Mapping[str, object],
) -> QdrantResponse:
    try:
        return transport.request(method, path, body)
    except StoreError as error:
        raise CitationStoreError("citation lookup failed") from error


def _scroll_rows(response: object) -> list[Mapping[str, object]]:
    if getattr(response, "status_code", 500) == 404:
        return []
    if getattr(response, "status_code", 500) >= 300 or not getattr(response, "acknowledged", False):
        raise CitationStoreError("citation lookup failed")
    body = getattr(response, "body", None)
    result = body.get("result") if isinstance(body, Mapping) else None
    rows = result.get("points") if isinstance(result, Mapping) else None
    if not isinstance(rows, list) or not all(isinstance(row, Mapping) for row in rows):
        raise CitationStoreError("citation response is invalid")
    return rows


def _public_turn(turn: TurnCitation) -> dict[str, object]:
    return {
        "session_id": turn.session_id,
        "turn_id": turn.turn_id,
        "speaker_id": turn.speaker_id,
        "quote": turn.quote,
        "start_at": turn.start_at,
        "end_at": turn.end_at,
        "audio_available": turn.audio_available,
    }


def _turn_from_chunk(
    payload: Mapping[str, object], session_id: str, turn_id: str
) -> TurnCitation | None:
    quote = payload.get("quote")
    speaker = payload.get("speaker_id")
    start = _stamp(payload.get("start_at"))
    end = _stamp(payload.get("end_at"))
    if not isinstance(quote, str) or not isinstance(speaker, (str, int)) or not start or not end:
        return None
    media_id = payload.get("media_object_id")
    start_ms = payload.get("media_start_offset_ms")
    end_ms = payload.get("media_end_offset_ms")
    media_object_id: str | None = None
    media_start: int | None = None
    media_end: int | None = None
    if (
        isinstance(media_id, (str, int))
        and not isinstance(media_id, bool)
        and isinstance(start_ms, int)
        and not isinstance(start_ms, bool)
        and isinstance(end_ms, int)
        and not isinstance(end_ms, bool)
    ):
        media_object_id = str(media_id)
        media_start = start_ms
        media_end = end_ms
    return TurnCitation(
        session_id=session_id,
        turn_id=turn_id,
        speaker_id=str(speaker),
        quote=quote,
        start_at=start,
        end_at=end,
        media_object_id=media_object_id,
        media_start_offset_ms=media_start,
        media_end_offset_ms=media_end,
    )


def _pairs(payload: Mapping[str, object]) -> list[tuple[str, str]]:
    turns = payload.get("turns")
    if not isinstance(turns, list):
        return []
    pairs: list[tuple[str, str]] = []
    for turn in turns:
        if not isinstance(turn, Mapping):
            continue
        session = turn.get("session_id")
        identifier = turn.get("turn_id")
        if isinstance(session, str) and isinstance(identifier, (str, int)):
            pairs.append((session, str(identifier)))
    return pairs


def _payload(row: Mapping[str, object] | None) -> Mapping[str, object]:
    payload = row.get("payload") if row is not None else None
    return payload if isinstance(payload, Mapping) else {}


def _memory_in_scope(payload: Mapping[str, object], tenant_id: str, project_id: str) -> bool:
    return (
        payload.get("tenant_id") == tenant_id
        and payload.get("project_id") == project_id
        and payload.get("kind") == "session"
        and payload.get("ready") is True
    )


def _chunk_in_scope(payload: Mapping[str, object], tenant_id: str, project_id: str) -> bool:
    return (
        payload.get("tenant_id") == tenant_id
        and payload.get("project_id") == project_id
        and payload.get("ready") is True
    )


def _uuid(value: object) -> bool:
    if not isinstance(value, str):
        return False
    try:
        return str(UUID(value)) == value
    except ValueError:
        return False


def _has_turn(payload: Mapping[str, object], session_id: str, turn_id: str) -> bool:
    turns = payload.get("turns")
    return isinstance(turns, list) and any(
        isinstance(item, Mapping)
        and item.get("session_id") == session_id
        and str(item.get("turn_id")) == turn_id
        for item in turns
    )


def _match(key: str, value: object) -> dict[str, object]:
    return {"key": key, "match": {"value": value}}


def _stamp(value: object) -> str:
    if isinstance(value, datetime):
        moment = value
    elif isinstance(value, str):
        try:
            moment = datetime.fromisoformat(value.replace("Z", "+00:00"))
        except ValueError:
            return ""
    else:
        return ""
    if moment.tzinfo is None:
        moment = moment.replace(tzinfo=UTC)
    return moment.astimezone(UTC).isoformat(timespec="milliseconds").replace("+00:00", "Z")
