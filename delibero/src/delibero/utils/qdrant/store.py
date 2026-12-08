"""Request bodies and point types for the ``chunks`` and ``memories`` collections.

Both collections store named dense vectors and delegate BM25 lexical indexing
to Qdrant's full-text payload index (``quote`` on ``chunks``, ``text`` on
``memories``). Every write waits for acknowledgement. The lexical index is
Qdrant's; this process does not compute or store a sparse vector.

The HTTP call lives in ``delibero.utils.qdrant.transport``. This module does
not import it.
"""

from __future__ import annotations

import uuid
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from typing import Protocol

from delibero.logging import get_logger

logger = get_logger(__name__)

COLLECTION = "chunks"
MEMORIES_COLLECTION = "memories"
QUOTE_FIELD = "quote"
MEMORY_TEXT_FIELD = "text"
_CHUNK_NAMESPACE = uuid.uuid5(uuid.NAMESPACE_URL, "delibero/chunks")
_MEMORY_NAMESPACE = uuid.uuid5(uuid.NAMESPACE_URL, "delibero/memories")


class StoreError(Exception):
    """The point store did not acknowledge the write."""


@dataclass(frozen=True)
class ChunkPoint:
    """One chunk as the point store receives it."""

    point_id: str
    vectors: Mapping[str, Sequence[float]]
    payload: Mapping[str, object]


@dataclass(frozen=True)
class MemoryPoint:
    """One point for the ``memories`` collection.

    Named dense ``text`` vector only; BM25 is Qdrant's full-text payload index
    on ``text``. No ``audio`` vector exists.
    """

    point_id: str
    dense_text: tuple[float, ...]
    payload: Mapping[str, object]


def chunk_point_id(event_id: str) -> str:
    """Return the UUIDv5 point id for one event id."""
    return str(uuid.uuid5(_CHUNK_NAMESPACE, event_id))


def memory_point_id(*, event_id: str, kind: str, speaker_id: str | None) -> str:
    """Return the deterministic UUIDv5 for one memory point."""
    return str(uuid.uuid5(_MEMORY_NAMESPACE, f"{event_id}:{kind}:{speaker_id or ''}"))


class QdrantResponse(Protocol):
    """The acknowledgement the transport returns."""

    @property
    def status_code(self) -> int:
        """HTTP status. Read-only so a frozen response can satisfy this."""

    @property
    def acknowledged(self) -> bool:
        """Whether Qdrant accepted the write."""


class QdrantTransport(Protocol):
    """One HTTP call. The client that holds credentials stays behind this."""

    def request(self, method: str, path: str, body: Mapping[str, object]) -> QdrantResponse:
        """Send one request and return its acknowledgement."""


class QdrantChunkStore:
    """Upsert the text point, then update audio without replacing it."""

    def __init__(self, transport: QdrantTransport, *, collection: str = COLLECTION) -> None:
        self._transport = transport
        self._collection = collection

    def ensure_quote_index(self) -> None:
        """Create the BM25 full-text index on ``quote`` and wait for it."""
        response = self._transport.request(
            "PUT",
            quote_index_path(self._collection),
            quote_index_body(),
        )
        _require_ack(response)

    def upsert(self, point: ChunkPoint) -> None:
        """Store one text point and wait until Qdrant acknowledges it."""
        response = self._transport.request("PUT", upsert_path(self._collection), upsert_body(point))
        _require_ack(response)

    def update_vector(self, *, point_id: str, name: str, vector: Sequence[float]) -> None:
        """Set one named vector. The body has no payload and no other vector."""
        response = self._transport.request(
            "PUT",
            update_vectors_path(self._collection),
            update_vector_body(point_id=point_id, name=name, vector=vector),
        )
        _require_ack(response)


def chunks_collection_spec(*, text_size: int, audio_size: int) -> dict[str, object]:
    """Named dense vectors for ``chunks``. BM25 is a payload index, not a vector."""
    return {
        "vectors": {
            "text": {"size": text_size, "distance": "Cosine"},
            "audio": {"size": audio_size, "distance": "Cosine"},
        },
    }


def quote_index_path(collection: str = COLLECTION) -> str:
    """The payload-index path. The create waits for acknowledgement."""
    return f"/collections/{collection}/index?wait=true"


