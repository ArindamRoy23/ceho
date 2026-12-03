"""Poll the bus, accept each message, and orchestrate claimed ingest steps.

One process owns this loop. It never imports hot modules, never queries
producer tables, and never archives or deletes bus messages. Messages stay on
the bus until retention expires.
"""

from __future__ import annotations

import threading
from collections.abc import Callable, Mapping
from dataclasses import dataclass
from typing import Protocol
from urllib.parse import urlparse

from sqlalchemy import Engine, text
from sqlalchemy.engine import Connection

from ceho.logging import get_logger
from delibero.db import create_database_engine
from delibero.ingest import ChunkPoints, accept_message, claim_next, record_step_failure

logger = get_logger(__name__)

_DEFAULT_VISIBILITY_TIMEOUT_SECONDS = 30


class BusReader(Protocol):
    """Read at most one visible message without archiving or deleting it."""

    def read_one(self) -> Mapping[str, object] | None:
        """Return one message mapping, or None when the queue has no visible message."""


StepHandler = Callable[[int, str], None]


@dataclass(frozen=True)
class StepHandlers:
    """Handlers invoked for each pipeline step after ``new``."""

    vectorize: StepHandler
    memory: StepHandler
    delete: StepHandler
    finalize: StepHandler

    def for_step(self, step: str) -> StepHandler:
        """Return the handler for ``step`` or raise ``KeyError``."""
        mapping: dict[str, StepHandler] = {
            "vectorize": self.vectorize,
            "memory": self.memory,
            "delete": self.delete,
            "finalize": self.finalize,
        }
        return mapping[step]


class NoChunks:
    """Fallback chunk reader before the real point store is wired."""

    def quote_for_turn(self, *, session_id: str, turn_id: str) -> str | None:
        return None


def noop_handlers() -> StepHandlers:
    """Return placeholder handlers until the step handlers are registered."""

    def _noop(run_id: int, step: str) -> None:
        logger.debug("step handler noop", bus_msg_id=run_id, step=step)

    return StepHandlers(vectorize=_noop, memory=_noop, delete=_noop, finalize=_noop)


class PgmqBusReader:
    """Read one message from pgmq with a visibility timeout and never archive it."""

    def __init__(
        self,
        *,
        bus_url: str,
        database_url: str,
        visibility_timeout_seconds: int = _DEFAULT_VISIBILITY_TIMEOUT_SECONDS,
    ) -> None:
        queue_name, engine_url = _parse_bus_url(bus_url, database_url)
        self._queue_name = queue_name
        self._vt = visibility_timeout_seconds
        self._engine: Engine = create_database_engine(engine_url)

    def read_one(self) -> Mapping[str, object] | None:
        """Read one visible pgmq message without archiving or deleting it."""
        with self._engine.begin() as connection:
            row = (
                connection.execute(
                    text("SELECT msg_id, message FROM pgmq.read(:queue, :vt, 1)"),
                    {"queue": self._queue_name, "vt": self._vt},
                )
                .mappings()
                .first()
            )
        if row is None:
            return None
        raw = row["message"]
        if not isinstance(raw, Mapping):
            return {"bus_msg_id": int(row["msg_id"]), "payload": None}
        message = dict(raw)
        message["bus_msg_id"] = int(row["msg_id"])
        return message

    def close(self) -> None:
        """Dispose the bus engine."""
        self._engine.dispose()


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


def run_iteration(
    connection: Connection,
    *,
    bus: BusReader,
    tenant_id: str,
    chunks: ChunkPoints,
    handlers: StepHandlers,
    stop_event: threading.Event | None = None,
) -> bool:
    """Read one bus message, accept it, then claim and dispatch pending steps until none remain.

    Returns whether any message was read or any step was claimed.
    """
    did_work = False
    try:
        message = bus.read_one()
    except Exception as error:
        logger.error("bus read failed", tenant_id=tenant_id, error=type(error).__name__)
        message = None

    if message is not None:
        did_work = True
        try:
            accept_message(connection, message, tenant_id=tenant_id, chunks=chunks)
        except Exception as error:
            logger.error(
                "message accept failed",
                bus_msg_id=_safe_id(message.get("bus_msg_id")),
                event_id=_safe_id(message.get("event_id")),
                event_type=_safe_id(message.get("event_type")),
                project_id=_safe_id(message.get("project_id")),
                tenant_id=tenant_id,
                error=type(error).__name__,
            )

    while stop_event is None or not stop_event.is_set():
        claimed = claim_next(connection)
        if claimed is None:
            break
        did_work = True
        try:
            handler = handlers.for_step(claimed.step)
            handler(claimed.run_id, claimed.step)
        except Exception as error:
            reason = str(error).strip() or type(error).__name__
            record_step_failure(
                connection,
                run_id=claimed.run_id,
                step=claimed.step,
                error=reason,
            )
            logger.error(
                "step handler failed",
                bus_msg_id=claimed.run_id,
                step=claimed.step,
                tenant_id=tenant_id,
                error=reason,
            )
            continue
        mark_step_done(connection, run_id=claimed.run_id, step=claimed.step)
        logger.info(
            "step done",
            bus_msg_id=claimed.run_id,
            step=claimed.step,
            tenant_id=tenant_id,
        )

    return did_work


def _parse_bus_url(bus_url: str, database_url: str) -> tuple[str, str]:
    parsed = urlparse(bus_url)
    if parsed.scheme == "pgmq":
        queue = (parsed.netloc or parsed.path.lstrip("/")).strip()
        if not queue:
            raise ValueError("DELIBERO_BUS_URL must name a pgmq queue")
        return queue, database_url
    queue = parsed.path.lstrip("/").split("/")[-1].strip() or "ceho"
    return queue, bus_url


def _safe_id(value: object) -> str | int | None:
    if isinstance(value, bool) or value is None:
        return None
    if isinstance(value, int):
        return value
    if isinstance(value, str):
        return value.strip()
    return None
