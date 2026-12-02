"""Write one chunk point for a claimed vectorize step.

The point id is a UUIDv5 of the event id, so a retry overwrites that point.
Named vectors are dense ``text`` and sparse ``bm25``. Audio, when the event
has a media pointer, is a later update of the ``audio`` vector on that same
point. This module does not read object storage while embedding text, and it
does not set ``ready`` or ``latest_bus_msg_id``.
"""

from __future__ import annotations

import json
import uuid
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from datetime import datetime
from typing import Protocol

from sqlalchemy import text
from sqlalchemy.engine import Connection

from ceho.logging import get_logger
from delibero.ingest import claim_step

logger = get_logger(__name__)

_NAMESPACE = uuid.uuid5(uuid.NAMESPACE_URL, "delibero/chunks")
_TURN_EVENTS = frozenset({"transcript.created", "turn.revised"})


class EmbedError(Exception):
    """The text embedding call failed."""


class EncodeError(Exception):
    """The sparse encoding call failed."""


class StoreError(Exception):
    """The point store did not acknowledge the write."""


@dataclass(frozen=True)
class Embedded:
    """One dense vector, or the item error from a batch call."""

    vector: tuple[float, ...] | None
    error: str | None


@dataclass(frozen=True)
class SparseVector:
    """A sparse vector. Indices and values stay paired."""

    indices: tuple[int, ...]
    values: tuple[float, ...]


@dataclass(frozen=True)
class SparseEncoded:
    """One sparse vector, or the item error from a batch call."""

    vector: SparseVector | None
    error: str | None


@dataclass(frozen=True)
class ChunkPoint:
    """One chunk as the point store receives it."""

    point_id: str
    vectors: Mapping[str, Sequence[float] | SparseVector]
    payload: Mapping[str, object]


class TextEmbedder(Protocol):
    """Dense embeddings. One call receives the whole batch."""

    def embed(self, texts: Sequence[str]) -> Sequence[Embedded]:
        """Embed every text. Raise ``EmbedError`` when the call itself fails."""


class SparseEncoder(Protocol):
    """Sparse embeddings. One call receives the whole batch."""

    def encode(self, texts: Sequence[str]) -> Sequence[SparseEncoded]:
        """Encode every text. Raise ``EncodeError`` when the call itself fails."""


class AudioEmbedder(Protocol):
    """Dense embedding of one audio span."""

    def embed(self, audio: bytes) -> Sequence[float]:
        """Embed the bytes read for one media pointer."""


class MediaReader(Protocol):
    """Read one hot media object by the pointer on the event.

    The pointer is the hot row id and the offsets. It is not a bucket path.
    """

    def read_media(
        self,
        *,
        media_object_id: str,
        start_offset_ms: int,
        end_offset_ms: int,
    ) -> bytes:
        """Return the bytes, or raise when the read fails."""


class ChunkStore(Protocol):
    """Acknowledged writes against the ``chunks`` collection.

    ``upsert`` stores ``text`` and ``bm25``. ``update_vector`` changes one
    named vector and leaves the others, and the payload, in place. A write
    that raises was not acknowledged and is not a stored point.
    """

    def upsert(self, point: ChunkPoint) -> None:
        """Store the point and wait for acknowledgement."""

    def update_vector(self, *, point_id: str, name: str, vector: Sequence[float]) -> None:
        """Set one named vector on an existing point."""


@dataclass(frozen=True)
class TextClients:
    """The text path. It has no object-storage client and no storage secret."""

    embedder: TextEmbedder
    sparse: SparseEncoder
    model_id: str
    prompt_version: str


@dataclass(frozen=True)
class AudioClients:
    """The audio path. It is the only caller of object storage."""

    embedder: AudioEmbedder
    media: MediaReader


@dataclass(frozen=True)
class _Item:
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


def chunk_point_id(event_id: str) -> str:
    """Return the UUIDv5 point id for one event id."""
    return str(uuid.uuid5(_NAMESPACE, event_id))


