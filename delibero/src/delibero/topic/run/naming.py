"""A person names a subject. That inserts an empty user topic and does not call a model."""

from __future__ import annotations

from collections.abc import Mapping

from sqlalchemy import Engine
from sqlalchemy.engine import Connection

from delibero.access import AuthorizedCaller, ResourceNotFound, guarded_entrypoint
from delibero.logging import get_logger
from delibero.topic.store.queries import insert_topic, load_state
from delibero.topic.types import TopicError

logger = get_logger(__name__)


def name_subject(
    connection: Connection,
    caller: AuthorizedCaller,
    subject: object,
) -> dict[str, str]:
    """Insert one empty ``origin=user`` topic. An empty subject inserts nothing."""
    logger.debug("subject checked", project_id=caller.project_id)
    if not isinstance(subject, str) or subject.strip() == "":
        logger.warning("subject rejected", project_id=caller.project_id, error="subject is empty")
        raise TopicError("subject is empty")
    state = load_state(connection, caller.project_id)
    if state is None or state.tenant_id != caller.tenant_id:
        logger.warning(
            "subject rejected",
            project_id=caller.project_id,
            error="project is missing",
        )
        raise ResourceNotFound("not found")
    topic_id = insert_topic(
        connection,
        project_id=caller.project_id,
        tenant_id=caller.tenant_id,
        subject=subject.strip(),
        origin="user",
    )
    logger.info("topic created", topic_id=topic_id, project_id=caller.project_id, origin="user")
    return {"topic_id": topic_id, "subject": subject.strip(), "origin": "user"}


def name_subject_route(engine: Engine):
    """Guarded entry. The access check runs before any topic row is read or written."""

    @guarded_entrypoint
    def route(caller: AuthorizedCaller, body: Mapping[str, object]) -> dict[str, str]:
        with engine.begin() as connection:
            return name_subject(connection, caller, body.get("subject"))

    return route
