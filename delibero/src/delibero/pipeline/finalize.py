"""Finish an ingest run, enforce the retry budget, and advance ``latest_bus_msg_id``.

Qdrant and PostgreSQL do not share a transaction. Every Qdrant mutation
happens first and waits for acknowledgement. Only after Qdrant acknowledges
does one PostgreSQL transaction mark the run ``done`` (or ``failed`` on the
fifth failure) and advance ``delibero.project.latest_bus_msg_id`` when this
``bus_msg_id`` is strictly greater than the stored value.
"""

from __future__ import annotations

from collections.abc import Callable, Mapping
from dataclasses import dataclass
from typing import Any, Protocol

from sqlalchemy import text
from sqlalchemy.engine import Connection

from delibero.logging import get_logger
from delibero.pipeline.steps import ClaimedStep
from delibero.utils.qdrant.store import StoreError

logger = get_logger(__name__)

MAX_ATTEMPTS = 5
_RANK_SQL = (
    "CASE {column} "
    "WHEN 'new' THEN 0 "
    "WHEN 'vectorize' THEN 1 "
    "WHEN 'delete' THEN 1 "
    "WHEN 'memory' THEN 2 "
    "WHEN 'finalize' THEN 3 "
    "ELSE 9 END"
)
_CLAIM_RETRYABLE = f"""
WITH candidate AS (
    SELECT s.run_id, s.step
    FROM delibero.ingest_step AS s
    JOIN delibero.ingest_run AS r ON r.bus_msg_id = s.run_id
    WHERE r.status = 'accepted'
      AND s.run_id = :run_id
      AND s.step = :step
      AND s.status = 'pending'
      AND s.attempt_count < :max_attempts
      AND NOT EXISTS (
          SELECT 1
          FROM delibero.ingest_step AS earlier
          WHERE earlier.run_id = s.run_id
            AND earlier.status <> 'done'
            AND {_RANK_SQL.format(column="earlier.step")}
                < {_RANK_SQL.format(column="s.step")}
      )
    FOR UPDATE OF s SKIP LOCKED
    LIMIT 1
)
UPDATE delibero.ingest_step AS step
SET attempt_count = step.attempt_count + 1
FROM candidate
WHERE step.run_id = candidate.run_id
  AND step.step = candidate.step
RETURNING step.run_id, step.step, step.attempt_count
"""


class PointFinalizer(Protocol):
    """Acknowledged Qdrant mutations scoped strictly to one ``event_id``."""

    def set_ready(self, *, event_id: str) -> None:
        """Set ``ready=True`` on every point with this ``event_id`` and wait."""

    def delete_by_event_id(self, *, event_id: str) -> None:
        """Delete every point with this ``event_id`` across chunks and memories and wait."""


@dataclass(frozen=True)
class FinalizeOutcome:
    """Result of finalizing a run or handling a step failure."""

    status: str
    error: str | None = None


def next_latest_bus_msg_id(current: int | None, candidate: int | None) -> int:
    """Return the monotonic high-water bus id. Never moves backward or accepts null/negative."""
    if candidate is None or isinstance(candidate, bool) or not isinstance(candidate, int):
        raise ValueError("bus_msg_id must be a non-negative integer")
    if candidate < 0:
        raise ValueError("bus_msg_id must be a non-negative integer")
    if current is None or candidate > current:
        return candidate
    return current


def claim_retryable_step(
    connection: Connection,
    *,
    run_id: int,
    step: str,
    max_attempts: int = MAX_ATTEMPTS,
) -> ClaimedStep | None:
    """Claim a pending step whose predecessors are done and whose attempts remain under budget."""
    scope = connection.begin_nested() if connection.in_transaction() else connection.begin()
    try:
        row = (
            connection.execute(
                text(_CLAIM_RETRYABLE),
                {"run_id": run_id, "step": step, "max_attempts": max_attempts},
            )
            .mappings()
            .one_or_none()
        )
    except Exception:
        scope.rollback()
        logger.exception("claim failed", bus_msg_id=run_id, step=step)
        raise
    else:
        scope.commit()
    if row is None:
        logger.debug("step not claimed", bus_msg_id=run_id, step=step)
        return None
    claimed = ClaimedStep(
        run_id=int(row["run_id"]),
        step=str(row["step"]),
        attempt_count=int(row["attempt_count"]),
    )
    logger.info(
        "step claimed",
        bus_msg_id=claimed.run_id,
        step=claimed.step,
        attempt_count=claimed.attempt_count,
    )
    return claimed