def named_vector_map(
    *,
    text: Sequence[float],
    bm25: SparseVector,
    audio: Sequence[float] | None = None,
) -> dict[str, list[float] | SparseVector]:
    """Name each vector. Dense vectors are never concatenated."""
    mapped: dict[str, list[float] | SparseVector] = {
        "text": [float(item) for item in text],
        "bm25": bm25,
    }
    if audio is not None:
        mapped["audio"] = [float(item) for item in audio]
    return mapped


def vectorize(
    connection: Connection,
    messages: Sequence[Mapping[str, object]],
    *,
    text: TextClients,
    store: ChunkStore,
    audio: AudioClients | None = None,
) -> None:
    """Embed the claimed turns and upsert one chunk point for each.

    A failed item is retried once, on its own. Items that succeeded stay
    stored. Audio is attempted after the text point is acknowledged and the
    step is ``done``. An audio failure records ``audio_error`` and leaves
    the step done.
    """
    prepared: list[_Item] = []
    for message in messages:
        item = _claim_item(connection, message, text)
        if item is not None:
            prepared.append(item)
    if not prepared:
        return
    logger.info("vectorize started", batch_size=len(prepared))
    embedded = _embed_quotes(connection, text.embedder, prepared)
    encoded = _encode_quotes(connection, text.sparse, embedded)
    for item, dense, sparse in encoded:
        if _store_text(connection, store, text, item, dense, sparse):
            _attach_audio(connection, store, audio, item)


def _claim_item(
    connection: Connection,
    message: Mapping[str, object],
    text: TextClients,
) -> _Item | None:
    run_id = message.get("bus_msg_id")
    if isinstance(run_id, bool) or not isinstance(run_id, int):
        return None
    claimed = claim_step(connection, run_id=run_id, step="vectorize")
    if claimed is None:
        return None
    item = _prepare(connection, message)
    if isinstance(item, str):
        logger.error("vectorize failed", bus_msg_id=run_id, error=item)
        _fail(connection, run_id, item, _validation_metadata(text))
        return None
    logger.debug(
        "item accepted",
        event_id=item.event_id,
        bus_msg_id=item.run_id,
        session_id=item.session_id,
        turn_id=item.turn_id,
        byte_count=len(item.quote.encode()),
    )
    return item


def _embed_quotes(
    connection: Connection,
    embedder: TextEmbedder,
    items: Sequence[_Item],
) -> list[tuple[_Item, tuple[float, ...]]]:
    try:
        results = list(embedder.embed([item.quote for item in items]))
    except EmbedError:
        return _retry_embeds(connection, embedder, items)
    if len(results) != len(items):
        return _retry_embeds(connection, embedder, items)
    embedded: list[tuple[_Item, tuple[float, ...]]] = []
    for item, result in zip(items, results, strict=True):
        if result.error or result.vector is None:
            retried = _retry_embed(connection, embedder, item)
            if retried is not None:
                embedded.append(retried)
            continue
        embedded.append((item, result.vector))
    return embedded


def _retry_embeds(
    connection: Connection,
    embedder: TextEmbedder,
    items: Sequence[_Item],
) -> list[tuple[_Item, tuple[float, ...]]]:
    embedded: list[tuple[_Item, tuple[float, ...]]] = []
    for item in items:
        retried = _retry_embed(connection, embedder, item)
        if retried is not None:
            embedded.append(retried)
    return embedded


def _retry_embed(
    connection: Connection,
    embedder: TextEmbedder,
    item: _Item,
) -> tuple[_Item, tuple[float, ...]] | None:
    _warn_retry(item, "embedding failed")
    try:
        results = list(embedder.embed([item.quote]))
    except EmbedError:
        logger.exception(
            "vectorize failed",
            event_id=item.event_id,
            bus_msg_id=item.run_id,
            session_id=item.session_id,
            turn_id=item.turn_id,
            error="embedding failed",
        )
        _fail(connection, item.run_id, "embedding failed", None)
        return None
    if len(results) != 1 or results[0].error or results[0].vector is None:
        _error(item, "embedding failed")
        _fail(connection, item.run_id, "embedding failed", None)
        return None
    return item, results[0].vector


