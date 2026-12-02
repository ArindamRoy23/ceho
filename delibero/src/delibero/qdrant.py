"""Request bodies for the ``chunks`` collection.

The worker talks to a ``ChunkStore``. This module is the Qdrant shape of that
store: named dense ``text``, sparse ``bm25``, and an ``audio`` update that
sends only that vector. Every write waits for acknowledgement.
"""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from typing import Protocol

from delibero.vectorize import ChunkPoint, SparseVector, StoreError

COLLECTION = "chunks"


class QdrantResponse(Protocol):
    """The acknowledgement the transport returns."""

    status_code: int
    acknowledged: bool


class QdrantTransport(Protocol):
    """One HTTP call. The client that holds credentials stays behind this."""

    def request(self, method: str, path: str, body: Mapping[str, object]) -> QdrantResponse:
        """Send one request and return its acknowledgement."""


class QdrantChunkStore:
    """Upsert text and bm25, then update audio without replacing them."""

    def __init__(self, transport: QdrantTransport, *, collection: str = COLLECTION) -> None:
        self._transport = transport
        self._collection = collection

    def upsert(self, point: ChunkPoint) -> None:
        """Store one full text point and wait until Qdrant acknowledges it."""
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
    """Named vectors for ``chunks``. ``bm25`` is sparse and stays on its own."""
    return {
        "vectors": {
            "text": {"size": text_size, "distance": "Cosine"},
            "audio": {"size": audio_size, "distance": "Cosine"},
        },
        "sparse_vectors": {"bm25": {"modifier": "idf"}},
    }


def upsert_path(collection: str = COLLECTION) -> str:
    """The full-point path. The write waits for acknowledgement."""
    return f"/collections/{collection}/points?wait=true"


def update_vectors_path(collection: str = COLLECTION) -> str:
    """The named-vector path. It is not a full-point upsert."""
    return f"/collections/{collection}/points/vectors?wait=true"


def upsert_body(point: ChunkPoint) -> dict[str, object]:
    """One point with named vectors and the chunk payload."""
    return {
        "points": [
            {
                "id": point.point_id,
                "vector": _vectors(point.vectors),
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


def _vectors(
    vectors: Mapping[str, Sequence[float] | SparseVector],
) -> dict[str, object]:
    encoded: dict[str, object] = {}
    for name, vector in vectors.items():
        if isinstance(vector, SparseVector):
            encoded[name] = {"indices": list(vector.indices), "values": list(vector.values)}
        else:
            encoded[name] = [float(item) for item in vector]
    return encoded


def _require_ack(response: QdrantResponse) -> None:
    if response.status_code >= 300 or not response.acknowledged:
        raise StoreError("point was not acknowledged")