def finalize_run(
    connection: Connection,
    *,
    run_id: int,
    points: PointFinalizer,
    _before_commit: Callable[[], None] | None = None,
) -> FinalizeOutcome:
    """Mark Qdrant points ``ready=True``, then commit ``done`` and advance ``latest_bus_msg_id``.

    Qdrant always runs first and waits for acknowledgement. If Qdrant fails,
    the PostgreSQL transaction does not run. If the process crashes between
    Qdrant acknowledgement and PostgreSQL commit, retrying this call safely
    sets ``ready=True`` again and commits once.
    """
    next_latest_bus_msg_id(None, run_id)
    run = _load_run(connection, run_id)
    if run is None:
        return FinalizeOutcome(status="not_found")
    event_id = str(run["event_id"])
    project_id = str(run["project_id"])
    if run["status"] == "done":
        logger.debug(
            "run already finalized",
            bus_msg_id=run_id,
            event_id=event_id,
            project_id=project_id,
            attempt_count=int(run["finalize_attempts"] or 0),
        )
        return FinalizeOutcome(status="done")
    if run["status"] != "accepted":
        return FinalizeOutcome(status="not_ready")
    if int(run["unfinished_predecessors"]) > 0:
        logger.debug(
            "finalize waiting on predecessor",
            bus_msg_id=run_id,
            event_id=event_id,
            project_id=project_id,
            attempt_count=int(run["finalize_attempts"] or 0),
        )
        return FinalizeOutcome(status="not_ready")

    try:
        points.set_ready(event_id=event_id)
    except StoreError:
        logger.exception(
            "finalize qdrant failed",
            bus_msg_id=run_id,
            event_id=event_id,
            project_id=project_id,
            attempt_count=int(run["finalize_attempts"] or 0),
        )
        return FinalizeOutcome(status="error", error="point was not acknowledged")

    scope = connection.begin_nested() if connection.in_transaction() else connection.begin()
    try:
        updated_step = connection.execute(
            text(
                "UPDATE delibero.ingest_step "
                "SET status = 'done', "
                "    attempt_count = CASE WHEN attempt_count = 0 THEN 1 ELSE attempt_count END "
                "WHERE run_id = :run_id AND step = 'finalize' AND status <> 'done' "
                "RETURNING attempt_count"
            ),
            {"run_id": run_id},
        ).scalar_one_or_none()
        connection.execute(
            text(
                "UPDATE delibero.ingest_run "
                "SET status = 'done', finished_at = now() "
                "WHERE bus_msg_id = :run_id AND status = 'accepted'"
            ),
            {"run_id": run_id},
        )
        connection.execute(
            text(
                "UPDATE delibero.project "
                "SET latest_bus_msg_id = :run_id "
                "WHERE project_id = :project_id "
                "  AND (latest_bus_msg_id IS NULL OR latest_bus_msg_id < :run_id)"
            ),
            {"project_id": project_id, "run_id": run_id},
        )
        if _before_commit is not None:
            _before_commit()
    except Exception:
        scope.rollback()
        logger.exception(
            "finalize commit failed",
            bus_msg_id=run_id,
            event_id=event_id,
            project_id=project_id,
            attempt_count=int(run["finalize_attempts"] or 0),
        )
        raise
    else:
        scope.commit()

    attempt_count = int(updated_step) if updated_step is not None else int(run["finalize_attempts"])
    logger.info(
        "run finalized",
        bus_msg_id=run_id,
        event_id=event_id,
        project_id=project_id,
        attempt_count=attempt_count,
    )
    return FinalizeOutcome(status="done")


