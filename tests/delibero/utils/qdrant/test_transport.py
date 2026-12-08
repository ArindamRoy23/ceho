"""HTTP calls against the local Qdrant service."""

from __future__ import annotations

import logging
from collections.abc import Mapping
from email.message import Message
from io import BytesIO
from urllib.error import HTTPError, URLError

import pytest
from delibero.utils.qdrant.store import (
    COLLECTION,
    ChunkPoint,
    QdrantCollections,
    StoreError,
    quote_index_path,
    upsert_path,
)
from delibero.utils.qdrant.transport import QdrantHttpResponse, QdrantHttpTransport


class _Transport:
    def __init__(self, responses: list[QdrantHttpResponse] | None = None) -> None:
        self.calls: list[tuple[str, str, Mapping[str, object]]] = []
        self._responses = list(responses or [])

    def request(self, method: str, path: str, body: Mapping[str, object]) -> QdrantHttpResponse:
        self.calls.append((method, path, body))
        if self._responses:
            return self._responses.pop(0)
        return _ack()


class _Opened:
    def __init__(self, status: int, raw: bytes) -> None:
        self.status = status
        self._raw = raw

    def read(self) -> bytes:
        return self._raw

    def __enter__(self) -> _Opened:
        return self

    def __exit__(self, *args: object) -> None:
        return None


def test_first_upsert_creates_the_collection_and_the_quote_index() -> None:
    transport = _Transport()
    QdrantCollections(transport).upsert(_point())

    create, index, write = transport.calls
    assert create[0] == "PUT"
    assert create[1] == f"/collections/{COLLECTION}"
    vectors = create[2]["vectors"]
    assert isinstance(vectors, dict)
    assert vectors["text"] == {"size": 2, "distance": "Cosine"}
    assert index[0] == "PUT"
    assert index[1] == quote_index_path()
    assert write[0] == "PUT"
    assert write[1] == upsert_path()


def test_second_upsert_does_not_create_the_collection_again() -> None:
    transport = _Transport()
    store = QdrantCollections(transport)
    store.upsert(_point())
    store.upsert(_point())

    collection = f"/collections/{COLLECTION}"
    creates = [path for _method, path, _body in transport.calls if path == collection]
    assert creates == [f"/collections/{COLLECTION}"]
    assert [path for _method, path, _body in transport.calls].count(upsert_path()) == 2


def test_existing_collection_is_left_in_place() -> None:
    transport = _Transport(
        [
            QdrantHttpResponse(
                400,
                False,
                "Wrong input: Collection `chunks` already exists!",
                None,
            )
        ]
    )
    QdrantCollections(transport).upsert(_point())

    assert transport.calls[1][1] == quote_index_path()
    assert transport.calls[2][1] == upsert_path()


def test_rejected_create_does_not_upsert() -> None:
    transport = _Transport([QdrantHttpResponse(400, False, "invalid vectors", None)])

    with pytest.raises(StoreError, match="qdrant collection was not created"):
        QdrantCollections(transport).upsert(_point())
    assert [path for _method, path, _body in transport.calls] == [f"/collections/{COLLECTION}"]


def test_empty_vector_is_rejected_before_a_request() -> None:
    transport = _Transport()

    with pytest.raises(StoreError, match="text vector is empty"):
        QdrantCollections(transport).upsert(
            ChunkPoint(point_id="p", vectors={"text": ()}, payload={"quote": "q"})
        )
    assert transport.calls == []


def test_rejected_index_does_not_upsert() -> None:
    transport = _Transport(
        [
            _ack(),
            QdrantHttpResponse(400, False, "index rejected", None),
        ]
    )

    with pytest.raises(StoreError, match="qdrant index was not created"):
        QdrantCollections(transport).upsert(_point())
    assert upsert_path() not in [path for _method, path, _body in transport.calls]


