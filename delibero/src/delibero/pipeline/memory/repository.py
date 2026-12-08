"""SQLAlchemy persistence for memory step run state and status transitions."""

from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass

from sqlalchemy import select, update
from sqlalchemy.engine import Connection
from sqlalchemy.orm import aliased
from sqlalchemy.sql.base import Executable

from delibero.logging import get_logger
from delibero.pipeline.models import IngestRun, IngestStep, Project

logger = get_logger(__name__)


@dataclass(frozen=True)
class RunState:
    """Snapshot of the ingest run and its vectorize/memory step states."""

    run_id: int
    event_id: str
    tenant_id: str
    project_id: str
    run_status: str
    vectorize_status: str | None
    memory_status: str | None
    memory_attempts: int | None


def load_run_state(connection: Connection, run_id: int) -> RunState | None:
    """Load the run, its tenant/project scope, and vectorize/memory step rows."""
    vectorize_step = aliased(IngestStep)
    memory_step = aliased(IngestStep)
    statement = (
        select(
            IngestRun.event_id,
            IngestRun.project_id,
            IngestRun.status.label("run_status"),
            Project.tenant_id,
            vectorize_step.status.label("vectorize_status"),
            memory_step.status.label("memory_status"),
            memory_step.attempt_count.label("memory_attempts"),
        )
        .join(Project, Project.project_id == IngestRun.project_id)
        .outerjoin(
            vectorize_step,
            (vectorize_step.run_id == IngestRun.bus_msg_id) & (vectorize_step.step == "vectorize"),
        )
        .outerjoin(
            memory_step,
            (memory_step.run_id == IngestRun.bus_msg_id) & (memory_step.step == "memory"),
        )
        .where(IngestRun.bus_msg_id == run_id)
    )
    scope = None if connection.in_transaction() else connection.begin()
    try:
        row = connection.execute(statement).mappings().one_or_none()
    except Exception:
        if scope is not None:
            scope.rollback()
        logger.exception("memory failed", bus_msg_id=run_id)
        raise
    else:
        if scope is not None:
            scope.commit()
    if row is None:
        return None
    attempts = row["memory_attempts"]
    return RunState(
        run_id=run_id,
        event_id=str(row["event_id"]),
        tenant_id=str(row["tenant_id"]),
        project_id=str(row["project_id"]),
        run_status=str(row["run_status"]),
        vectorize_status=None if row["vectorize_status"] is None else str(row["vectorize_status"]),
        memory_status=None if row["memory_status"] is None else str(row["memory_status"]),
        memory_attempts=None if attempts is None else int(attempts),
    )


def mark_memory_done(connection: Connection, run_id: int, metadata: Mapping[str, object]) -> None:
    """Mark the pending ``memory`` step as ``done`` with provenance metadata."""
    statement = (
        update(IngestStep)
        .where(
            IngestStep.run_id == run_id,
            IngestStep.step == "memory",
            IngestStep.status == "pending",
        )
        .values(status="done", details=dict(metadata))
    )
    _execute_write(connection, statement, run_id=run_id)


def fail_memory_step(
    connection: Connection,
    run_id: int,
    error: str,
    metadata: Mapping[str, object] | None,
) -> None:
    """Mark the pending ``memory`` step as ``failed`` with an error reason."""
    values: dict[str, object] = {"status": "failed", "last_error": error}
    if metadata is not None:
        values["details"] = dict(metadata)
    statement = (
        update(IngestStep)
        .where(
            IngestStep.run_id == run_id,
            IngestStep.step == "memory",
            IngestStep.status == "pending",
        )
        .values(**values)
    )
    _execute_write(connection, statement, run_id=run_id)


def _execute_write(connection: Connection, statement: Executable, *, run_id: int) -> None:
    scope = connection.begin_nested() if connection.in_transaction() else connection.begin()
    try:
        connection.execute(statement)
    except Exception:
        scope.rollback()
        logger.exception("memory failed", bus_msg_id=run_id)
        raise
    else:
        scope.commit()