def handle_step_failure(
    connection: Connection,
    *,
    run_id: int,
    step: str,
    error: str,
    points: PointFinalizer,
    max_attempts: int = MAX_ATTEMPTS,
) -> FinalizeOutcome:
    """Record a retryable failure (< 5 attempts) or terminally fail the run (>= 5 attempts).

    For attempts below ``max_attempts``, the step stays ``pending`` (retryable),
    the run stays ``accepted``, points remain, and ``latest_bus_msg_id`` stays
    unchanged. On the fifth failure (``attempt_count >= max_attempts``), Qdrant
    points are deleted by ``event_id`` first; only after acknowledgement does
    PostgreSQL mark the step and run ``failed`` and set ``finished_at``.
    """
    info = _load_step(connection, run_id, step)
    if info is None:
        return FinalizeOutcome(status="not_found")
    event_id = str(info["event_id"])
    project_id = str(info["project_id"])
    attempt_count = int(info["attempt_count"])

    if attempt_count < max_attempts:
        scope = connection.begin_nested() if connection.in_transaction() else connection.begin()
        try:
            connection.execute(
                text(
                    "UPDATE delibero.ingest_step "
                    "SET status = 'pending', last_error = :error "
                    "WHERE run_id = :run_id AND step = :step AND status <> 'done'"
                ),
                {"run_id": run_id, "step": step, "error": error},
            )
        except Exception:
            scope.rollback()
            logger.exception(
                "step failure record failed",
                bus_msg_id=run_id,
                event_id=event_id,
                project_id=project_id,
                attempt_count=attempt_count,
            )
            raise
        else:
            scope.commit()
        logger.warning(
            "step failure retryable",
            bus_msg_id=run_id,
            event_id=event_id,
            project_id=project_id,
            attempt_count=attempt_count,
            error=error,
        )
        return FinalizeOutcome(status="retryable", error=error)

    try:
        points.delete_by_event_id(event_id=event_id)
    except StoreError:
        logger.exception(
            "failed run deletion failed",
            bus_msg_id=run_id,
            event_id=event_id,
            project_id=project_id,
            attempt_count=attempt_count,
        )
        return FinalizeOutcome(status="delete_failed", error="point was not acknowledged")

    scope = connection.begin_nested() if connection.in_transaction() else connection.begin()
    try:
        connection.execute(
            text(
                "UPDATE delibero.ingest_step "
                "SET status = 'failed', last_error = :error "
                "WHERE run_id = :run_id AND step = :step AND status <> 'done'"
            ),
            {"run_id": run_id, "step": step, "error": error},
        )
        connection.execute(
            text(
                "UPDATE delibero.ingest_run "
                "SET status = 'failed', finished_at = now() "
                "WHERE bus_msg_id = :run_id AND status = 'accepted'"
            ),
            {"run_id": run_id},
        )
    except Exception:
        scope.rollback()
        logger.exception(
            "terminal failure commit failed",
            bus_msg_id=run_id,
            event_id=event_id,
            project_id=project_id,
            attempt_count=attempt_count,
        )
        raise
    else:
        scope.commit()
    logger.error(
        "run failed",
        bus_msg_id=run_id,
        event_id=event_id,
        project_id=project_id,
        attempt_count=attempt_count,
        error=error,
    )
    return FinalizeOutcome(status="failed", error=error)


def delete_failed_run_points(
    connection: Connection,
    *,
    run_id: int,
    points: PointFinalizer,
) -> None:
    """Idempotently delete Qdrant points for an already-failed run."""
    run = _load_run(connection, run_id)
    if run is None or run["status"] != "failed":
        return
    event_id = str(run["event_id"])
    project_id = str(run["project_id"])
    points.delete_by_event_id(event_id=event_id)
    logger.info(
        "failed run points deleted",
        bus_msg_id=run_id,
        event_id=event_id,
        project_id=project_id,
        attempt_count=int(run["finalize_attempts"] or 0),
    )


def _load_run(connection: Connection, run_id: int) -> Mapping[str, Any] | None:
    scope = None if connection.in_transaction() else connection.begin()
    try:
        row = (
            connection.execute(
                text(
                    "SELECT r.bus_msg_id, r.event_id, r.project_id, r.status, "
                    "COALESCE(f.attempt_count, 0) AS finalize_attempts, "
                    "(SELECT count(*) FROM delibero.ingest_step AS s "
                    " WHERE s.run_id = r.bus_msg_id "
                    "   AND s.step <> 'finalize' "
                    "   AND s.status <> 'done') AS unfinished_predecessors "
                    "FROM delibero.ingest_run AS r "
                    "LEFT JOIN delibero.ingest_step AS f "
                    "  ON f.run_id = r.bus_msg_id AND f.step = 'finalize' "
                    "WHERE r.bus_msg_id = :run_id"
                ),
                {"run_id": run_id},
            )
            .mappings()
            .one_or_none()
        )
    except Exception:
        if scope is not None:
            scope.rollback()
        logger.exception("finalize load failed", bus_msg_id=run_id)
        raise
    else:
        if scope is not None:
            scope.commit()
    return None if row is None else dict(row)


def _load_step(connection: Connection, run_id: int, step: str) -> Mapping[str, Any] | None:
    scope = None if connection.in_transaction() else connection.begin()
    try:
        row = (
            connection.execute(
                text(
                    "SELECT r.event_id, r.project_id, r.status AS run_status, "
                    "s.status AS step_status, s.attempt_count "
                    "FROM delibero.ingest_run AS r "
                    "JOIN delibero.ingest_step AS s "
                    "  ON s.run_id = r.bus_msg_id AND s.step = :step "
                    "WHERE r.bus_msg_id = :run_id"
                ),
                {"run_id": run_id, "step": step},
            )
            .mappings()
            .one_or_none()
        )
    except Exception:
        if scope is not None:
            scope.rollback()
        logger.exception("step load failed", bus_msg_id=run_id, step=step)
        raise
    else:
        if scope is not None:
            scope.commit()
    return None if row is None else dict(row)
