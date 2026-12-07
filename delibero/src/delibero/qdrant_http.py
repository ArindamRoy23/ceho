"""HTTP client for the local Qdrant service.

Writes go through the request bodies in ``delibero.qdrant``. Reads scroll
the same collections. A missing collection is created from the first point's
vector sizes. This module does not embed text and does not open PostgreSQL.
"""

from __future__ import annotations

import json
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from urllib.error import HTTPError, URLError
from urllib.request import Request, urlopen

from ceho.logging import get_logger
from delibero.memory.types import MemoryPoint
from delibero.qdrant import (
    COLLECTION,
    MEMORIES_COLLECTION,
    QdrantChunkStore,
    QdrantMemoryStore,
    QdrantResponse,
    QdrantTransport,
    memory_text_index_body,
    memory_text_index_path,
    quote_index_body,
    quote_index_path,
    ready_search_filter,
)
from delibero.vectorize import ChunkPoint, StoreError

logger = get_logger(__name__)

_TIMEOUT_SECONDS = 10


@dataclass(frozen=True)
class QdrantHttpResponse:
    """One Qdrant HTTP result."""

    status_code: int
    acknowledged: bool
    detail: str
    body: Mapping[str, object] | None


class QdrantHttpTransport:
    """``urllib`` calls against ``DELIBERO_QDRANT_URL``. The URL is not logged."""

    def __init__(self, base_url: str, *, timeout_seconds: float = _TIMEOUT_SECONDS) -> None:
        self._base = base_url.rstrip("/")
        self._timeout = timeout_seconds

    def request(self, method: str, path: str, body: Mapping[str, object]) -> QdrantHttpResponse:
        """Send one JSON request. A transport failure raises ``StoreError``."""
        logger.debug("qdrant request", method=method, path=path)
        payload = json.dumps(body).encode()
        request = Request(
            self._base + path,
            data=payload,
            method=method,
            headers={"Content-Type": "application/json"},
        )
        try:
            with urlopen(request, timeout=self._timeout) as response:
                raw = response.read()
                status = int(response.status)
        except HTTPError as error:
            raw = error.read()
            status = int(error.code)
        except URLError as error:
            logger.error(
                "qdrant request failed",
                method=method,
                path=path,
                error=type(error).__name__,
            )
            raise StoreError("qdrant request failed") from error
        parsed = _json_object(raw)
        detail = _detail(parsed)
        acknowledged = status < 300 and _status_ok(parsed)
        if status >= 300 and "already exists" not in detail.lower():
            logger.error(
                "qdrant request rejected",
                method=method,
                path=path,
                status_code=status,
            )
        else:
            logger.debug(
                "qdrant request acknowledged",
                method=method,
                path=path,
                status_code=status,
            )
        return QdrantHttpResponse(
            status_code=status,
            acknowledged=acknowledged,
            detail=detail,
            body=parsed,
        )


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


def _json_object(raw: bytes) -> Mapping[str, object] | None:
    if not raw:
        return None
    try:
        parsed = json.loads(raw.decode())
    except (UnicodeDecodeError, json.JSONDecodeError):
        return None
    if isinstance(parsed, Mapping):
        return parsed
    return None


def _status_ok(parsed: Mapping[str, object] | None) -> bool:
    if parsed is None:
        return True
    status = parsed.get("status")
    if status is None:
        return True
    return status == "ok"


def _detail(parsed: Mapping[str, object] | None) -> str:
    if parsed is None:
        return ""
    status = parsed.get("status")
    if isinstance(status, Mapping):
        error = status.get("error")
        if isinstance(error, str):
            return error
    result = parsed.get("result")
    if isinstance(result, str):
        return result
    return ""
