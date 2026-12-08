"""Poll the bus, accept each message, and orchestrate claimed ingest steps.

One process owns this loop. It never imports hot modules, never queries
producer tables, and never archives or deletes bus messages. A stored run sets
``delibero_accepted`` on that queue row so a later read skips it. Messages stay on
the bus until retention expires.
"""

from __future__ import annotations

import threading
from collections.abc import Callable, Mapping
from dataclasses import dataclass

from sqlalchemy.engine import Connection

from delibero.logging import get_logger
from delibero.pipeline.accept import ChunkPoints, accept_message
from delibero.pipeline.steps import (
    ClaimedStep,
    claim_next,
    mark_step_done,
    record_step_failure,
    release_claim,
)
from delibero.utils.bus import BusReader

logger = get_logger(__name__)

_MAX_PARALLEL_SESSIONS = 8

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


def _safe_id(value: object) -> str | int | None:
    if isinstance(value, bool) or value is None:
        return None
    if isinstance(value, int):
        return value
    if isinstance(value, str):
        return value.strip()
    return None
