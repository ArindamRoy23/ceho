"""Read ready session memories for one project from the memories collection."""

from __future__ import annotations

from collections.abc import Mapping, Sequence

from delibero.logging import get_logger
from delibero.topic.types import SessionMemory, TopicError
from delibero.utils.qdrant.store import (
    COLLECTION,
    MEMORIES_COLLECTION,
    QdrantTransport,
    ready_search_filter,
)

logger = get_logger(__name__)

_PAGE = 128


class MemoryReadError(TopicError):
    """A memory page failed. The pass must not start, and the fingerprint stays."""


class QdrantMemorySource:
    """Session memories the topic poller is allowed to read. User memories stay out."""

    def __init__(self, transport: QdrantTransport) -> None:
        self._transport = transport

    def memories_for(
        self,
        *,
        tenant_id: str,
        project_id: str,
        after_bus_msg_id: int | None,
        through_bus_msg_id: int,
    ) -> list[SessionMemory]:
        """Return ready session memories in the open bus range for this project."""
        try:
            rows = _scroll(
                self._transport,
                MEMORIES_COLLECTION,
                _memory_filter(
                    tenant_id=tenant_id,
                    project_id=project_id,
                    after_bus_msg_id=after_bus_msg_id,
                    through_bus_msg_id=through_bus_msg_id,
                ),
            )
        except MemoryReadError as error:
            logger.error("memory page failed", project_id=project_id, error=str(error))
            raise
        logger.debug("memory page read", project_id=project_id, memory_count=len(rows))
        speakers = _speakers_for(self._transport, _chunk_ids(rows), project_id=project_id)
        memories: list[SessionMemory] = []
        for row in rows:
            memory = _session_memory(row, speakers, tenant_id, project_id)
            if memory is None:
                logger.error("memory page failed", project_id=project_id, error="memory is invalid")
                raise MemoryReadError("memory is invalid")
            if _in_window(
                memory.bus_msg_id,
                after_bus_msg_id=after_bus_msg_id,
                through_bus_msg_id=through_bus_msg_id,
            ):
                memories.append(memory)
        logger.info("memories read", project_id=project_id, memory_count=len(memories))
        return memories


def _memory_filter(
    *,
    tenant_id: str,
    project_id: str,
    after_bus_msg_id: int | None,
    through_bus_msg_id: int,
) -> dict[str, object]:
    window: dict[str, int] = {"lte": through_bus_msg_id}
    if after_bus_msg_id is not None:
        window["gt"] = after_bus_msg_id
    return ready_search_filter(
        tenant_id=tenant_id,
        project_id=project_id,
        extra=(
            {"key": "kind", "match": {"value": "session"}},
            {"key": "bus_msg_id", "range": window},
        ),
    )


def _chunk_ids(rows: Sequence[Mapping[str, object]]) -> list[str]:
    found: list[str] = []
    for row in rows:
        payload = _payload(row)
        speaker = payload.get("speaker_id")
        if isinstance(speaker, str) and speaker.strip():
            continue
        chunk_id = payload.get("chunk_id")
        if isinstance(chunk_id, str) and chunk_id not in found:
            found.append(chunk_id)
    return found


def _speakers_for(
    transport: QdrantTransport,
    chunk_ids: Sequence[str],
    *,
    project_id: str,
) -> dict[str, str]:
    """Resolve speakers for the memories that do not carry one. Other chunks stay unread."""
    if not chunk_ids:
        return {}
    speakers: dict[str, str] = {}
    try:
        for start in range(0, len(chunk_ids), _PAGE):
            batch = list(chunk_ids[start : start + _PAGE])
            rows = _retrieve(transport, COLLECTION, batch)
            for row in rows:
                payload = _payload(row)
                speaker = payload.get("speaker_id")
                point_id = row.get("id")
                if isinstance(point_id, str) and isinstance(speaker, str) and speaker.strip():
                    speakers[point_id] = speaker
    except MemoryReadError as error:
        logger.error("memory page failed", project_id=project_id, error=str(error))
        raise
    return speakers


