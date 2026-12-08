"""Claim a vectorize step, embed the quote, and upsert the text point.

The point id is a UUIDv5 of the event id, so a retry overwrites that point.
The named dense vector is ``text``. Lexical match is a BM25 full-text index
on the payload ``quote``, which Qdrant maintains, so this module does not
build or store a sparse vector. Audio is a later update. This module does
not read object storage while embedding text, and it does not set ``ready``
or ``latest_bus_msg_id``.
"""

from __future__ import annotations

import json
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from typing import Protocol

from sqlalchemy import text
from sqlalchemy.engine import Connection

from delibero.logging import get_logger
from delibero.pipeline.steps import claim_step
from delibero.pipeline.vectorize.audio import AudioClients, ChunkStore, attach_audio
from delibero.pipeline.vectorize.prepare import Item, prepare
from delibero.utils.embeddings import Embedded, EmbedError
from delibero.utils.qdrant.store import ChunkPoint, StoreError, chunk_point_id

logger = get_logger(__name__)


class TextEmbedder(Protocol):
    """Dense embeddings. One call receives the whole batch."""

    def embed(self, texts: Sequence[str]) -> Sequence[Embedded]:
        """Embed every text. Raise ``EmbedError`` when the call itself fails."""


@dataclass(frozen=True)
class TextClients:
    """The text path. It has no object-storage client and no storage secret."""

    embedder: TextEmbedder
    model_id: str
    prompt_version: str


def named_vector_map(
    *,
    text: Sequence[float],
    audio: Sequence[float] | None = None,
) -> dict[str, list[float]]:
    """Name each dense vector. They are never concatenated."""
    mapped = {"text": [float(item) for item in text]}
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
    prepared: list[Item] = []
    for message in messages:
        item = _claim_item(connection, message, text)
        if item is not None:
            prepared.append(item)
    if not prepared:
        return
    logger.info("vectorize started", batch_size=len(prepared))
    embedded = _embed_quotes(connection, text.embedder, prepared)
    for item, dense in embedded:
        if _store_text(connection, store, text, item, dense):
            attach_audio(connection, store, audio, item)


def _claim_item(
    connection: Connection,
    message: Mapping[str, object],
    text: TextClients,
) -> Item | None:
    run_id = message.get("bus_msg_id")
    if isinstance(run_id, bool) or not isinstance(run_id, int):
        return None
    claimed = claim_step(connection, run_id=run_id, step="vectorize")
    if claimed is None:
        return None
    item = prepare(connection, message)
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
    items: Sequence[Item],
) -> list[tuple[Item, tuple[float, ...]]]:
    try:
        results = list(embedder.embed([item.quote for item in items]))
    except EmbedError:
        return _retry_embeds(connection, embedder, items)
    if len(results) != len(items):
        return _retry_embeds(connection, embedder, items)
    embedded: list[tuple[Item, tuple[float, ...]]] = []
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
    items: Sequence[Item],
) -> list[tuple[Item, tuple[float, ...]]]:
    embedded: list[tuple[Item, tuple[float, ...]]] = []
    for item in items:
        retried = _retry_embed(connection, embedder, item)
        if retried is not None:
            embedded.append(retried)
    return embedded


def _retry_embed(
    connection: Connection,
    embedder: TextEmbedder,
    item: Item,
) -> tuple[Item, tuple[float, ...]] | None:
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


def _store_text(
    connection: Connection,
    store: ChunkStore,
    clients: TextClients,
    item: Item,
    dense: tuple[float, ...],
) -> bool:
    metadata = _passed_metadata(clients)
    point = ChunkPoint(
        point_id=chunk_point_id(item.event_id),
        vectors=named_vector_map(text=dense),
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
    if "text" not in names or "bm25" in names or names <= {"audio"}:
        raise StoreError("refusing a point that is not a text upsert")
    store.upsert(point)


def _payload(item: Item, metadata: Mapping[str, object]) -> dict[str, object]:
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


def _mark_done(connection: Connection, run_id: int, metadata: Mapping[str, object]) -> None:
    _write(
        connection,
        "UPDATE delibero.ingest_step "
        "SET status = 'done', metadata = CAST(:metadata AS jsonb) "
        "WHERE run_id = :run_id AND step = 'vectorize' AND status = 'pending'",
        {"run_id": run_id, "metadata": json.dumps(metadata)},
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


def _warn_retry(item: Item, error: str) -> None:
    logger.warning(
        "item retried",
        event_id=item.event_id,
        bus_msg_id=item.run_id,
        session_id=item.session_id,
        turn_id=item.turn_id,
        error=error,
    )


def _error(item: Item, error: str) -> None:
    logger.error(
        "vectorize failed",
        event_id=item.event_id,
        bus_msg_id=item.run_id,
        session_id=item.session_id,
        turn_id=item.turn_id,
        error=error,
    )
