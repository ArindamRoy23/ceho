"""Claim an ingest step and record what happened to that row.

This is the only module that updates ``ingest_step`` for claim, release,
reset, failure, and the worker's done mark. Finalize still writes the run
and the finalize step when a run finishes.
"""

from __future__ import annotations

from dataclasses import dataclass

from sqlalchemy import text
from sqlalchemy.engine import Connection

from delibero.logging import get_logger

logger = get_logger(__name__)

_STEP_RANK = {
    "new": 0,
    "vectorize": 1,
    "delete": 1,
    "memory": 2,
    "finalize": 3,
}
_RANK_SQL = (
    "CASE {column} "
    "WHEN 'new' THEN 0 "
    "WHEN 'vectorize' THEN 1 "
    "WHEN 'delete' THEN 1 "
    "WHEN 'memory' THEN 2 "
    "WHEN 'finalize' THEN 3 "
    "ELSE 9 END"
)
_CLAIM = f"""
WITH candidate AS (
    SELECT s.run_id, s.step
    FROM delibero.ingest_step AS s
    JOIN delibero.ingest_run AS r ON r.bus_msg_id = s.run_id
    WHERE r.status = 'accepted'
      AND s.status = 'pending'
      AND s.attempt_count = 0
      AND (CAST(:run_id AS bigint) IS NULL OR s.run_id = CAST(:run_id AS bigint))
      AND (CAST(:step AS text) IS NULL OR s.step = CAST(:step AS text))
      AND NOT EXISTS (
          SELECT 1
          FROM delibero.ingest_step AS earlier
          WHERE earlier.run_id = s.run_id
            AND earlier.status <> 'done'
            AND {_RANK_SQL.format(column="earlier.step")}
                < {_RANK_SQL.format(column="s.step")}
      )
      AND (
          CAST(:ordered AS boolean) IS NOT TRUE
          OR (
              NOT EXISTS (
                  SELECT 1
                  FROM delibero.ingest_run AS earlier_run
                  JOIN delibero.ingest_step AS earlier_step
                    ON earlier_step.run_id = earlier_run.bus_msg_id
                  WHERE earlier_run.project_id = r.project_id
                    AND earlier_run.session_id IS NOT DISTINCT FROM r.session_id
                    AND earlier_run.bus_msg_id < s.run_id
                    AND earlier_run.status = 'accepted'
                    AND earlier_step.status <> 'done'
              )
              AND (
                  s.step <> 'finalize'
                  OR NOT EXISTS (
                      SELECT 1
                      FROM delibero.ingest_run AS older_run
                      JOIN delibero.ingest_step AS older_step
                        ON older_step.run_id = older_run.bus_msg_id
                      WHERE older_run.project_id = r.project_id
                        AND older_run.bus_msg_id < s.run_id
                        AND older_run.status = 'accepted'
                        AND older_step.status <> 'done'
                  )
              )
          )
      )
    ORDER BY s.run_id, {_RANK_SQL.format(column="s.step")}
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


@dataclass(frozen=True)
class ClaimedStep:
    """The one pending step a worker won."""

    run_id: int
    step: str
    attempt_count: int


def claim_next(connection: Connection) -> ClaimedStep | None:
    """Claim the next pending step whose predecessor is done.

    The status stays ``pending``. ``attempt_count`` moving from 0 to 1 is what
    stops a second worker. The allowed statuses have no claimed value. A later
    run of the same session waits while an earlier accepted run still has a
    step that is not ``done``. ``finalize`` also waits while any older accepted
    run in the same project has a step that is not ``done``.
    """
    return _claim(connection, run_id=None, step=None, ordered=True)


def claim_step(connection: Connection, *, run_id: int, step: str) -> ClaimedStep | None:
    """Claim one step when it is the next pending step of an accepted run."""
    if step not in _STEP_RANK:
        logger.debug("step not claimed", bus_msg_id=run_id, step=step)
        return None
    return _claim(connection, run_id=run_id, step=step, ordered=False)


def record_step_failure(
    connection: Connection,
    *,
    run_id: int,
    step: str,
    error: str,
) -> None:
    """Mark one pending step failed and leave the run accepted.

    The attempt budget that turns this into a failed run belongs to finalize.
    ``latest_bus_msg_id`` is not updated.
    """
    scope = connection.begin_nested() if connection.in_transaction() else connection.begin()
    try:
        updated = connection.execute(
            text(
                "UPDATE delibero.ingest_step "
                "SET status = 'failed', last_error = :error "
                "WHERE run_id = :run_id AND step = :step AND status = 'pending'"
            ),
            {"run_id": run_id, "step": step, "error": error},
        )
    except Exception:
        scope.rollback()
        logger.exception("step failed", bus_msg_id=run_id, step=step)
        raise
    else:
        scope.commit()
    if updated.rowcount:
        logger.error("step failed", bus_msg_id=run_id, step=step, error=error)


def reset_stale_claims(connection: Connection) -> int:
    """Reset leftover ``attempt_count`` to 0 for pending steps of accepted runs on startup."""
    scope = connection.begin_nested() if connection.in_transaction() else connection.begin()
    try:
        result = connection.execute(
            text(
                "UPDATE delibero.ingest_step AS s "
                "SET attempt_count = 0 "
                "FROM delibero.ingest_run AS r "
                "WHERE r.bus_msg_id = s.run_id "
                "  AND r.status = 'accepted' "
                "  AND s.status = 'pending' "
                "  AND s.attempt_count > 0"
            )
        )
    except Exception:
        scope.rollback()
        logger.exception("stale claim reset failed")
        raise
    else:
        scope.commit()
    count = int(result.rowcount or 0)
    if count:
        logger.warning("stale claims reset", count=count)
    else:
        logger.debug("stale claims checked", count=0)
    return count


def release_claim(connection: Connection, *, run_id: int, step: str) -> None:
    """Put a pending step's ``attempt_count`` back to 0 so a later poll can claim it."""
    scope = connection.begin_nested() if connection.in_transaction() else connection.begin()
    try:
        connection.execute(
            text(
                "UPDATE delibero.ingest_step "
                "SET attempt_count = 0 "
                "WHERE run_id = :run_id AND step = :step AND status = 'pending'"
            ),
            {"run_id": run_id, "step": step},
        )
    except Exception:
        scope.rollback()
        logger.exception("step claim release failed", bus_msg_id=run_id, step=step)
        raise
    else:
        scope.commit()
    logger.debug("step claim released", bus_msg_id=run_id, step=step)