def _encode_quotes(
    connection: Connection,
    encoder: SparseEncoder,
    embedded: Sequence[tuple[_Item, tuple[float, ...]]],
) -> list[tuple[_Item, tuple[float, ...], SparseVector]]:
    if not embedded:
        return []
    try:
        results = list(encoder.encode([item.quote for item, _vector in embedded]))
    except EncodeError:
        return _retry_encodes(connection, encoder, embedded)
    if len(results) != len(embedded):
        return _retry_encodes(connection, encoder, embedded)
    encoded: list[tuple[_Item, tuple[float, ...], SparseVector]] = []
    for (item, dense), result in zip(embedded, results, strict=True):
        if result.error or result.vector is None:
            retried = _retry_encode(connection, encoder, item, dense)
            if retried is not None:
                encoded.append(retried)
            continue
        encoded.append((item, dense, result.vector))
    return encoded


def _retry_encodes(
    connection: Connection,
    encoder: SparseEncoder,
    embedded: Sequence[tuple[_Item, tuple[float, ...]]],
) -> list[tuple[_Item, tuple[float, ...], SparseVector]]:
    encoded: list[tuple[_Item, tuple[float, ...], SparseVector]] = []
    for item, dense in embedded:
        retried = _retry_encode(connection, encoder, item, dense)
        if retried is not None:
            encoded.append(retried)
    return encoded


def _retry_encode(
    connection: Connection,
    encoder: SparseEncoder,
    item: _Item,
    dense: tuple[float, ...],
) -> tuple[_Item, tuple[float, ...], SparseVector] | None:
    _warn_retry(item, "sparse encoding failed")
    try:
        results = list(encoder.encode([item.quote]))
    except EncodeError:
        logger.exception(
            "vectorize failed",
            event_id=item.event_id,
            bus_msg_id=item.run_id,
            session_id=item.session_id,
            turn_id=item.turn_id,
            error="sparse encoding failed",
        )
        _fail(connection, item.run_id, "sparse encoding failed", None)
        return None
    if len(results) != 1 or results[0].error or results[0].vector is None:
        _error(item, "sparse encoding failed")
        _fail(connection, item.run_id, "sparse encoding failed", None)
        return None
    return item, dense, results[0].vector


def _store_text(
    connection: Connection,
    store: ChunkStore,
    clients: TextClients,
    item: _Item,
    dense: tuple[float, ...],
    sparse: SparseVector,
) -> bool:
    metadata = _passed_metadata(clients)
    point = ChunkPoint(
        point_id=chunk_point_id(item.event_id),
        vectors=named_vector_map(text=dense, bm25=sparse),
        payload=_payload(item, metadata),
    )
    try:
        _upsert_text(store, point)
    except StoreError:
        logger.exception(
            "vectorize failed",
            event_id=item.event_id,
            bus_msg_id=item.run_id,
            session_id=item.session_id,
            turn_id=item.turn_id,
            error="point was not acknowledged",
        )
        _fail(connection, item.run_id, "point was not acknowledged", None)
        return False
    _mark_done(connection, item.run_id, metadata)
    logger.info(
        "point stored",
        event_id=item.event_id,
        bus_msg_id=item.run_id,
        session_id=item.session_id,
        turn_id=item.turn_id,
        byte_count=len(item.quote.encode()),
    )
    logger.info(
        "step done",
        event_id=item.event_id,
        bus_msg_id=item.run_id,
        session_id=item.session_id,
        turn_id=item.turn_id,
    )
    return True


def _upsert_text(store: ChunkStore, point: ChunkPoint) -> None:
    names = set(point.vectors)
    if "text" not in names or "bm25" not in names or names <= {"audio"}:
        raise StoreError("refusing a point that is not a text and bm25 upsert")
    store.upsert(point)


