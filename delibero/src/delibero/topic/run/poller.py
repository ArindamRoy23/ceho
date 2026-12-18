"""The topic poller. It is not an ingest step. It writes the fingerprint last."""

from __future__ import annotations

from collections.abc import Callable, Mapping, Sequence
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timezone

from sqlalchemy import Engine
from sqlalchemy.engine import Connection

from delibero.logging import get_logger
from delibero.topic.catalog.budget import slice_memories
from delibero.topic.catalog.packet import catalog_for, router_prompt
from delibero.topic.catalog.routing import Assignment, merge_routes
from delibero.topic.catalog.selection import quiet_elapsed, select_delta, target_bus_id
from delibero.topic.run.clock import format_timestamp
from delibero.topic.run.editor import edit_topic
from delibero.topic.store.lease import AdvisoryLease
from delibero.topic.store.queries import (
    ProjectGate,
    ProjectState,
    fail_run,
    fail_running,
    finish_run,
    insert_run,
    insert_topic,
    load_gate,
    load_state,
    project_ids_for_tenant,
)
from delibero.topic.types import (
    EditorCaller,
    MemorySource,
    RouteError,
    RouterCaller,
    SessionMemory,
)

logger = get_logger(__name__)

_MAX_EDITORS = 4


def poll_tenant(
    engine: Engine,
    *,
    tenant_id: str,
    quiet_seconds: float,
    char_budget: int,
    memories: MemorySource,
    router: RouterCaller,
    editor: EditorCaller,
    now: datetime | None = None,
) -> None:
    """Poll every project for this tenant. One project's failure leaves the others running."""
    moment = now if now is not None else datetime.now(timezone.utc)
    with engine.connect() as connection:
        project_ids = project_ids_for_tenant(connection, tenant_id)
    for project_id in project_ids:
        _poll_one(
            engine,
            project_id=project_id,
            tenant_id=tenant_id,
            quiet_seconds=quiet_seconds,
            char_budget=char_budget,
            memories=memories,
            router=router,
            editor=editor,
            now=moment,
        )


def _poll_one(
    engine: Engine,
    *,
    project_id: str,
    tenant_id: str,
    quiet_seconds: float,
    char_budget: int,
    memories: MemorySource,
    router: RouterCaller,
    editor: EditorCaller,
    now: datetime,
) -> None:
    try:
        with engine.connect() as connection:
            gate = load_gate(connection, project_id)
    except Exception:
        logger.exception("topic run failed", project_id=project_id)
        return
    target = _target_if_ready(gate, tenant_id=tenant_id, now=now, quiet_seconds=quiet_seconds)
    if gate is None or target is None:
        logger.debug("topic run waiting", project_id=project_id, bus_msg_id=target or 0)
        return
    try:
        listed = memories.memories_for(
            tenant_id=tenant_id,
            project_id=project_id,
            after_bus_msg_id=gate.fingerprint,
            through_bus_msg_id=target,
        )
    except Exception:
        logger.exception("topic memories failed", project_id=project_id)
        return
    try:
        poll_project(
            engine,
            project_id=project_id,
            tenant_id=tenant_id,
            memories=listed,
            now=now,
            quiet_seconds=quiet_seconds,
            char_budget=char_budget,
            router=router,
            editor=editor,
        )
    except Exception:
        logger.exception("topic run failed", project_id=project_id)


def _target_if_ready(
    gate: ProjectGate | None,
    *,
    tenant_id: str,
    now: datetime,
    quiet_seconds: float,
) -> int | None:
    if gate is None or gate.tenant_id != tenant_id:
        return None
    target = target_bus_id(gate.marks)
    if target is None or (gate.fingerprint is not None and target <= gate.fingerprint):
        return None
    if not quiet_elapsed(gate.marks, now=now, quiet_seconds=quiet_seconds):
        return None
    return target