def mark_step_done(connection: Connection, *, run_id: int, step: str) -> None:
    """Mark one pending step ``done`` without touching metadata or ``latest_bus_msg_id``."""
    scope = connection.begin_nested() if connection.in_transaction() else connection.begin()
    try:
        connection.execute(
            text(
                "UPDATE delibero.ingest_step "
                "SET status = 'done' "
                "WHERE run_id = :run_id AND step = :step AND status = 'pending'"
            ),
            {"run_id": run_id, "step": step},
        )
    except Exception:
        scope.rollback()
        logger.exception("step done update failed", bus_msg_id=run_id, step=step)
        raise
    else:
        scope.commit()


def _claim(
    connection: Connection,
    *,
    run_id: int | None,
    step: str | None,
    ordered: bool,
) -> ClaimedStep | None:
    scope = connection.begin_nested() if connection.in_transaction() else connection.begin()
    try:
        row = (
            connection.execute(
                text(_CLAIM),
                {"run_id": run_id, "step": step, "ordered": ordered},
            )
            .mappings()
            .one_or_none()
        )
    except Exception:
        scope.rollback()
        logger.exception("step failed", bus_msg_id=run_id, step=step or "")
        raise
    else:
        scope.commit()
    if row is None:
        logger.debug("step not claimed", bus_msg_id=run_id, step=step or "")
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