def quote_index_body() -> dict[str, object]:
    """BM25 scoring on the quote already stored in the payload."""
    return {
        "field_name": QUOTE_FIELD,
        "field_schema": {"type": "text", "scoring": {"type": "bm25"}},
    }


def upsert_path(collection: str = COLLECTION) -> str:
    """The full-point path. The write waits for acknowledgement."""
    return f"/collections/{collection}/points?wait=true"


def update_vectors_path(collection: str = COLLECTION) -> str:
    """The named-vector path. It is not a full-point upsert."""
    return f"/collections/{collection}/points/vectors?wait=true"


def upsert_body(point: ChunkPoint) -> dict[str, object]:
    """One point with named dense vectors and the chunk payload."""
    return {
        "points": [
            {
                "id": point.point_id,
                "vector": {
                    name: [float(item) for item in vector] for name, vector in point.vectors.items()
                },
                "payload": dict(point.payload),
            }
        ]
    }


def update_vector_body(
    *,
    point_id: str,
    name: str,
    vector: Sequence[float],
) -> dict[str, object]:
    """One named vector. Payload and the other vectors are absent."""
    return {"points": [{"id": point_id, "vector": {name: [float(item) for item in vector]}}]}


def _require_ack(response: QdrantResponse) -> None:
    if response.status_code >= 300 or not response.acknowledged:
        raise StoreError("point was not acknowledged")


class QdrantMemoryStore:
    """Upsert memory points with dense ``text`` vector and BM25 index on ``text``."""

    def __init__(
        self,
        transport: QdrantTransport,
        *,
        collection: str = MEMORIES_COLLECTION,
    ) -> None:
        self._transport = transport
        self._collection = collection

    def ensure_text_index(self) -> None:
        """Create the BM25 full-text index on ``text`` and wait for it."""
        response = self._transport.request(
            "PUT",
            memory_text_index_path(self._collection),
            memory_text_index_body(),
        )
        _require_ack(response)

    def upsert(self, point: MemoryPoint) -> None:
        """Store one memory point and wait until Qdrant acknowledges it."""
        response = self._transport.request(
            "PUT",
            memories_upsert_path(self._collection),
            memories_upsert_body(point),
        )
        _require_ack(response)


def memories_collection_spec(*, text_size: int) -> dict[str, object]:
    """Named dense ``text`` vector for ``memories``. BM25 is a payload index, not a vector."""
    return {
        "vectors": {
            "text": {"size": text_size, "distance": "Cosine"},
        },
    }


def memory_text_index_path(collection: str = MEMORIES_COLLECTION) -> str:
    """The payload-index path for memories. The create waits for acknowledgement."""
    return f"/collections/{collection}/index?wait=true"


def memory_text_index_body() -> dict[str, object]:
    """BM25 scoring on the memory text already stored in the payload."""
    return {
        "field_name": MEMORY_TEXT_FIELD,
        "field_schema": {"type": "text", "scoring": {"type": "bm25"}},
    }


def memories_upsert_path(collection: str = MEMORIES_COLLECTION) -> str:
    """The full-point path for memories. The write waits for acknowledgement."""
    return f"/collections/{collection}/points?wait=true"


def memories_upsert_body(point: MemoryPoint) -> dict[str, object]:
    """One memory point with dense ``text`` vector only. BM25 is a payload index."""
    return {
        "points": [
            {
                "id": point.point_id,
                "vector": {
                    "text": [float(value) for value in point.dense_text],
                },
                "payload": dict(point.payload),
            }
        ]
    }


class QdrantFinalizeStore:
    """Apply ``ready=True`` updates and terminal-failure deletes by ``event_id``."""

    def __init__(
        self,
        transport: QdrantTransport,
        *,
        chunks_collection: str = COLLECTION,
        memories_collection: str = MEMORIES_COLLECTION,
    ) -> None:
        self._transport = transport
        self._collections = (chunks_collection, memories_collection)

    def set_ready(self, *, event_id: str) -> None:
        """Flip ``ready=True`` for points with this ``event_id`` and wait for ack."""
        point_filter = event_id_filter(event_id)
        for collection in self._collections:
            response = self._transport.request(
                "POST",
                set_payload_path(collection),
                {"payload": {"ready": True}, "filter": point_filter},
            )
            _require_ack(response)

    def delete_by_event_id(self, *, event_id: str) -> None:
        """Delete points with this ``event_id`` across chunks and memories and wait."""
        point_filter = event_id_filter(event_id)
        for collection in self._collections:
            response = self._transport.request(
                "POST",
                delete_points_path(collection),
                {"filter": point_filter},
            )
            _require_ack(response)


