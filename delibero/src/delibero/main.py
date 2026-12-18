"""Process entrypoint. It configures logging, checks the database, and runs the poll loop."""

from __future__ import annotations

import signal
import threading
from collections.abc import Mapping
from types import FrameType

from sqlalchemy import Engine

from delibero.config import ConfigurationError, Settings, process_environment
from delibero.logging import LoggingConfigurationError, configure, get_logger
from delibero.pipeline.accept import ChunkPoints
from delibero.pipeline.handlers import build_pipeline
from delibero.pipeline.steps import reset_stale_claims
from delibero.pipeline.worker import StepHandlers, run_iteration
from delibero.topic.run.agents import PydanticEditor, PydanticRouter
from delibero.topic.run.memories import QdrantMemorySource
from delibero.topic.run.poller import poll_tenant
from delibero.utils.bus import BusReader, PgmqBusReader
from delibero.utils.db import create_database_engine, database_reachable
from delibero.utils.qdrant.transport import QdrantHttpTransport

logger = get_logger(__name__)


def run(
    environment: Mapping[str, str] | None = None,
    *,
    bus: BusReader | None = None,
    chunks: ChunkPoints | None = None,
    handlers: StepHandlers | None = None,
    stop_event: threading.Event | None = None,
    max_iterations: int | None = None,
) -> int:
    """Start the process, reset stale claims, and poll until stopped.

    Logging is configured before settings are read and before the engine is
    opened. An unknown ``LOG_LEVEL`` exits before either of those. This
    function does not listen on a socket and does not create tables.
    """
    source = process_environment(environment)
    try:
        configure(source)
    except LoggingConfigurationError:
        return 1
    try:
        settings = Settings.from_environment(source)
    except ConfigurationError as error:
        logger.critical("process exiting", error=str(error))
        return 1

    engine = create_database_engine(settings.database_url)
    owned_bus: PgmqBusReader | None = None
    try:
        if not database_reachable(engine):
            logger.critical("process exiting", error="database unreachable")
            return 1

        stop = stop_event if stop_event is not None else _install_stop_signals()
        if bus is None:
            owned_bus = PgmqBusReader(
                bus_url=settings.bus_url,
                database_url=settings.database_url,
            )
            reader: BusReader = owned_bus
        else:
            reader = bus

        pipeline = build_pipeline(settings, reader, engine)
        chunk_port: ChunkPoints = chunks if chunks is not None else pipeline.chunks
        step_handlers: StepHandlers = handlers if handlers is not None else pipeline.handlers

        logger.info("process ready", tenant_id=settings.tenant_id)

        if not stop.is_set():
            with engine.connect() as connection:
                reset_stale_claims(connection)

        iterations = 0
        topic_clients: tuple[PydanticRouter, PydanticEditor, QdrantMemorySource] | None = None
        while not stop.is_set():
            if max_iterations is not None and iterations >= max_iterations:
                break
            with engine.connect() as connection:
                did_work = run_iteration(
                    connection,
                    bus=reader,
                    tenant_id=settings.tenant_id,
                    chunks=chunk_port,
                    handlers=step_handlers,
                    stop_event=stop,
                )
            if stop.is_set():
                break
            topic_clients = _poll_topics(engine, settings, topic_clients)
            iterations += 1
            if max_iterations is not None and iterations >= max_iterations:
                break
            if not did_work and not stop.is_set():
                stop.wait(settings.poll_interval_seconds)

        logger.info("process stopped", tenant_id=settings.tenant_id)
        return 0
    finally:
        if owned_bus is not None:
            owned_bus.close()
        engine.dispose()


def _install_stop_signals() -> threading.Event:
    stop = threading.Event()
    if threading.current_thread() is not threading.main_thread():
        return stop

    def _handle_signal(signum: int, frame: FrameType | None) -> None:
        stop.set()

    signal.signal(signal.SIGINT, _handle_signal)
    signal.signal(signal.SIGTERM, _handle_signal)
    return stop


def _poll_topics(
    engine: Engine,
    settings: Settings,
    clients: tuple[PydanticRouter, PydanticEditor, QdrantMemorySource] | None,
) -> tuple[PydanticRouter, PydanticEditor, QdrantMemorySource] | None:
    """Run one topic pass. A failure is logged and does not stop the ingest loop."""
    try:
        ready = clients
        if ready is None:
            ready = (
                PydanticRouter(settings.llm_model_id, database_url=settings.database_url),
                PydanticEditor(settings.llm_model_id, database_url=settings.database_url),
                QdrantMemorySource(QdrantHttpTransport(settings.qdrant_url)),
            )
        router, editor, memories = ready
        poll_tenant(
            engine,
            tenant_id=settings.tenant_id,
            quiet_seconds=settings.topic_quiet_seconds,
            char_budget=settings.topic_input_char_budget,
            memories=memories,
            router=router,
            editor=editor,
        )
    except Exception:
        logger.exception("topic poll failed")
        return clients
    return ready


def main() -> None:
    """Run from the console script."""
    raise SystemExit(run())