def poll_project(
    engine: Engine,
    *,
    project_id: str,
    tenant_id: str,
    memories: Sequence[SessionMemory],
    now: datetime,
    quiet_seconds: float,
    char_budget: int,
    router: RouterCaller,
    editor: EditorCaller,
    on_before_finish: Callable[[], None] | None = None,
) -> None:
    """Run one pass when the project is quiet and the target is ahead of the fingerprint."""
    with engine.connect() as connection:
        with AdvisoryLease(connection, f"project:{project_id}"):
            _poll_locked(
                engine,
                connection,
                project_id=project_id,
                tenant_id=tenant_id,
                memories=memories,
                now=now,
                quiet_seconds=quiet_seconds,
                char_budget=char_budget,
                router=router,
                editor=editor,
                on_before_finish=on_before_finish,
            )


def _poll_locked(
    engine: Engine,
    connection: Connection,
    *,
    project_id: str,
    tenant_id: str,
    memories: Sequence[SessionMemory],
    now: datetime,
    quiet_seconds: float,
    char_budget: int,
    router: RouterCaller,
    editor: EditorCaller,
    on_before_finish: Callable[[], None] | None,
) -> None:
    with connection.begin():
        state = load_state(connection, project_id)
    if state is None or state.tenant_id != tenant_id:
        logger.debug("topic run waiting", project_id=project_id)
        return
    target = target_bus_id(state.marks)
    if target is None or (state.fingerprint is not None and target <= state.fingerprint):
        logger.debug("topic run waiting", project_id=project_id, bus_msg_id=target or 0)
        return
    if not quiet_elapsed(state.marks, now=now, quiet_seconds=quiet_seconds):
        logger.debug("topic run waiting", project_id=project_id, bus_msg_id=target)
        return
    delta = select_delta(
        memories,
        tenant_id=tenant_id,
        project_id=project_id,
        fingerprint=state.fingerprint,
        target=target,
    )
    logger.debug(
        "topic delta selected",
        project_id=project_id,
        bus_msg_id=target,
        memory_count=len(delta),
    )
    if not delta:
        logger.debug("topic delta empty", project_id=project_id, bus_msg_id=target)
        return
    assignments = _route(state, delta, target, router, char_budget)
    if assignments is None:
        return
    if not assignments:
        _finish_empty(connection, state, target)
        return
    run_id, resolved = _open_run(connection, state, assignments)
    ok = _edit_all(
        engine,
        state=state,
        assignments=resolved,
        delta=delta,
        editor=editor,
        char_budget=char_budget,
        now=format_timestamp(now),
        topic_run_id=run_id,
    )
    if not ok:
        with connection.begin():
            fail_run(connection, run_id)
        logger.error(
            "topic run failed",
            topic_run_id=run_id,
            project_id=project_id,
            error="editor did not commit",
        )
        return
    if on_before_finish is not None:
        on_before_finish()
    with connection.begin():
        finish_run(connection, run_id=run_id, fingerprint=target)
    logger.info(
        "topic run finished",
        topic_run_id=run_id,
        project_id=project_id,
        bus_msg_id=target,
    )


def _route(
    state: ProjectState,
    delta: Sequence[SessionMemory],
    target: int,
    router: RouterCaller,
    char_budget: int,
) -> list[Assignment] | None:
    refs = list(state.topics)
    catalog = catalog_for(state.mode, refs)
    slices: list[tuple[Mapping[str, object], list[str]]] = []
    for group in slice_memories(delta, char_budget):
        prompt = router_prompt(
            mode=state.mode,
            target_fingerprint=target,
            catalog=catalog,
            memories=group,
        )
        raw = _call_router(router, prompt, state.project_id)
        if raw is None:
            return None
        slices.append((raw, [memory.memory_id for memory in group]))
    try:
        return merge_routes(slices, mode=state.mode, catalog=catalog, stored=refs)
    except RouteError as error:
        logger.error("topic route failed", project_id=state.project_id, error=str(error))
        return None


def _call_router(router: RouterCaller, prompt: str, project_id: str) -> Mapping[str, object] | None:
    try:
        raw = router.route(prompt)
    except Exception:
        logger.exception("topic route failed", project_id=project_id)
        return None
    if not isinstance(raw, Mapping):
        logger.error("topic route failed", project_id=project_id, error="routing is invalid")
        return None
    return raw