def set_payload_path(collection: str) -> str:
    """The filter payload-update path. Waits for acknowledgement."""
    return f"/collections/{collection}/points/payload?wait=true"


def delete_points_path(collection: str) -> str:
    """The filter delete path. Waits for acknowledgement."""
    return f"/collections/{collection}/points/delete?wait=true"


def event_id_filter(event_id: str) -> dict[str, object]:
    """Filter strictly on exact ``event_id`` match."""
    cleaned = event_id.strip()
    if not cleaned:
        raise ValueError("event_id must be non-empty")
    return {"must": [{"key": "event_id", "match": {"value": cleaned}}]}


def ready_search_filter(
    *,
    tenant_id: str,
    project_id: str,
    extra: Sequence[Mapping[str, object]] = (),
) -> dict[str, object]:
    """Build a Qdrant search filter that always excludes ``ready=False`` points."""
    tenant = tenant_id.strip()
    project = project_id.strip()
    if not tenant or not project:
        raise ValueError("tenant_id and project_id must be non-empty")
    must: list[Mapping[str, object]] = [
        {"key": "tenant_id", "match": {"value": tenant}},
        {"key": "project_id", "match": {"value": project}},
        {"key": "ready", "match": {"value": True}},
        *extra,
    ]
    return {"must": must}


class QdrantCollections:
    """Chunk and memory points over one transport."""

    def __init__(self, transport: QdrantTransport) -> None:
        self._transport = transport
        self._chunks = QdrantChunkStore(transport)
        self._memories = QdrantMemoryStore(transport)
        self._ready: set[str] = set()
        self._indexes: set[str] = set()

    def quote_for_turn(self, *, session_id: str, turn_id: str) -> str | None:
        """Return the stored quote for one turn, or None when the chunk is absent."""
        points = self._scroll(
            COLLECTION,
            {
                "must": [
                    {"key": "session_id", "match": {"value": session_id}},
                    {"key": "turns[].turn_id", "match": {"value": turn_id}},
                ]
            },
            limit=1,
            with_vector=False,
        )
        if not points:
            return None
        quote = points[0].get("payload", {})
        if not isinstance(quote, Mapping):
            return None
        text = quote.get("quote")
        if not isinstance(text, str) or not text.strip():
            return None
        return text

    def upsert(self, point: ChunkPoint) -> None:
        """Create the chunks collection if needed, then store the text point."""
        self._ensure(COLLECTION, _vector_spec(point.vectors))
        self._ensure_index(quote_index_path(COLLECTION), quote_index_body())
        self._chunks.upsert(point)

    def update_vector(self, *, point_id: str, name: str, vector: Sequence[float]) -> None:
        """Set one named vector on an existing chunk point."""
        self._chunks.update_vector(point_id=point_id, name=name, vector=vector)

    def get_chunk(self, point_id: str) -> ChunkPoint | None:
        """Return one chunk point by id."""
        found = self._by_ids(COLLECTION, [point_id])
        if not found:
            return None
        return _chunk(found[0])

    def browse_chunks(
        self,
        *,
        tenant_id: str,
        project_id: str,
        limit: int = 20,
    ) -> Sequence[ChunkPoint]:
        """Return ready chunks for one tenant and project."""
        rows = self._scroll(
            COLLECTION,
            ready_search_filter(tenant_id=tenant_id, project_id=project_id),
            limit=limit,
            with_vector=True,
        )
        return [_chunk(row) for row in rows]

    def upsert_memory(self, point: MemoryPoint) -> None:
        """Create the memories collection if needed, then store the point."""
        self._ensure(MEMORIES_COLLECTION, _vector_spec({"text": point.dense_text}))
        self._ensure_index(memory_text_index_path(MEMORIES_COLLECTION), memory_text_index_body())
        self._memories.upsert(point)

    def ready_session_memories(
        self,
        *,
        tenant_id: str,
        project_id: str,
        session_id: str,
    ) -> Sequence[MemoryPoint]:
        """Return ready session memories for one session."""
        rows = self._scroll(
            MEMORIES_COLLECTION,
            ready_search_filter(
                tenant_id=tenant_id,
                project_id=project_id,
                extra=(
                    {"key": "session_id", "match": {"value": session_id}},
                    {"key": "kind", "match": {"value": "session"}},
                ),
            ),
            limit=64,
            with_vector=True,
        )
        return [_memory(row) for row in rows]

    def browse_memories(
        self,
        *,
        tenant_id: str,
        project_id: str,
        limit: int = 20,
    ) -> Sequence[MemoryPoint]:
        """Return ready memories for one tenant and project."""
        rows = self._scroll(
            MEMORIES_COLLECTION,
            ready_search_filter(tenant_id=tenant_id, project_id=project_id),
            limit=limit,
            with_vector=True,
        )
        return [_memory(row) for row in rows]

    def _ensure(self, name: str, spec: Mapping[str, object]) -> None:
        if name in self._ready:
            return
        response = self._transport.request("PUT", f"/collections/{name}", spec)
        if response.acknowledged or "already exists" in _response_detail(response).lower():
            self._ready.add(name)
            logger.info("qdrant collection ready", collection=name)
            return
        raise StoreError("qdrant collection was not created")

    def _ensure_index(self, path: str, body: Mapping[str, object]) -> None:
        if path in self._indexes:
            return
        response = self._transport.request("PUT", path, body)
        if response.acknowledged or "already exists" in _response_detail(response).lower():
            self._indexes.add(path)
            return
        raise StoreError("qdrant index was not created")

    def _scroll(
        self,
        collection: str,
        point_filter: Mapping[str, object],
        *,
        limit: int,
        with_vector: bool,
    ) -> list[Mapping[str, object]]:
        response = self._transport.request(
            "POST",
            f"/collections/{collection}/points/scroll",
            {
                "filter": dict(point_filter),
                "limit": limit,
                "with_payload": True,
                "with_vector": with_vector,
            },
        )
        if response.status_code == 404 or not response.acknowledged:
            return []
        return _points(_response_body(response))

    def _by_ids(self, collection: str, ids: Sequence[str]) -> list[Mapping[str, object]]:
        response = self._transport.request(
            "POST",
            f"/collections/{collection}/points",
            {"ids": list(ids), "with_payload": True, "with_vector": True},
        )
        if not response.acknowledged:
            return []
        return _points(_response_body(response))


