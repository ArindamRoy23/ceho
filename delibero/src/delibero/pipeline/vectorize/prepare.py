"""Turn one bus message into the item vectorize stores.

The checks cover the turn, the span, the speaker, and the media pointer.
A failure is an error string. This module does not embed text and does not
write a point.
"""

from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass

from sqlalchemy import text
from sqlalchemy.engine import Connection

from delibero.logging import get_logger
from delibero.utils.values import identifier, instant, named_id, number, time_text

logger = get_logger(__name__)

_TURN_EVENTS = frozenset({"transcript.created", "turn.revised"})


@dataclass(frozen=True)
class Item:
    """One turn that passed the vectorize checks."""

    run_id: int
    event_id: str
    tenant_id: str
    project_id: str
    session_id: str
    turn_id: str
    speaker_id: str
    quote: str
    start_at: str
    end_at: str
    media_object_id: str | None
    media_start_offset_ms: int | None
    media_end_offset_ms: int | None


def prepare(connection: Connection, message: Mapping[str, object]) -> Item | str:
    """Return the item to embed, or an error string when the message cannot be stored."""
    run_id = message.get("bus_msg_id")
    if isinstance(run_id, bool) or not isinstance(run_id, int):
        return "bus_msg_id is invalid"
    row = _run(connection, run_id)
    if row is None:
        return "run is missing"
    event_type = message.get("event_type")
    if not isinstance(event_type, str) or event_type.strip() not in _TURN_EVENTS:
        return "event type is not vectorized"
    if identifier(message.get("tenant_id")) != row["tenant_id"]:
        return "tenant does not match the run"
    if identifier(message.get("project_id")) != row["project_id"]:
        return "project does not match the run"
    if identifier(message.get("event_id")) != row["event_id"]:
        return "event does not match the run"
    payload = message.get("payload")
    if not isinstance(payload, Mapping):
        return "payload is invalid"
    turn = _turn(message, payload)
    if isinstance(turn, str):
        return turn
    return Item(
        run_id=run_id,
        event_id=str(row["event_id"]),
        tenant_id=str(row["tenant_id"]),
        project_id=str(row["project_id"]),
        session_id=turn[0],
        turn_id=turn[1],
        speaker_id=turn[2],
        quote=turn[3],
        start_at=turn[4],
        end_at=turn[5],
        media_object_id=turn[6],
        media_start_offset_ms=turn[7],
        media_end_offset_ms=turn[8],
    )


def _turn(
    message: Mapping[str, object],
    payload: Mapping[str, object],
) -> tuple[str, str, str, str, str, str, str | None, int | None, int | None] | str:
    session_id = identifier(message.get("session_id")) or identifier(payload.get("session_id"))
    turn_id = named_id(payload, message, "turn_index")
    if session_id is None or turn_id is None:
        return "turn_index is required"
    speaker = _speaker(payload.get("session_speaker_id"))
    if speaker is None:
        return "session_speaker_id is required"
    quote = payload.get("text")
    if not isinstance(quote, str) or not quote.strip():
        return "quote is empty"
    span = _span(payload)
    if isinstance(span, str):
        return span
    media = _media(payload)
    if isinstance(media, str):
        return media
    return (session_id, turn_id, speaker, quote, span[0], span[1], media[0], media[1], media[2])


def _span(payload: Mapping[str, object]) -> tuple[str, str] | str:
    start = payload.get("start_at")
    end = payload.get("end_at")
    if start is None:
        return "start_at is required"
    if end is None:
        return "end_at is required"
    if _ended_before(start, end):
        return "end_at is before start_at"
    started = time_text(start)
    ended = time_text(end)
    if started is None or ended is None:
        return "start_at is invalid"
    return started, ended


def _media(
    payload: Mapping[str, object],
) -> tuple[str | None, int | None, int | None] | str:
    media_id = identifier(payload.get("media_object_id"))
    start = payload.get("media_start_offset_ms")
    end = payload.get("media_end_offset_ms")
    if media_id is None:
        if start is not None or end is not None:
            return "media_object_id is required"
        return None, None, None
    if isinstance(start, bool) or not isinstance(start, int):
        return "media offset is required"
    if isinstance(end, bool) or not isinstance(end, int):
        return "media offset is required"
    if start < 0 or end < 0 or end < start:
        return "media offset is invalid"
    return media_id, start, end


def _speaker(value: object) -> str | None:
    if isinstance(value, str) and value.strip():
        return value.strip()
    if isinstance(value, int) and not isinstance(value, bool):
        return str(value)
    return None


def _ended_before(start: object, end: object) -> bool:
    started_number = number(start)
    ended_number = number(end)
    if started_number is not None and ended_number is not None:
        return ended_number < started_number
    started = instant(start)
    ended = instant(end)
    if started is None or ended is None:
        return False
    try:
        return ended < started
    except TypeError:
        return False


def _run(connection: Connection, run_id: int) -> Mapping[str, object] | None:
    scope = None if connection.in_transaction() else connection.begin()
    try:
        row = (
            connection.execute(
                text(
                    "SELECT r.event_id, r.event_type, r.project_id, p.tenant_id "
                    "FROM delibero.ingest_run AS r "
                    "JOIN delibero.project AS p ON p.project_id = r.project_id "
                    "WHERE r.bus_msg_id = :run_id"
                ),
                {"run_id": run_id},
            )
            .mappings()
            .one_or_none()
        )
    except Exception:
        if scope is not None:
            scope.rollback()
        logger.exception("vectorize failed", bus_msg_id=run_id)
        raise
    else:
        if scope is not None:
            scope.commit()
    if row is None:
        return None
    return dict(row)
