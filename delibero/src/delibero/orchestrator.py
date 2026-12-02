"""Poll one bus message and dispatch the next eligible Delibero pipeline step."""

from __future__ import annotations

from collections.abc import Callable, Mapping
from typing import Protocol

from sqlalchemy import text
from sqlalchemy.engine import Connection

from ceho.logging import get_logger
from delibero.ingest import (
    ChunkPoints,
    ClaimedStep,
    accept_message,
    claim_next,
    record_step_failure,
)

logger = get_logger(__name__)

_VISIBILITY_SECONDS = 30


class BusReader(Protocol):
    """Read one retained event without archiving it."""

    def read(self, *, visibility_seconds: int) -> Mapping[str, object] | None:
        """Return one visible event, or ``None`` when the queue is empty."""


StepHandler = Callable[[Connection, ClaimedStep], None]


def run_iteration(
    connection: Connection,
    *,
    bus: BusReader,
    tenant_id: str,
    chunks: ChunkPoints,
    handlers: Mapping[str, StepHandler],
    should_stop: Callable[[], bool] | None = None,
) -> None:
    """Accept one message, then dispatch eligible steps until no work remains."""
    stop = should_stop or (lambda: False)
    if stop():
        return
    try:
        message = bus.read(visibility_seconds=_VISIBILITY_SECONDS)
    except Exception:
        logger.exception("bus read failed")
        return
    if message is not None:
        try:
            accept_message(connection, message, tenant_id=tenant_id, chunks=chunks)
        except Exception:
            logger.exception("message acceptance failed")
            return
    while not stop():
        claimed = claim_next(connection)
        if claimed is None:
            return
        handler = handlers.get(claimed.step)
        if handler is None:
            error = f"no handler registered for {claimed.step}"
            record_step_failure(connection, run_id=claimed.run_id, step=claimed.step, error=error)
            logger.error(
                "step dispatch failed", bus_msg_id=claimed.run_id, step=claimed.step, error=error
            )
            return
        try:
            handler(connection, claimed)
        except Exception as error:
            record_step_failure(
                connection,
                run_id=claimed.run_id,
                step=claimed.step,
                error=type(error).__name__,
            )
            logger.exception("step handler failed", bus_msg_id=claimed.run_id, step=claimed.step)
            return
        _mark_done(connection, claimed)
        logger.info("step done", bus_msg_id=claimed.run_id, step=claimed.step)


def reset_pending_attempts(connection: Connection) -> None:
    """Release work a stopped single worker had already claimed."""
    scope = connection.begin_nested() if connection.in_transaction() else connection.begin()
    try:
        connection.execute(
            text(
                "UPDATE delibero.ingest_step AS step "
                "SET attempt_count = 0 "
                "FROM delibero.ingest_run AS run "
                "WHERE step.run_id = run.bus_msg_id "
                "AND run.status = 'accepted' "
                "AND step.status = 'pending' "
                "AND step.attempt_count > 0"
            )
        )
    except Exception:
        scope.rollback()
        logger.exception("pending step reset failed")
        raise
    else:
        scope.commit()


def _mark_done(connection: Connection, claimed: ClaimedStep) -> None:
    scope = connection.begin_nested() if connection.in_transaction() else connection.begin()
    try:
        connection.execute(
            text(
                "UPDATE delibero.ingest_step "
                "SET status = 'done', last_error = NULL "
                "WHERE run_id = :run_id AND step = :step AND status = 'pending'"
            ),
            {"run_id": claimed.run_id, "step": claimed.step},
        )
    except Exception:
        scope.rollback()
        logger.exception("step completion failed", bus_msg_id=claimed.run_id, step=claimed.step)
        raise
    else:
        scope.commit()