def _vector_spec(vectors: Mapping[str, Sequence[float]]) -> dict[str, object]:
    if not vectors or any(len(vector) == 0 for vector in vectors.values()):
        raise StoreError("text vector is empty")
    return {
        "vectors": {
            name: {"size": len(vector), "distance": "Cosine"} for name, vector in vectors.items()
        }
    }


def _response_detail(response: QdrantResponse) -> str:
    detail = getattr(response, "detail", "")
    if isinstance(detail, str):
        return detail
    return ""


def _response_body(response: QdrantResponse) -> Mapping[str, object] | None:
    body = getattr(response, "body", None)
    if isinstance(body, Mapping):
        return body
    return None


def _points(body: Mapping[str, object] | None) -> list[Mapping[str, object]]:
    if body is None:
        return []
    result = body.get("result")
    if isinstance(result, list):
        return [item for item in result if isinstance(item, Mapping)]
    if isinstance(result, Mapping):
        points = result.get("points")
        if isinstance(points, list):
            return [item for item in points if isinstance(item, Mapping)]
    return []


def _chunk(row: Mapping[str, object]) -> ChunkPoint:
    return ChunkPoint(
        point_id=str(row.get("id", "")),
        vectors=_vectors(row.get("vector")),
        payload=_payload(row),
    )


def _memory(row: Mapping[str, object]) -> MemoryPoint:
    vectors = _vectors(row.get("vector"))
    text = vectors.get("text", ())
    return MemoryPoint(
        point_id=str(row.get("id", "")),
        dense_text=tuple(text),
        payload=_payload(row),
    )


def _vectors(value: object) -> dict[str, tuple[float, ...]]:
    if isinstance(value, Mapping):
        return {
            str(name): tuple(float(item) for item in vector)
            for name, vector in value.items()
            if isinstance(vector, Sequence) and not isinstance(vector, str)
        }
    if isinstance(value, Sequence) and not isinstance(value, str):
        return {"text": tuple(float(item) for item in value)}
    return {}


def _payload(row: Mapping[str, object]) -> Mapping[str, object]:
    payload = row.get("payload")
    if isinstance(payload, Mapping):
        return payload
    return {}
