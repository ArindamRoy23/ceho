"""Poll the bus, accept each message, and orchestrate claimed ingest steps.

One process owns this loop. It never imports hot modules, never queries
producer tables, and never archives or deletes bus messages. A stored run sets
``delibero_accepted`` on that queue row so a later read skips it. Messages stay on
the bus until retention expires.
"""

from __future__ import annotations

import re
import threading
from collections.abc import Callable, Mapping
from dataclasses import dataclass
from typing import Protocol
from urllib.parse import urlparse

from sqlalchemy import Engine, text
from sqlalchemy.engine import Connection

from ceho.logging import get_logger
from delibero.db import create_database_engine
from delibero.ingest import (
    ChunkPoints,
    ClaimedStep,
    accept_message,
    claim_next,
    record_step_failure,
)

logger = get_logger(__name__)

_DEFAULT_VISIBILITY_TIMEOUT_SECONDS = 30
_MAX_PARALLEL_SESSIONS = 8
_QUEUE_NAME = re.compile(r"[A-Za-z0-9_]{1,47}")
_READ_SQL = """
WITH candidate AS (
    SELECT msg_id
    FROM {table}
    WHERE vt <= clock_timestamp()
      AND (message->>'delibero_accepted') IS DISTINCT FROM 'true'
    ORDER BY msg_id
    LIMIT 1
    FOR UPDATE SKIP LOCKED
)
UPDATE {table} AS queued
SET vt = clock_timestamp() + (:vt * interval '1 second'),
    read_ct = read_ct + 1
FROM candidate
WHERE queued.msg_id = candidate.msg_id
RETURNING queued.msg_id, queued.message
"""
_MARK_SQL = """
UPDATE {table}
SET message = message || '{{"delibero_accepted": true}}'::jsonb
WHERE msg_id = :msg_id
"""
_FETCH_SQL = """
SELECT msg_id, message
FROM {table}
WHERE msg_id = :msg_id
"""
_INDEX_SQL = """
CREATE INDEX IF NOT EXISTS {index}
ON {table} (msg_id)
WHERE (message->>'delibero_accepted') IS DISTINCT FROM 'true'
"""


class BusReader(Protocol):
    """Read at most one visible unaccepted message without archiving or deleting it."""

    def read_one(self) -> Mapping[str, object] | None:
        """Return one message mapping, or None when the queue has no visible message."""

    def fetch(self, bus_msg_id: int) -> Mapping[str, object] | None:
        """Return one stored message, including a row already marked accepted."""

    def mark_recorded(self, bus_msg_id: int) -> None:
        """Set ``delibero_accepted`` so a later read skips this message."""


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


class StepWaiting(Exception):
    """The step stays pending so a later poll can claim it."""


class PgmqBusReader:
    """Read one unaccepted pgmq message and never archive it.

    ``pgmq.read`` cannot skip a missing ``delibero_accepted`` flag, so this reads
    ``pgmq.q_<queue>`` directly. The oldest visible row whose flag is not true
    is hidden for the visibility timeout. ``mark_recorded`` sets the flag and
    leaves the row for retention.
    """

    def __init__(
        self,
        *,
        bus_url: str,
        database_url: str,
        visibility_timeout_seconds: int = _DEFAULT_VISIBILITY_TIMEOUT_SECONDS,
    ) -> None:
        queue_name, engine_url = _parse_bus_url(bus_url, database_url)
        if _QUEUE_NAME.fullmatch(queue_name) is None:
            raise ValueError("DELIBERO_BUS_URL must name a pgmq queue")
        table = f"pgmq.q_{queue_name}"
        self._vt = visibility_timeout_seconds
        self._engine: Engine = create_database_engine(engine_url)
        self._read_sql = _READ_SQL.format(table=table)
        self._fetch_sql = _FETCH_SQL.format(table=table)
        self._mark_sql = _MARK_SQL.format(table=table)
        self._index_sql = _INDEX_SQL.format(table=table, index=f"q_{queue_name}_unaccepted")
        self._indexed = False

    def read_one(self) -> Mapping[str, object] | None:
        """Read the oldest visible message that is not marked accepted."""
        with self._engine.begin() as connection:
            if not self._indexed:
                connection.execute(text(self._index_sql))
            row = connection.execute(text(self._read_sql), {"vt": self._vt}).mappings().first()
        self._indexed = True
        if row is None:
            return None
        raw = row["message"]
        if not isinstance(raw, Mapping):
            return {"bus_msg_id": int(row["msg_id"]), "payload": None}
        message = dict(raw)
        message["bus_msg_id"] = int(row["msg_id"])
        return message

    def fetch(self, bus_msg_id: int) -> Mapping[str, object] | None:
        """Return one stored message, including a row already marked accepted."""
        with self._engine.begin() as connection:
            row = (
                connection.execute(text(self._fetch_sql), {"msg_id": bus_msg_id}).mappings().first()
            )
        if row is None:
            logger.debug("bus message missing", bus_msg_id=bus_msg_id)
            return None
        raw = row["message"]
        if not isinstance(raw, Mapping):
            return {"bus_msg_id": int(row["msg_id"]), "payload": None}
        message = dict(raw)
        message["bus_msg_id"] = int(row["msg_id"])
        logger.debug("bus message fetched", bus_msg_id=bus_msg_id)
        return message

    def mark_recorded(self, bus_msg_id: int) -> None:
        """Set ``delibero_accepted`` on one queue row without archiving it."""
        with self._engine.begin() as connection:
            result = connection.execute(text(self._mark_sql), {"msg_id": bus_msg_id})
        if int(result.rowcount or 0):
            logger.debug("bus message recorded", bus_msg_id=bus_msg_id)
        else:
            logger.debug("bus message missing", bus_msg_id=bus_msg_id)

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
        _accept_and_mark(
            connection,
            message,
            bus=bus,
            tenant_id=tenant_id,
            chunks=chunks,
        )

    while stop_event is None or not stop_event.is_set():
        wave = _claim_wave(connection, stop_event)
        if not wave:
            break
        finished = _dispatch_wave(connection, wave, handlers, tenant_id)
        if finished == 0:
            break
        did_work = True

    return did_work