def test_quote_for_turn_reads_the_stored_quote() -> None:
    transport = _Transport(
        [
            QdrantHttpResponse(
                200,
                True,
                "",
                {"result": {"points": [{"payload": {"quote": "the quoted turn"}}]}},
            )
        ]
    )

    assert (
        QdrantCollections(transport).quote_for_turn(session_id="session-1", turn_id="18")
        == "the quoted turn"
    )
    body = transport.calls[0][2]
    point_filter = body["filter"]
    assert isinstance(point_filter, dict)
    assert {"key": "turns[].turn_id", "match": {"value": "18"}} in point_filter["must"]


def test_quote_for_turn_is_none_when_the_scroll_is_empty() -> None:
    transport = _Transport([QdrantHttpResponse(200, True, "", {"result": {"points": []}})])

    assert QdrantCollections(transport).quote_for_turn(session_id="session-1", turn_id="18") is None


def test_quote_for_turn_is_none_when_the_collection_is_missing() -> None:
    transport = _Transport([QdrantHttpResponse(404, False, "not found", None)])

    assert QdrantCollections(transport).quote_for_turn(session_id="session-1", turn_id="18") is None


def test_get_chunk_is_none_when_the_point_is_absent() -> None:
    transport = _Transport([QdrantHttpResponse(200, True, "", {"result": []})])

    assert QdrantCollections(transport).get_chunk("missing") is None


def test_transport_acknowledges_an_ok_body(monkeypatch: pytest.MonkeyPatch) -> None:
    seen: dict[str, object] = {}

    def open_request(request: object, timeout: float) -> _Opened:
        seen["timeout"] = timeout
        seen["url"] = getattr(request, "full_url", "")
        return _Opened(200, b'{"status":"ok","result":true}')

    monkeypatch.setattr("delibero.utils.qdrant.transport.urlopen", open_request)
    response = QdrantHttpTransport("http://qdrant:6333").request("PUT", "/collections/chunks", {})

    assert response.acknowledged is True
    assert response.status_code == 200
    assert seen["timeout"] == 10
    assert seen["url"] == "http://qdrant:6333/collections/chunks"


def test_transport_failure_raises_store_error(monkeypatch: pytest.MonkeyPatch) -> None:
    def open_request(request: object, timeout: float) -> _Opened:
        raise URLError("timed out")

    monkeypatch.setattr("delibero.utils.qdrant.transport.urlopen", open_request)

    with pytest.raises(StoreError, match="qdrant request failed"):
        QdrantHttpTransport("http://qdrant:6333").request("PUT", "/collections/chunks", {})


def test_transport_reads_an_already_exists_error(monkeypatch: pytest.MonkeyPatch) -> None:
    body = b'{"status":{"error":"Wrong input: Collection `chunks` already exists!"}}'

    def open_request(request: object, timeout: float) -> _Opened:
        raise HTTPError(
            "http://qdrant-secret-host:6333/collections/chunks",
            400,
            "bad",
            Message(),
            BytesIO(body),
        )

    monkeypatch.setattr("delibero.utils.qdrant.transport.urlopen", open_request)
    response = QdrantHttpTransport("http://qdrant-secret-host:6333").request(
        "PUT",
        "/collections/chunks",
        {},
    )

    assert response.status_code == 400
    assert response.acknowledged is False
    assert "already exists" in response.detail.lower()


def test_transport_does_not_log_the_url(
    monkeypatch: pytest.MonkeyPatch,
    caplog: pytest.LogCaptureFixture,
) -> None:
    def open_request(request: object, timeout: float) -> _Opened:
        raise URLError("timed out")

    monkeypatch.setattr("delibero.utils.qdrant.transport.urlopen", open_request)
    caplog.set_level(logging.DEBUG, logger="delibero.utils.qdrant.transport")

    with pytest.raises(StoreError):
        QdrantHttpTransport("http://qdrant-secret-host:6333").request("GET", "/readyz", {})

    assert "qdrant-secret-host" not in caplog.text


def _point() -> ChunkPoint:
    return ChunkPoint(
        point_id="point-1",
        vectors={"text": (0.25, 0.5)},
        payload={"quote": "the quoted turn", "ready": False},
    )


def _ack() -> QdrantHttpResponse:
    return QdrantHttpResponse(200, True, "", {"status": "ok", "result": True})
