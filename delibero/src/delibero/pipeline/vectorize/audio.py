"""Attach the audio vector after the text point is stored.

This runs only once the text point is acknowledged and the step is done.
A failure records ``audio_error`` and leaves the step done. This module does
not decide that the step is done.
"""

from __future__ import annotations

import json
from collections.abc import Sequence
from dataclasses import dataclass
from typing import Protocol

from sqlalchemy import text
from sqlalchemy.engine import Connection

from delibero.logging import get_logger
from delibero.pipeline.vectorize.prepare import Item
from delibero.utils.qdrant.store import ChunkPoint, StoreError, chunk_point_id

logger = get_logger(__name__)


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

    ``upsert`` stores ``text``. ``update_vector`` changes one
    named vector and leaves the others, and the payload, in place. A write
    that raises was not acknowledged and is not a stored point.
    """

    def upsert(self, point: ChunkPoint) -> None:
        """Store the point and wait for acknowledgement."""

    def update_vector(self, *, point_id: str, name: str, vector: Sequence[float]) -> None:
        """Set one named vector on an existing point."""


@dataclass(frozen=True)
class AudioClients:
    """The audio path. It is the only caller of object storage."""

    embedder: AudioEmbedder
    media: MediaReader


def attach_audio(
    connection: Connection,
    store: ChunkStore,
    audio: AudioClients | None,
    item: Item,
) -> None:
    """Update the ``audio`` vector, or record ``audio_error`` and leave the step done."""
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


def _record_audio(connection: Connection, item: Item, error: str, byte_count: int) -> None:
    scope = connection.begin_nested() if connection.in_transaction() else connection.begin()
    try:
        connection.execute(
            text(
                "UPDATE delibero.ingest_step "
                "SET metadata = metadata || CAST(:extra AS jsonb) "
                "WHERE run_id = :run_id AND step = 'vectorize' AND status = 'done'"
            ),
            {"run_id": item.run_id, "extra": json.dumps({"audio_error": error})},
        )
    except Exception:
        scope.rollback()
        logger.exception("vectorize failed", bus_msg_id=item.run_id)
        raise
    else:
        scope.commit()
    logger.warning(
        "audio failed",
        event_id=item.event_id,
        bus_msg_id=item.run_id,
        session_id=item.session_id,
        turn_id=item.turn_id,
        error=error,
        byte_count=byte_count,
    )
