"""Router slices merge into assignments, or the route fails and writes nothing."""

from __future__ import annotations

import pytest
from delibero.topic.catalog.routing import merge_routes
from delibero.topic.types import RouteError, TopicRef

_CATALOG = (TopicRef("t1", "plan", "user"),)
_MEMORY = "8f1c0c2e-4b1a-5d77-9a01-6c2e0a1b9d10"


def test_route_to_existing_and_route_to_new_merge() -> None:
    merged = merge_routes(
        [(_payload([_existing("t1", [_MEMORY]), _new("timeline", [_MEMORY])]), [_MEMORY])],
        mode="loose",
        catalog=_CATALOG,
        stored=_CATALOG,
    )

    assert [(item.route, item.topic_id, item.subject, item.memory_ids) for item in merged] == [
        ("route_to_existing", "t1", None, (_MEMORY,)),
        ("route_to_new", None, "timeline", (_MEMORY,)),
    ]


def test_strict_rejects_route_to_new() -> None:
    with pytest.raises(RouteError, match="route_to_new"):
        merge_routes(
            [(_payload([_new("timeline", [_MEMORY])]), [_MEMORY])],
            mode="strict",
            catalog=_CATALOG,
            stored=_CATALOG,
        )


def test_exact_subject_binds_to_the_stored_topic() -> None:
    merged = merge_routes(
        [(_payload([_new("plan", [_MEMORY])]), [_MEMORY])],
        mode="loose",
        catalog=_CATALOG,
        stored=_CATALOG,
    )

    assert merged[0].route == "route_to_existing"
    assert merged[0].topic_id == "t1"


def test_exact_subject_binds_to_a_topic_hidden_from_the_catalog() -> None:
    hidden = TopicRef("user-plan", "plan", "user")
    merged = merge_routes(
        [(_payload([_new("plan", [_MEMORY])]), [_MEMORY])],
        mode="agent",
        catalog=(),
        stored=(hidden,),
    )

    assert merged[0].topic_id == "user-plan"
    assert merged[0].route == "route_to_existing"


@pytest.mark.parametrize(
    "entry",
    [
        {"route": "route_to_existing", "topic_id": "missing", "memory_ids": [_MEMORY]},
        {
            "route": "route_to_existing",
            "topic_id": "t1",
            "subject": "plan",
            "memory_ids": [_MEMORY],
        },
        {"route": "route_to_new", "topic_id": "t1", "subject": "timeline", "memory_ids": [_MEMORY]},
        {"route": "route_to_new", "subject": "   ", "memory_ids": [_MEMORY]},
        {"route": "route_to_new", "subject": "", "memory_ids": [_MEMORY]},
        {"topic_id": "t1", "memory_ids": [_MEMORY]},
        {"route": "somewhere", "topic_id": "t1", "memory_ids": [_MEMORY]},
        {"route": "route_to_existing", "topic_id": "t1", "memory_ids": ["not-in-slice"]},
    ],
)
def test_invalid_entry_fails_the_route(entry: dict[str, object]) -> None:
    with pytest.raises(RouteError):
        merge_routes(
            [(_payload([entry]), [_MEMORY])],
            mode="loose",
            catalog=_CATALOG,
            stored=_CATALOG,
        )


def test_repeated_topic_in_one_slice_fails() -> None:
    with pytest.raises(RouteError, match="repeated topic"):
        merge_routes(
            [(_payload([_existing("t1", [_MEMORY]), _existing("t1", [_MEMORY])]), [_MEMORY])],
            mode="loose",
            catalog=_CATALOG,
            stored=_CATALOG,
        )


def test_repeated_new_subject_in_one_slice_fails() -> None:
    with pytest.raises(RouteError, match="repeated subject"):
        merge_routes(
            [
                (
                    _payload([_new("timeline", [_MEMORY]), _new("timeline", [_MEMORY])]),
                    [_MEMORY],
                )
            ],
            mode="loose",
            catalog=_CATALOG,
            stored=_CATALOG,
        )


def test_slices_union_memory_ids_for_one_topic() -> None:
    second = "aaaaaaaa-bbbb-cccc-dddd-eeeeeeeeeeee"
    merged = merge_routes(
        [
            (_payload([_existing("t1", [_MEMORY])]), [_MEMORY]),
            (_payload([_existing("t1", [second])]), [second]),
        ],
        mode="strict",
        catalog=_CATALOG,
        stored=_CATALOG,
    )

    assert merged[0].memory_ids == (_MEMORY, second)


def test_one_memory_may_be_assigned_to_two_topics() -> None:
    merged = merge_routes(
        [(_payload([_existing("t1", [_MEMORY]), _new("timeline", [_MEMORY])]), [_MEMORY])],
        mode="loose",
        catalog=_CATALOG,
        stored=_CATALOG,
    )

    assert merged[0].memory_ids == (_MEMORY,)
    assert merged[1].memory_ids == (_MEMORY,)


def _payload(routing: list[dict[str, object]]) -> dict[str, object]:
    return {"routing": routing}


def _existing(topic_id: str, memory_ids: list[str]) -> dict[str, object]:
    return {"route": "route_to_existing", "topic_id": topic_id, "memory_ids": memory_ids}


def _new(subject: str, memory_ids: list[str]) -> dict[str, object]:
    return {"route": "route_to_new", "subject": subject, "memory_ids": memory_ids}
