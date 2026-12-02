"""Request bodies for the ``chunks`` collection.

The worker talks to a ``ChunkStore``. This module is the Qdrant shape of that
store: a named dense ``text`` vector, a BM25 full-text index on the payload
``quote``, and an ``audio`` update that sends only that vector. Every write
waits for acknowledgement. The lexical index is Qdrant's. This process does
not compute a sparse vector.
"""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from typing import Protocol

from delibero.vectorize import ChunkPoint, StoreError

COLLECTION = "chunks"
QUOTE_FIELD = "quote"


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
