"""Open a report. ``behind`` is computed in the request. It is not a column."""

from __future__ import annotations

from collections.abc import Mapping
from uuid import UUID

from sqlalchemy import Engine
from sqlalchemy.engine import Connection

from delibero.access import AuthorizedCaller, ResourceNotFound, guarded_entrypoint
from delibero.logging import get_logger
from delibero.topic.store.queries import load_state, load_topic

logger = get_logger(__name__)


def open_report(
    connection: Connection,
    caller: AuthorizedCaller,
    topic_id: object,
) -> dict[str, object]:
    """Return the document and the same fingerprint comparison for every topic."""
    parsed = _topic_id(topic_id)
    topic = load_topic(connection, project_id=caller.project_id, topic_id=parsed)
    if topic is None or topic.tenant_id != caller.tenant_id:
        raise ResourceNotFound("not found")
    state = load_state(connection, caller.project_id)
    fingerprint = None if state is None else state.fingerprint
    project_fingerprint = None if state is None else state.latest_bus_msg_id
    behind = fingerprint is None or (
        project_fingerprint is not None and project_fingerprint > fingerprint
    )
    fields: dict[str, object] = {
        "topic_id": topic.topic_id,
        "project_id": caller.project_id,
    }
    if fingerprint is not None:
        fields["fingerprint"] = fingerprint
    if project_fingerprint is not None:
        fields["project_fingerprint"] = project_fingerprint
    logger.info("report opened", **fields)
    return {
        "topic_id": topic.topic_id,
        "subject": topic.subject,
        "origin": topic.origin,
        "document": topic.document,
        "fingerprint": fingerprint,
        "project_fingerprint": project_fingerprint,
        "behind": behind,
    }


def _topic_id(topic_id: object) -> str:
    if not isinstance(topic_id, str) or topic_id.strip() == "":
        raise ResourceNotFound("not found")
    try:
        return str(UUID(topic_id.strip()))
    except ValueError:
        raise ResourceNotFound("not found") from None


def open_report_route(engine: Engine):
    """Guarded entry. A non-member is denied before the topic table is queried."""

    @guarded_entrypoint
    def route(caller: AuthorizedCaller, body: Mapping[str, object]) -> dict[str, object]:
        with engine.connect() as connection:
            return open_report(connection, caller, body.get("topic_id"))

    return route