def _accept_and_mark(
    connection: Connection,
    message: Mapping[str, object],
    *,
    bus: BusReader,
    tenant_id: str,
    chunks: ChunkPoints,
) -> None:
    """Store one message, then mark that queue row so the next read skips it."""
    recorded = False

    def _note_recorded() -> None:
        nonlocal recorded
        recorded = True

    try:
        accept_message(
            connection,
            message,
            tenant_id=tenant_id,
            chunks=chunks,
            on_recorded=_note_recorded,
        )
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
        return
    if not recorded:
        return
    bus_msg_id = message.get("bus_msg_id")
    if isinstance(bus_msg_id, bool) or not isinstance(bus_msg_id, int):
        return
    try:
        bus.mark_recorded(bus_msg_id)
    except Exception as error:
        logger.warning(
            "bus record mark failed",
            bus_msg_id=bus_msg_id,
            tenant_id=tenant_id,
            error=type(error).__name__,
        )


def _claim_wave(
    connection: Connection,
    stop_event: threading.Event | None,
) -> list[ClaimedStep]:
    """Claim one idle session head, up to the parallel cap."""
    wave: list[ClaimedStep] = []
    while len(wave) < _MAX_PARALLEL_SESSIONS:
        if stop_event is not None and stop_event.is_set():
            break
        claimed = claim_next(connection)
        if claimed is None:
            break
        wave.append(claimed)
    return wave


def _dispatch_wave(
    connection: Connection,
    wave: list[ClaimedStep],
    handlers: StepHandlers,
    tenant_id: str,
) -> int:
    """Run one claimed step on this connection, or one thread per session.

    Returns how many steps finished. Zero means every step is waiting.
    """
    if len(wave) == 1:
        waiting = _run_claimed(connection, wave[0], handlers, tenant_id)
        return 0 if waiting else 1
    outcomes: list[bool] = []
    failures: list[BaseException] = []

    def run(claimed: ClaimedStep) -> None:
        try:
            with connection.engine.connect() as local:
                outcomes.append(_run_claimed(local, claimed, handlers, tenant_id))
        except Exception as error:
            failures.append(error)

    threads = [threading.Thread(target=run, args=(claimed,)) for claimed in wave]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join()
    if failures:
        raise failures[0]
    return sum(1 for step_waiting in outcomes if not step_waiting)


def _run_claimed(
    connection: Connection,
    claimed: ClaimedStep,
    handlers: StepHandlers,
    tenant_id: str,
) -> bool:
    """Run one claimed step. Return True when it stays pending for a later poll."""
    try:
        handler = handlers.for_step(claimed.step)
        handler(claimed.run_id, claimed.step)
    except StepWaiting:
        release_claim(connection, run_id=claimed.run_id, step=claimed.step)
        logger.debug(
            "step waiting",
            bus_msg_id=claimed.run_id,
            step=claimed.step,
            tenant_id=tenant_id,
        )
        return True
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
        return False
    mark_step_done(connection, run_id=claimed.run_id, step=claimed.step)
    logger.info(
        "step done",
        bus_msg_id=claimed.run_id,
        step=claimed.step,
        tenant_id=tenant_id,
    )
    return False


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