def _finish_empty(connection: Connection, state: ProjectState, target: int) -> None:
    with connection.begin():
        fail_running(connection, state.project_id)
        run_id = insert_run(
            connection,
            project_id=state.project_id,
            status="done",
            routing=[],
            fingerprint=target,
        )
    logger.info(
        "topic run finished",
        topic_run_id=run_id,
        project_id=state.project_id,
        bus_msg_id=target,
    )


def _open_run(
    connection: Connection,
    state: ProjectState,
    assignments: Sequence[Assignment],
) -> tuple[str, list[Assignment]]:
    resolved: list[Assignment] = []
    with connection.begin():
        fail_running(connection, state.project_id)
        for assignment in assignments:
            resolved.append(_materialize(connection, state, assignment))
        run_id = insert_run(
            connection,
            project_id=state.project_id,
            status="running",
            routing=[item.as_json() for item in resolved],
            fingerprint=None,
        )
    logger.info("topic run started", topic_run_id=run_id, project_id=state.project_id)
    return run_id, resolved


def _materialize(
    connection: Connection,
    state: ProjectState,
    assignment: Assignment,
) -> Assignment:
    if assignment.route != "route_to_new":
        return assignment
    subject = assignment.subject or ""
    topic_id = insert_topic(
        connection,
        project_id=state.project_id,
        tenant_id=state.tenant_id,
        subject=subject,
        origin="agent",
    )
    logger.info("topic created", topic_id=topic_id, project_id=state.project_id, origin="agent")
    return Assignment(
        route="route_to_existing",
        topic_id=topic_id,
        memory_ids=assignment.memory_ids,
    )


def _edit_all(
    engine: Engine,
    *,
    state: ProjectState,
    assignments: Sequence[Assignment],
    delta: Sequence[SessionMemory],
    editor: EditorCaller,
    char_budget: int,
    now: str,
    topic_run_id: str,
) -> bool:
    by_id = {memory.memory_id: memory for memory in delta}
    jobs = [_job(assignment, by_id) for assignment in assignments]
    if len(jobs) == 1:
        with engine.connect() as connection:
            return _edit_job(connection, state, jobs[0], editor, char_budget, now, topic_run_id)
    workers = min(len(jobs), _MAX_EDITORS)
    with ThreadPoolExecutor(max_workers=workers) as pool:
        futures = [
            pool.submit(_edit_in_thread, engine, state, job, editor, char_budget, now, topic_run_id)
            for job in jobs
        ]
        return all(future.result() for future in futures)


def _job(
    assignment: Assignment,
    by_id: Mapping[str, SessionMemory],
) -> tuple[str, list[SessionMemory]]:
    return (
        assignment.topic_id or "",
        [by_id[memory_id] for memory_id in assignment.memory_ids if memory_id in by_id],
    )


def _edit_in_thread(
    engine: Engine,
    state: ProjectState,
    job: tuple[str, list[SessionMemory]],
    editor: EditorCaller,
    char_budget: int,
    now: str,
    topic_run_id: str,
) -> bool:
    with engine.connect() as connection:
        return _edit_job(connection, state, job, editor, char_budget, now, topic_run_id)


def _edit_job(
    connection: Connection,
    state: ProjectState,
    job: tuple[str, list[SessionMemory]],
    editor: EditorCaller,
    char_budget: int,
    now: str,
    topic_run_id: str,
) -> bool:
    topic_id, memories = job
    try:
        with AdvisoryLease(connection, f"topic:{topic_id}"):
            return edit_topic(
                connection,
                topic_id=topic_id,
                project_id=state.project_id,
                memories=memories,
                caller=editor,
                char_budget=char_budget,
                now=now,
                topic_run_id=topic_run_id,
            )
    except Exception:
        logger.exception(
            "editor failed",
            topic_id=topic_id,
            project_id=state.project_id,
            topic_run_id=topic_run_id,
        )
        return False