def _attach_audio(
    connection: Connection,
    store: ChunkStore,
    audio: AudioClients | None,
    item: _Item,
) -> None:
    if item.media_object_id is None:
        return
    if audio is None or item.media_start_offset_ms is None or item.media_end_offset_ms is None:
        _record_audio(connection, item, "audio read failed", 0)
        return
    try:
        blob = audio.media.read_media(
            media_object_id=item.media_object_id,
            start_offset_ms=item.media_start_offset_ms,
            end_offset_ms=item.media_end_offset_ms,
        )
    except TimeoutError:
        _record_audio(connection, item, "audio read timed out", 0)
        return
    except Exception:
        _record_audio(connection, item, "audio read failed", 0)
        return
    if not blob:
        _record_audio(connection, item, "audio is empty", 0)
        return
    try:
        vector = tuple(float(value) for value in audio.embedder.embed(blob))
    except Exception:
        _record_audio(connection, item, "audio embedding failed", len(blob))
        return
    if not vector:
        _record_audio(connection, item, "audio embedding failed", len(blob))
        return
    try:
        store.update_vector(point_id=chunk_point_id(item.event_id), name="audio", vector=vector)
    except StoreError:
        _record_audio(connection, item, "audio was not acknowledged", len(blob))


def _prepare(connection: Connection, message: Mapping[str, object]) -> _Item | str:
    run_id = message.get("bus_msg_id")
    if isinstance(run_id, bool) or not isinstance(run_id, int):
        return "bus_msg_id is invalid"
    row = _run(connection, run_id)
    if row is None:
        return "run is missing"
    event_type = message.get("event_type")
    if not isinstance(event_type, str) or event_type.strip() not in _TURN_EVENTS:
        return "event type is not vectorized"
    if _identifier(message.get("tenant_id")) != row["tenant_id"]:
        return "tenant does not match the run"
    if _identifier(message.get("project_id")) != row["project_id"]:
        return "project does not match the run"
    if _identifier(message.get("event_id")) != row["event_id"]:
        return "event does not match the run"
    payload = message.get("payload")
    if not isinstance(payload, Mapping):
        return "payload is invalid"
    turn = _turn(message, payload)
    if isinstance(turn, str):
        return turn
    return _Item(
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
    session_id = _identifier(message.get("session_id")) or _identifier(payload.get("session_id"))
    turn_id = _named_id(payload, message, "turn_id")
    if session_id is None or turn_id is None:
        return "turn is required"
    speaker = _speaker(payload.get("speaker"))
    if speaker is None:
        return "speaker is required"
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
    start = payload.get("start")
    end = payload.get("end")
    if start is None:
        return "start is required"
    if end is None:
        return "end is required"
    if _ended_before(start, end):
        return "end is before start"
    started = _time_text(start)
    ended = _time_text(end)
    if started is None or ended is None:
        return "start is invalid"
    return started, ended


def _media(
    payload: Mapping[str, object],
) -> tuple[str | None, int | None, int | None] | str:
    media_id = _identifier(payload.get("media_object_id"))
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


def _payload(item: _Item, metadata: Mapping[str, object]) -> dict[str, object]:
    payload: dict[str, object] = {
        "tenant_id": item.tenant_id,
        "project_id": item.project_id,
        "session_id": item.session_id,
        "speaker_id": item.speaker_id,
        "turns": [{"session_id": item.session_id, "turn_id": item.turn_id}],
        "quote": item.quote,
        "start_at": item.start_at,
        "end_at": item.end_at,
        "event_id": item.event_id,
        "bus_msg_id": item.run_id,
        "ready": False,
    }
    if item.media_object_id is not None:
        payload["media_object_id"] = item.media_object_id
        payload["media_start_offset_ms"] = item.media_start_offset_ms
        payload["media_end_offset_ms"] = item.media_end_offset_ms
    payload.update(metadata)
    return payload


def _passed_metadata(text: TextClients) -> dict[str, object]:
    return {
        "model_id": text.model_id,
        "prompt_version": text.prompt_version,
        "validation_passed": True,
    }


def _validation_metadata(text: TextClients) -> dict[str, object]:
    return {
        "model_id": text.model_id,
        "prompt_version": text.prompt_version,
        "validation_passed": False,
    }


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


def _mark_done(connection: Connection, run_id: int, metadata: Mapping[str, object]) -> None:
    _write(
        connection,
        "UPDATE delibero.ingest_step "
        "SET status = 'done', metadata = CAST(:metadata AS jsonb) "
        "WHERE run_id = :run_id AND step = 'vectorize' AND status = 'pending'",
        {"run_id": run_id, "metadata": json.dumps(metadata)},
    )


def _record_audio(connection: Connection, item: _Item, error: str, byte_count: int) -> None:
    _write(
        connection,
        "UPDATE delibero.ingest_step "
        "SET metadata = metadata || CAST(:extra AS jsonb) "
        "WHERE run_id = :run_id AND step = 'vectorize' AND status = 'done'",
        {"run_id": item.run_id, "extra": json.dumps({"audio_error": error})},
    )
    logger.warning(
        "audio failed",
        event_id=item.event_id,
        bus_msg_id=item.run_id,
        session_id=item.session_id,
        turn_id=item.turn_id,
        error=error,
        byte_count=byte_count,
    )


def _fail(
    connection: Connection,
    run_id: int,
    error: str,
    metadata: Mapping[str, object] | None,
) -> None:
    if metadata is None:
        _write(
            connection,
            "UPDATE delibero.ingest_step "
            "SET status = 'failed', last_error = :error "
            "WHERE run_id = :run_id AND step = 'vectorize' AND status = 'pending'",
            {"run_id": run_id, "error": error},
        )
        return
    _write(
        connection,
        "UPDATE delibero.ingest_step "
        "SET status = 'failed', last_error = :error, metadata = CAST(:metadata AS jsonb) "
        "WHERE run_id = :run_id AND step = 'vectorize' AND status = 'pending'",
        {"run_id": run_id, "error": error, "metadata": json.dumps(metadata)},
    )


def _write(connection: Connection, statement: str, params: Mapping[str, object]) -> None:
    scope = connection.begin_nested() if connection.in_transaction() else connection.begin()
    try:
        connection.execute(text(statement), dict(params))
    except Exception:
        scope.rollback()
        logger.exception("vectorize failed", bus_msg_id=params.get("run_id"))
        raise
    else:
        scope.commit()


def _warn_retry(item: _Item, error: str) -> None:
    logger.warning(
        "item retried",
        event_id=item.event_id,
        bus_msg_id=item.run_id,
        session_id=item.session_id,
        turn_id=item.turn_id,
        error=error,
    )


def _error(item: _Item, error: str) -> None:
    logger.error(
        "vectorize failed",
        event_id=item.event_id,
        bus_msg_id=item.run_id,
        session_id=item.session_id,
        turn_id=item.turn_id,
        error=error,
    )


def _speaker(value: object) -> str | None:
    if isinstance(value, str) and value.strip():
        return value.strip()
    if isinstance(value, int) and not isinstance(value, bool):
        return str(value)
    return None


def _ended_before(start: object, end: object) -> bool:
    started_number = _number(start)
    ended_number = _number(end)
    if started_number is not None and ended_number is not None:
        return ended_number < started_number
    started = _instant(start)
    ended = _instant(end)
    if started is None or ended is None:
        return False
    try:
        return ended < started
    except TypeError:
        return False


def _time_text(value: object) -> str | None:
    if isinstance(value, str) and value.strip():
        return value.strip()
    number = _number(value)
    if number is None:
        return None
    return str(number)


def _number(value: object) -> int | float | None:
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        return None
    return value


def _instant(value: object) -> datetime | None:
    if isinstance(value, datetime):
        return value
    if isinstance(value, str) and value.strip():
        raw = value.strip()
        if raw.endswith("Z"):
            raw = raw[:-1] + "+00:00"
        try:
            return datetime.fromisoformat(raw)
        except ValueError:
            return None
    return None


def _named_id(payload: Mapping[str, object], message: Mapping[str, object], key: str) -> str | None:
    if key in payload:
        return _identifier(payload.get(key))
    return _identifier(message.get(key))


def _identifier(value: object) -> str | None:
    if isinstance(value, bool):
        return None
    if isinstance(value, int):
        return str(value)
    if isinstance(value, str):
        stripped = value.strip()
        return stripped or None
    return None
