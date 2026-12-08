"""Step handlers the process runs after it claims a step.

Vectorize, memory, and finalize call the existing step functions and Qdrant.
The worker has already set ``attempt_count`` to 1, and those functions claim
a step only when the count is still 0, so each handler releases that claim
before calling them. ``StepWaiting`` leaves the step pending. Delete is not
built, so that handler fails the step.
"""

from __future__ import annotations

from collections.abc import Mapping, Sequence

from sqlalchemy import Engine, text
from sqlalchemy.engine import Connection

from delibero.config import Settings
from delibero.logging import get_logger
from delibero.pipeline.finalize import finalize_run
from delibero.pipeline.memory.agent import PydanticAIMemoryCaller
from delibero.pipeline.memory.pipeline import write_memory
from delibero.pipeline.memory.types import MemoryCaller
from delibero.pipeline.steps import release_claim
from delibero.pipeline.vectorize.pipeline import TextClients, TextEmbedder, vectorize
from delibero.pipeline.worker import StepHandlers, StepWaiting
from delibero.utils.bus import BusReader
from delibero.utils.embeddings import LiteLLMTextEmbedder
from delibero.utils.qdrant.store import (
    MemoryPoint,
    QdrantCollections,
    QdrantFinalizeStore,
    QdrantTransport,
)
from delibero.utils.qdrant.transport import QdrantHttpTransport

logger = get_logger(__name__)


class Pipeline:
    """The handlers and the point store the process uses."""

    def __init__(self, handlers: StepHandlers, chunks: QdrantCollections) -> None:
        self.handlers = handlers
        self.chunks = chunks


def build_pipeline(
    settings: Settings,
    bus: BusReader,
    engine: Engine,
    *,
    transport: QdrantTransport | None = None,
    embedder: TextEmbedder | None = None,
    memory_caller: MemoryCaller | None = None,
) -> Pipeline:
    """Build handlers that read the bus message and write Qdrant."""
    if transport is None:
        client: QdrantTransport = QdrantHttpTransport(settings.qdrant_url)
    else:
        client = transport
    points = QdrantCollections(client)
    text_embedder = (
        embedder
        if embedder is not None
        else LiteLLMTextEmbedder(model_id=settings.embedding_model_id)
    )
    steps = _Steps(
        settings=settings,
        bus=bus,
        engine=engine,
        points=points,
        transport=client,
        embedder=text_embedder,
        memory_caller=memory_caller,
    )
    return Pipeline(
        handlers=StepHandlers(
            vectorize=steps.vectorize,
            memory=steps.memory,
            delete=steps.delete,
            finalize=steps.finalize,
        ),
        chunks=points,
    )


class _Steps:
    """One process's step functions. They share the Qdrant collections."""

    def __init__(
        self,
        *,
        settings: Settings,
        bus: BusReader,
        engine: Engine,
        points: QdrantCollections,
        transport: QdrantTransport,
        embedder: TextEmbedder,
        memory_caller: MemoryCaller | None,
    ) -> None:
        self._settings = settings
        self._bus = bus
        self._engine = engine
        self._points = points
        self._transport = transport
        self._embedder = embedder
        self._memory_caller = memory_caller

    def vectorize(self, run_id: int, step: str) -> None:
        """Embed the turn on the bus message and store the chunk point."""
        message = _message(self._bus, run_id)
        with self._engine.connect() as connection:
            release_claim(connection, run_id=run_id, step=step)
            vectorize(
                connection,
                [message],
                text=TextClients(
                    embedder=self._embedder,
                    model_id=self._settings.embedding_model_id,
                    prompt_version=self._settings.prompt_version,
                ),
                store=self._points,
            )
            _require_done(connection, run_id, step)

    def memory(self, run_id: int, step: str) -> None:
        """Write memories for the stored chunk, or wait for an earlier turn."""
        message = _message(self._bus, run_id)
        caller = self._caller()
        with self._engine.connect() as connection:
            release_claim(connection, run_id=run_id, step=step)
            outcome = write_memory(
                connection,
                message,
                caller=caller,
                embedder=self._embedder,
                chunks=self._points,
                memories=_MemoryPoints(self._points),
                model_id=self._settings.llm_model_id,
                prompt_version=self._settings.prompt_version,
            )
        if outcome.status == "waiting":
            raise StepWaiting()
        if outcome.status != "done":
            raise RuntimeError(outcome.error or "memory step failed")

    def delete(self, run_id: int, step: str) -> None:
        """Fail the step. Deletion is not built."""
        logger.debug("delete step rejected", bus_msg_id=run_id, step=step)
        raise RuntimeError("delete step is not implemented")

    def finalize(self, run_id: int, step: str) -> None:
        """Mark the event's points ready, or wait while a predecessor is open."""
        with self._engine.connect() as connection:
            outcome = finalize_run(
                connection,
                run_id=run_id,
                points=QdrantFinalizeStore(self._transport),
            )
        if outcome.status == "not_ready":
            raise StepWaiting()
        if outcome.status != "done":
            raise RuntimeError(outcome.error or "finalize step failed")
        logger.debug("finalize step finished", bus_msg_id=run_id, step=step)

    def _caller(self) -> MemoryCaller:
        if self._memory_caller is None:
            self._memory_caller = PydanticAIMemoryCaller(model_id=self._settings.llm_model_id)
        return self._memory_caller


class _MemoryPoints:
    """Memory writes and reads on the shared Qdrant collections."""

    def __init__(self, points: QdrantCollections) -> None:
        self._points = points

    def upsert(self, point: MemoryPoint) -> None:
        self._points.upsert_memory(point)

    def ready_session_memories(
        self,
        *,
        tenant_id: str,
        project_id: str,
        session_id: str,
    ) -> Sequence[MemoryPoint]:
        return self._points.ready_session_memories(
            tenant_id=tenant_id,
            project_id=project_id,
            session_id=session_id,
        )

    def browse_memories(
        self,
        *,
        tenant_id: str,
        project_id: str,
        limit: int = 20,
    ) -> Sequence[MemoryPoint]:
        return self._points.browse_memories(
            tenant_id=tenant_id,
            project_id=project_id,
            limit=limit,
        )


def _message(bus: BusReader, bus_msg_id: int) -> Mapping[str, object]:
    message = bus.fetch(bus_msg_id)
    if not isinstance(message, Mapping):
        raise RuntimeError("bus message is missing")
    return message


def _require_done(connection: Connection, run_id: int, step: str) -> None:
    status = connection.execute(
        text("SELECT status FROM delibero.ingest_step WHERE run_id = :run_id AND step = :step"),
        {"run_id": run_id, "step": step},
    ).scalar_one_or_none()
    if status != "done":
        raise RuntimeError(f"{step} step failed")
