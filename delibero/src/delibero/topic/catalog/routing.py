"""Merge router slices. A failed route writes nothing."""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from dataclasses import dataclass

from delibero.topic.types import RouteError, TopicRef

_EXISTING = "route_to_existing"
_NEW = "route_to_new"
_EXISTING_KEYS = frozenset({"route", "topic_id", "memory_ids"})
_NEW_KEYS = frozenset({"route", "subject", "memory_ids"})


@dataclass(frozen=True)
class Assignment:
    """One merged assignment. ``route_to_new`` has no topic id yet."""

    route: str
    memory_ids: tuple[str, ...]
    topic_id: str | None = None
    subject: str | None = None

    def as_json(self) -> dict[str, object]:
        """Return the stored routing entry."""
        if self.route == _EXISTING:
            return {
                "route": _EXISTING,
                "topic_id": self.topic_id,
                "memory_ids": list(self.memory_ids),
            }
        return {"route": _NEW, "subject": self.subject, "memory_ids": list(self.memory_ids)}


def merge_routes(
    slices: Sequence[tuple[Mapping[str, object], Sequence[str]]],
    *,
    mode: str,
    catalog: Sequence[TopicRef],
    stored: Sequence[TopicRef],
) -> list[Assignment]:
    """Validate each slice, then union memory ids. An exact subject binds to a stored topic."""
    parsed = [
        _parse_slice(payload, memory_ids, mode=mode, catalog=catalog)
        for payload, memory_ids in slices
    ]
    return _merge(parsed, catalog=catalog, stored=stored)


def _parse_slice(
    payload: Mapping[str, object],
    memory_ids: Sequence[str],
    *,
    mode: str,
    catalog: Sequence[TopicRef],
) -> list[Assignment]:
    if set(payload) != {"routing"} or not isinstance(payload.get("routing"), list):
        raise RouteError("routing is invalid")
    catalog_ids = {topic.topic_id for topic in catalog}
    seen_topics: set[str] = set()
    seen_subjects: set[str] = set()
    entries: list[Assignment] = []
    routing = payload["routing"]
    assert isinstance(routing, list)
    for item in routing:
        entry = _parse_entry(item, memory_ids, mode=mode, catalog_ids=catalog_ids)
        if entry.route == _EXISTING:
            assert entry.topic_id is not None
            if entry.topic_id in seen_topics:
                raise RouteError("repeated topic")
            seen_topics.add(entry.topic_id)
        else:
            assert entry.subject is not None
            if entry.subject in seen_subjects:
                raise RouteError("repeated subject")
            seen_subjects.add(entry.subject)
        entries.append(entry)
    return entries


def _parse_entry(
    item: object,
    allowed: Sequence[str],
    *,
    mode: str,
    catalog_ids: set[str],
) -> Assignment:
    if not isinstance(item, Mapping):
        raise RouteError("routing is invalid")
    route = item.get("route")
    if route == _EXISTING:
        return _existing(item, allowed, catalog_ids)
    if route == _NEW:
        if mode not in {"loose", "agent"}:
            raise RouteError("route_to_new is rejected")
        return _new_subject(item, allowed)
    raise RouteError("routing is invalid")


def _existing(
    item: Mapping[str, object], allowed: Sequence[str], catalog_ids: set[str]
) -> Assignment:
    if set(item) != _EXISTING_KEYS:
        raise RouteError("routing is invalid")
    topic_id = item.get("topic_id")
    if not isinstance(topic_id, str) or topic_id not in catalog_ids:
        raise RouteError("topic is not in the catalog")
    return Assignment(
        route=_EXISTING,
        topic_id=topic_id,
        memory_ids=_memory_ids(item.get("memory_ids"), allowed),
    )


def _new_subject(item: Mapping[str, object], allowed: Sequence[str]) -> Assignment:
    if set(item) != _NEW_KEYS:
        raise RouteError("routing is invalid")
    subject = item.get("subject")
    if not isinstance(subject, str) or subject.strip() == "":
        raise RouteError("subject is empty")
    return Assignment(
        route=_NEW,
        subject=subject,
        memory_ids=_memory_ids(item.get("memory_ids"), allowed),
    )


def _memory_ids(value: object, allowed: Sequence[str]) -> tuple[str, ...]:
    if not isinstance(value, list):
        raise RouteError("memory id is invalid")
    allowed_ids = set(allowed)
    found: list[str] = []
    for memory_id in value:
        if not isinstance(memory_id, str) or memory_id not in allowed_ids:
            raise RouteError("memory id was not in the slice")
        if memory_id not in found:
            found.append(memory_id)
    return tuple(found)


def _merge(
    slices: Sequence[Sequence[Assignment]],
    *,
    catalog: Sequence[TopicRef],
    stored: Sequence[TopicRef],
) -> list[Assignment]:
    order: list[str] = []
    by_topic: dict[str, list[str]] = {}
    by_subject: dict[str, list[str]] = {}
    for entries in slices:
        for entry in entries:
            _place(entry, order, by_topic, by_subject, catalog, stored)
    merged: list[Assignment] = []
    for key in order:
        if key.startswith("topic:"):
            topic_id = key.removeprefix("topic:")
            merged.append(
                Assignment(route=_EXISTING, topic_id=topic_id, memory_ids=tuple(by_topic[topic_id]))
            )
        else:
            subject = key.removeprefix("subject:")
            merged.append(
                Assignment(route=_NEW, subject=subject, memory_ids=tuple(by_subject[subject]))
            )
    return merged


def _place(
    entry: Assignment,
    order: list[str],
    by_topic: dict[str, list[str]],
    by_subject: dict[str, list[str]],
    catalog: Sequence[TopicRef],
    stored: Sequence[TopicRef],
) -> None:
    if entry.route == _NEW:
        assert entry.subject is not None
        bound = _bind(entry.subject, catalog, stored)
        if bound is None:
            _union(f"subject:{entry.subject}", entry.subject, entry.memory_ids, order, by_subject)
            return
        _union(f"topic:{bound}", bound, entry.memory_ids, order, by_topic)
        return
    assert entry.topic_id is not None
    _union(f"topic:{entry.topic_id}", entry.topic_id, entry.memory_ids, order, by_topic)


def _bind(subject: str, catalog: Sequence[TopicRef], stored: Sequence[TopicRef]) -> str | None:
    for topic in catalog:
        if topic.subject == subject:
            return topic.topic_id
    for topic in stored:
        if topic.subject == subject:
            return topic.topic_id
    return None


def _union(
    key: str,
    group_id: str,
    memory_ids: Sequence[str],
    order: list[str],
    groups: dict[str, list[str]],
) -> None:
    if group_id not in groups:
        order.append(key)
        groups[group_id] = []
    found = groups[group_id]
    for memory_id in memory_ids:
        if memory_id not in found:
            found.append(memory_id)