def _in_window(bus_msg_id: int, *, after_bus_msg_id: int | None, through_bus_msg_id: int) -> bool:
    if bus_msg_id > through_bus_msg_id:
        return False
    return after_bus_msg_id is None or bus_msg_id > after_bus_msg_id


def _session_memory(
    row: Mapping[str, object],
    speakers: Mapping[str, str],
    tenant_id: str,
    project_id: str,
) -> SessionMemory | None:
    payload = _payload(row)
    text = payload.get("text")
    session_id = payload.get("session_id")
    bus_msg_id = payload.get("bus_msg_id")
    point_id = row.get("id")
    if (
        not isinstance(point_id, str)
        or not isinstance(text, str)
        or not isinstance(session_id, str)
        or isinstance(bus_msg_id, bool)
        or not isinstance(bus_msg_id, int)
    ):
        return None
    speaker = payload.get("speaker_id")
    if not isinstance(speaker, str) or not speaker.strip():
        chunk_id = payload.get("chunk_id")
        speaker = speakers.get(chunk_id, "") if isinstance(chunk_id, str) else ""
    return SessionMemory(
        memory_id=point_id,
        session_id=session_id,
        speaker_id=speaker,
        bus_msg_id=bus_msg_id,
        text=text,
        tenant_id=tenant_id,
        project_id=project_id,
        kind="session",
        ready=True,
    )


def _scroll(
    transport: QdrantTransport,
    collection: str,
    point_filter: Mapping[str, object],
) -> list[Mapping[str, object]]:
    found: list[Mapping[str, object]] = []
    offset: object = None
    while True:
        body: dict[str, object] = {
            "filter": dict(point_filter),
            "limit": _PAGE,
            "with_payload": True,
            "with_vector": False,
        }
        if offset is not None:
            body["offset"] = offset
        response = transport.request("POST", f"/collections/{collection}/points/scroll", body)
        if response.status_code == 404 and not found:
            return []
        if response.status_code >= 300 or not response.acknowledged:
            raise MemoryReadError("memory page failed")
        page, offset = _page(getattr(response, "body", None))
        found.extend(page)
        if offset is None or not page:
            return found


def _retrieve(
    transport: QdrantTransport,
    collection: str,
    point_ids: Sequence[str],
) -> list[Mapping[str, object]]:
    response = transport.request(
        "POST",
        f"/collections/{collection}/points",
        {"ids": list(point_ids), "with_payload": True, "with_vector": False},
    )
    if response.status_code == 404:
        return []
    if response.status_code >= 300 or not response.acknowledged:
        raise MemoryReadError("memory page failed")
    body = getattr(response, "body", None)
    if not isinstance(body, Mapping):
        raise MemoryReadError("memory page is invalid")
    result = body.get("result")
    if not isinstance(result, list):
        raise MemoryReadError("memory page is invalid")
    rows = [item for item in result if isinstance(item, Mapping)]
    if len(rows) != len(result):
        raise MemoryReadError("memory page is invalid")
    return rows


def _page(body: object) -> tuple[list[Mapping[str, object]], object]:
    if not isinstance(body, Mapping):
        raise MemoryReadError("memory page is invalid")
    result = body.get("result")
    if not isinstance(result, Mapping):
        raise MemoryReadError("memory page is invalid")
    points = result.get("points")
    if not isinstance(points, list):
        raise MemoryReadError("memory page is invalid")
    rows = [item for item in points if isinstance(item, Mapping)]
    if len(rows) != len(points):
        raise MemoryReadError("memory page is invalid")
    return rows, result.get("next_page_offset")


def _payload(row: Mapping[str, object]) -> Mapping[str, object]:
    payload = row.get("payload")
    if isinstance(payload, Mapping):
        return payload
    return {}
