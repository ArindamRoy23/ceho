"""Request bodies for the ``chunks`` and ``memories`` Qdrant collections.

Both collections store named dense vectors and delegate BM25 lexical indexing
to Qdrant's full-text payload index (``quote`` on ``chunks``, ``text`` on
``memories``). Every write waits for acknowledgement. The lexical index is
Qdrant's; this process does not compute or store a sparse vector.
"""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from typing import Protocol

from delibero.memory.types import MemoryPoint
from delibero.vectorize import ChunkPoint, StoreError

COLLECTION = "chunks"
MEMORIES_COLLECTION = "memories"
QUOTE_FIELD = "quote"
MEMORY_TEXT_FIELD = "text"


class QdrantResponse(Protocol):
    """The acknowledgement the transport returns."""

    status_code: int
    acknowledged: bool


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
