"""The poller writes a topic run only after routing succeeds and every editor commits."""

from __future__ import annotations

import json
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timedelta, timezone
from typing import cast
from uuid import uuid4

import pytest
from delibero.access import (
    AuthorizedCaller,
    DenialResponse,
    PresentedPrincipal,
    ResourceNotFound,
)
from delibero.topic.report.document import Document
from delibero.topic.report.draft import EditorSession
from delibero.topic.run.agents import PydanticEditor
from delibero.topic.run.editor import edit_topic
from delibero.topic.run.memories import MemoryReadError
from delibero.topic.run.naming import name_subject
from delibero.topic.run.opening import open_report, open_report_route
from delibero.topic.run.poller import poll_project, poll_tenant
from delibero.topic.store.queries import commit_report, load_reports, load_topic, set_project_mode
from delibero.topic.types import EditorCaller, SessionMemory, TopicError
from delibero.utils.db import create_database_engine
from pydantic_ai.messages import ModelMessage, ModelResponse, ToolCallPart
from pydantic_ai.models.function import AgentInfo, FunctionModel
from sqlalchemy import text
from sqlalchemy.engine import Connection, Engine

_TENANT = "tenant-1"
_PROJECT = "project-1"
_OTHER = "project-2"
_MEMORY = "8f1c0c2e-4b1a-5d77-9a01-6c2e0a1b9d10"
_FINISHED = datetime(2026, 12, 9, 12, 0, tzinfo=timezone.utc)
_NOW = _FINISHED + timedelta(seconds=120)


def test_loose_run_stores_the_fingerprint_after_the_editor_commits(
    migrated_database: str,
) -> None:
    engine = create_database_engine(migrated_database)
    router = _Router([])
    editor = _Editor()
    try:
        topic_id = _seed_plan(engine)
        router.routing = [_existing(topic_id, [_MEMORY, "mem-104", "mem-105"])]
        _poll(engine, _memories(), router, editor, char_budget=100_000)
        with engine.connect() as connection:
            assert _fingerprint(connection) == 105
            assert _report_count(connection, topic_id) == 1
            document = _document(connection, topic_id)
        assert _markdown(document, "s0001") == "UNIQUE_REPORT_BODY"
        assert any("{@speaker:7}" in markdown for markdown in _markdowns(document))
        prompt = router.prompts[0]
        assert "UNIQUE_REPORT_BODY" not in prompt
        assert "mem-104" in prompt
        assert "other-project" not in prompt
        packet = editor.packets[0]
        assert _memory_ids(packet) == {_MEMORY, "mem-104", "mem-105"}
        assert packet["session_ids"] == ["s4"]
        assert "other-session" not in str(packet["session_ids"])
    finally:
        engine.dispose()


def test_empty_routing_stores_the_fingerprint_and_inserts_no_report(
    migrated_database: str,
) -> None:
    engine = create_database_engine(migrated_database)
    router = _Router([])
    editor = _Editor()
    try:
        topic_id = _seed_plan(engine)
        _poll(engine, _memories(), router, editor)
        with engine.connect() as connection:
            assert _fingerprint(connection) == 105
            assert _report_count(connection, topic_id) == 0
        assert editor.packets == []
    finally:
        engine.dispose()


def test_route_to_new_inserts_an_agent_topic_then_the_editor_writes_it(
    migrated_database: str,
) -> None:
    engine = create_database_engine(migrated_database)
    router = _Router([_new("timeline", [_MEMORY])])
    editor = _Editor()
    try:
        _seed_plan(engine)
        _poll(engine, _memories(), router, editor)
        with engine.connect() as connection:
            row = connection.execute(
                text(
                    "SELECT id, origin, document->>'head' AS head FROM delibero_topic.topic "
                    "WHERE subject = 'timeline'"
                )
            ).one()
        assert row.origin == "agent"
        assert row.head == "b0001"
        assert editor.packets[0]["topic_id"] == str(row.id)
    finally:
        engine.dispose()


@pytest.mark.parametrize("accept", [True, False])
def test_batched_editor_only_commits_accepted_drafts(migrated_database: str, accept: bool) -> None:
    def model(messages: list[ModelMessage], info: AgentInfo) -> ModelResponse:
        if len(messages) == 1:
            return ModelResponse(
                parts=[
                    ToolCallPart("add_block", {"markdown": "First.", "memory_ids": [_MEMORY]}),
                    ToolCallPart("add_block", {"markdown": "Next.", "memory_ids": [_MEMORY]}),
                ]
            )
        return ModelResponse(parts=[ToolCallPart(info.output_tools[0].name, {"accept": accept})])

    engine = create_database_engine(migrated_database)
    try:
        with engine.begin() as connection:
            _project(connection)
            topic_id = name_subject(connection, _caller(), "plan")["topic_id"]
        editor = PydanticEditor("unused", model=FunctionModel(model))
        with engine.connect() as connection:
            assert _edit(connection, topic_id, _memory(_MEMORY, 102), editor) is accept
            topic = load_topic(connection, project_id=_PROJECT, topic_id=topic_id)
            assert topic is not None
            assert _report_count(connection, topic_id) == (1 if accept else 0)
            assert topic.document["head"] == ("b0001" if accept else None)
            assert topic.block_high == topic.sentence_high == (2 if accept else 0)
    finally:
        engine.dispose()


def test_strict_route_to_new_writes_nothing(migrated_database: str) -> None:
    engine = create_database_engine(migrated_database)
    router = _Router([_new("timeline", [_MEMORY])])
    editor = _Editor()
    try:
        _seed_plan(engine, mode="strict")
        _poll(engine, _memories(), router, editor)
        with engine.connect() as connection:
            assert _fingerprint(connection) is None
            assert _topic_count(connection) == 1
        assert editor.packets == []
    finally:
        engine.dispose()


def test_unfinished_message_does_not_start_the_poller(migrated_database: str) -> None:
    engine = create_database_engine(migrated_database)
    router = _Router([_existing("ignored", [_MEMORY])])
    editor = _Editor()
    try:
        with engine.begin() as connection:
            _project(connection)
            _mode(connection, "loose")
            _ingest(connection, 100, "done")
            _ingest(connection, 102, "accepted")
            _ingest(connection, 104, "done")
            _ingest(connection, 105, "done")
            name_subject(connection, _caller(), "plan")
            _topic_run(connection, 100)
        _poll(engine, _memories(), router, editor)
        assert router.prompts == []
        assert editor.packets == []
        with engine.connect() as connection:
            assert _fingerprint(connection) == 100
    finally:
        engine.dispose()


def test_empty_delta_does_not_call_the_model(migrated_database: str) -> None:
    engine = create_database_engine(migrated_database)
    router = _Router([])
    try:
        _seed_plan(engine)
        with engine.begin() as connection:
            _topic_run(connection, 100)
            _ingest(connection, 106, "done")
        _poll(engine, [_memory("old", 100)], router, _Editor())
        assert router.prompts == []
        with engine.connect() as connection:
            assert _run_count(connection) == 1
    finally:
        engine.dispose()


def test_crash_before_the_fingerprint_retries_the_same_memories(
    migrated_database: str,
) -> None:
    engine = create_database_engine(migrated_database)
    router = _Router([])
    editor = _Editor()
    try:
        topic_id = _seed_plan(engine)
        router.routing = [_existing(topic_id, [_MEMORY])]
        with pytest.raises(RuntimeError, match="crash"):
            _poll(
                engine,
                [_memory(_MEMORY, 102)],
                router,
                editor,
                on_before_finish=lambda: (_ for _ in ()).throw(RuntimeError("crash")),
            )
        with engine.connect() as connection:
            assert _fingerprint(connection) is None
            stored = _document(connection, topic_id)
        assert any("{@speaker:7}" in markdown for markdown in _markdowns(stored))
        editor.packets.clear()
        _poll(engine, [_memory(_MEMORY, 102)], router, editor)
        assert _MEMORY in router.prompts[-1]
        with engine.connect() as connection:
            assert _fingerprint(connection) == 105
            stored = _document(connection, topic_id)
        assert any("{@speaker:7}" in markdown for markdown in _markdowns(stored))
    finally:
        engine.dispose()


def test_editor_over_budget_applies_one_draft_and_commits_once(
    migrated_database: str,
) -> None:
    engine = create_database_engine(migrated_database)
    editor = _Editor(markdown="# from the first call")
    try:
        topic_id = _seed_plan(engine)
        router = _Router([_existing(topic_id, [_MEMORY, "mem-104"])], keep_slice_ids=True)
        _poll(
            engine,
            [_memory(_MEMORY, 102), _memory("mem-104", 104)],
            router,
            editor,
            char_budget=1,
        )
        assert len(editor.packets) == 2
        assert "from the first call" in str(editor.packets[1]["report_markdown"])
        with engine.connect() as connection:
            assert _report_count(connection, topic_id) == 1
    finally:
        engine.dispose()


def test_opening_a_topic_is_behind_until_the_next_quiet_period(
    migrated_database: str,
) -> None:
    engine = create_database_engine(migrated_database)
    try:
        topic_id = _seed_plan(engine)
        router = _Router([])
        _poll(engine, _memories(), router, _Editor())
        with engine.begin() as connection:
            connection.execute(
                text(
                    "UPDATE delibero.project SET latest_bus_msg_id = 106 "
                    "WHERE project_id = :project_id"
                ),
                {"project_id": _PROJECT},
            )
            opened = open_report(connection, _caller(), topic_id)
        assert opened["behind"] is True
        assert opened["fingerprint"] == 105
        assert opened["project_fingerprint"] == 106
        opened_document = opened["document"]
        assert isinstance(opened_document, dict)
        assert opened_document["head"] == "b0001"
    finally:
        engine.dispose()


def test_naming_a_subject_twice_does_not_let_the_router_insert_a_third(
    migrated_database: str,
) -> None:
    engine = create_database_engine(migrated_database)
    try:
        with engine.begin() as connection:
            _project(connection)
            _mode(connection, "loose")
            for bus_id in (102, 104, 105):
                _ingest(connection, bus_id, "done")
            name_subject(connection, _caller(), "plan")
            name_subject(connection, _caller(), "plan")
        router = _Router([_new("plan", [_MEMORY])])
        _poll(engine, _memories(), router, _Editor())
        with engine.connect() as connection:
            assert _topic_count(connection) == 2
    finally:
        engine.dispose()


@pytest.mark.parametrize("subject", ["", "   "])
def test_empty_subject_inserts_no_topic(migrated_database: str, subject: str) -> None:
    engine = create_database_engine(migrated_database)
    try:
        with engine.begin() as connection:
            _project(connection)
            with pytest.raises(TopicError, match="subject is empty"):
                name_subject(connection, _caller(), subject)
        with engine.connect() as connection:
            assert _topic_count(connection) == 0
    finally:
        engine.dispose()


def test_missing_project_inserts_no_topic(migrated_database: str) -> None:
    engine = create_database_engine(migrated_database)
    try:
        with engine.begin() as connection:
            with pytest.raises(ResourceNotFound):
                name_subject(connection, _caller(), "plan")
            assert _topic_count(connection) == 0
    finally:
        engine.dispose()


def test_non_member_is_denied_before_the_topic_table_is_read() -> None:
    route = open_report_route(cast(Engine, _BoomEngine()))
    non_member = PresentedPrincipal.for_project(
        tenant_id=_TENANT,
        project_id=_PROJECT,
        hot_user_id="9",
        member=False,
    )
    denied = route(non_member, tenant_id=_TENANT, project_id=_PROJECT, body={"topic_id": "x"})
    assert denied == DenialResponse()


def test_topic_row_has_no_fingerprint_column(migrated_database: str) -> None:
    engine = create_database_engine(migrated_database)
    try:
        with engine.connect() as connection:
            columns = (
                connection.execute(
                    text(
                        "SELECT column_name FROM information_schema.columns "
                        "WHERE table_schema = 'delibero_topic' AND table_name = 'topic'"
                    )
                )
                .scalars()
                .all()
            )
        assert "fingerprint" not in columns
    finally:
        engine.dispose()


def test_every_twentieth_report_stores_a_snapshot(migrated_database: str) -> None:
    engine = create_database_engine(migrated_database)
    try:
        topic_id = _seed_plan(engine)
        empty: Document = {"head": None, "blocks": {}, "sentences": {}}
        with engine.begin() as connection:
            for _ in range(21):
                commit_report(
                    connection,
                    topic_id=topic_id,
                    document=empty,
                    operations=[],
                )
            reports = load_reports(connection, topic_id)
        snapshots = [snapshot for _, snapshot in reports]
        assert snapshots.count(None) == 20
        assert snapshots.count(empty) == 1
    finally:
        engine.dispose()


def test_a_failed_memory_page_leaves_the_fingerprint(migrated_database: str) -> None:
    engine = create_database_engine(migrated_database)
    try:
        with engine.begin() as connection:
            _project(connection)
            _ingest(connection, 105, "done")
        poll_tenant(
            engine,
            tenant_id=_TENANT,
            quiet_seconds=60,
            char_budget=100_000,
            memories=_FailingSource(),
            router=_Router([]),
            editor=_Editor(),
            now=_NOW,
        )
        with engine.connect() as connection:
            assert _fingerprint(connection) is None
            assert _run_count(connection) == 0
    finally:
        engine.dispose()


def test_current_or_unquiet_project_makes_no_memory_request(migrated_database: str) -> None:
    engine = create_database_engine(migrated_database)
    source = _CountingSource()
    try:
        with engine.begin() as connection:
            _project(connection)
            _ingest(connection, 105, "done")
            _topic_run(connection, 105)
        poll_tenant(
            engine,
            tenant_id=_TENANT,
            quiet_seconds=60,
            char_budget=100_000,
            memories=source,
            router=_Router([]),
            editor=_Editor(),
            now=_NOW,
        )
        with engine.begin() as connection:
            connection.execute(
                text(
                    "UPDATE delibero.ingest_run SET finished_at = :finished_at "
                    "WHERE bus_msg_id = 105"
                ),
                {"finished_at": _NOW - timedelta(seconds=10)},
            )
            connection.execute(
                text("DELETE FROM delibero_topic.topic_run WHERE project_id = :project_id"),
                {"project_id": _PROJECT},
            )
        poll_tenant(
            engine,
            tenant_id=_TENANT,
            quiet_seconds=60,
            char_budget=100_000,
            memories=source,
            router=_Router([]),
            editor=_Editor(),
            now=_NOW,
        )
        assert source.calls == []
    finally:
        engine.dispose()


def test_strict_empty_catalog_stores_the_fingerprint(migrated_database: str) -> None:
    engine = create_database_engine(migrated_database)
    editor = _Editor()
    try:
        with engine.begin() as connection:
            _project(connection)
            for bus_id in (102, 104, 105):
                _ingest(connection, bus_id, "done")
        _poll(engine, _memories(), _Router([]), editor)
        with engine.connect() as connection:
            assert _fingerprint(connection) == 105
            assert _topic_count(connection) == 0
        assert editor.packets == []
    finally:
        engine.dispose()


def test_editor_pool_is_bounded(migrated_database: str, monkeypatch: pytest.MonkeyPatch) -> None:
    recorded: list[int] = []
    real = ThreadPoolExecutor

    def factory(*args: object, **kwargs: object) -> ThreadPoolExecutor:
        workers = kwargs["max_workers"]
        assert isinstance(workers, int)
        recorded.append(workers)
        return real(max_workers=workers)

    monkeypatch.setattr("delibero.topic.run.poller.ThreadPoolExecutor", factory)
    engine = create_database_engine(migrated_database)
    try:
        with engine.begin() as connection:
            _project(connection)
            _mode(connection, "loose")
            for bus_id in (102, 104, 105):
                _ingest(connection, bus_id, "done")
            topic_ids = [
                name_subject(connection, _caller(), subject)["topic_id"]
                for subject in ("one", "two", "three", "four", "five")
            ]
        router = _Router([_existing(topic_id, [_MEMORY]) for topic_id in topic_ids])
        _poll(engine, [_memory(_MEMORY, 102)], router, _Editor(write=False))
        assert recorded == [4]
    finally:
        engine.dispose()


def test_deleting_the_highest_block_does_not_reissue_it(migrated_database: str) -> None:
    engine = create_database_engine(migrated_database)
    try:
        with engine.begin() as connection:
            _project(connection)
            topic_id = name_subject(connection, _caller(), "plan")["topic_id"]
        memory = _memory(_MEMORY, 102)
        with engine.connect() as connection:
            assert _edit(connection, topic_id, memory, _AddBlock())
            assert _edit(connection, topic_id, memory, _AddBlock())
            assert _edit(connection, topic_id, memory, _RemoveBlock("b0002"))
            recorded = _RecordIds()
            assert _edit(connection, topic_id, memory, recorded)
        assert recorded.block_ids[0] == "b0003"
    finally:
        engine.dispose()


def test_malformed_topic_id_is_not_found_before_a_query() -> None:
    with pytest.raises(ResourceNotFound):
        open_report(cast(Connection, _BoomConnection()), _caller(), "not-a-uuid")


class _Router:
    def __init__(
        self,
        routing: list[dict[str, object]],
        *,
        keep_slice_ids: bool = False,
    ) -> None:
        self.routing = routing
        self.keep_slice_ids = keep_slice_ids
        self.prompts: list[str] = []

    def route(self, prompt: str) -> dict[str, object]:
        self.prompts.append(prompt)
        if not self.keep_slice_ids:
            return {"routing": self.routing}
        present = {
            item["memory_id"]
            for item in json.loads(prompt)["memories"]
            if isinstance(item, dict) and isinstance(item.get("memory_id"), str)
        }
        routing = []
        for entry in self.routing:
            memory_ids = entry.get("memory_ids")
            if not isinstance(memory_ids, list):
                routing.append(entry)
                continue
            kept = [memory_id for memory_id in memory_ids if memory_id in present]
            routing.append({**entry, "memory_ids": kept})
        return {"routing": routing}


class _Editor:
    def __init__(
        self,
        *,
        markdown: str = "{@speaker:7} agreed to cut the timeline.",
        write: bool = True,
    ) -> None:
        self.markdown = markdown
        self.write = write
        self.packets: list[dict[str, object]] = []

    def edit(self, packet: object, session: object) -> bool:
        if not self.write:
            return True
        assert isinstance(packet, dict)
        self.packets.append(packet)
        if not self.packets or self.packets[-1] is not packet:
            return True
        if len(self.packets) > 1:
            return True
        assert "next_block_ids" not in packet
        assert "next_sentence_ids" not in packet
        memories = packet["memories"]
        assert isinstance(memories, list) and memories
        memory_id = memories[0]["memory_id"]
        assert isinstance(memory_id, str)
        assert isinstance(session, EditorSession)
        added = session.add_block(
            markdown=self.markdown,
            citations=[{"kind": "session_memory", "id": memory_id}],
        )
        assert added["ok"] is True
        return True


class _FailingSource:
    def memories_for(
        self,
        *,
        tenant_id: str,
        project_id: str,
        after_bus_msg_id: int | None,
        through_bus_msg_id: int,
    ) -> list[SessionMemory]:
        raise MemoryReadError("memory page failed")


class _CountingSource:
    def __init__(self) -> None:
        self.calls: list[tuple[int | None, int]] = []

    def memories_for(
        self,
        *,
        tenant_id: str,
        project_id: str,
        after_bus_msg_id: int | None,
        through_bus_msg_id: int,
    ) -> list[SessionMemory]:
        self.calls.append((after_bus_msg_id, through_bus_msg_id))
        return []


class _AddBlock:
    def edit(self, packet: object, session: object) -> bool:
        assert isinstance(packet, dict)
        assert isinstance(session, EditorSession)
        assert "next_sentence_ids" not in packet
        memories = packet["memories"]
        assert isinstance(memories, list)
        first = memories[0]
        assert isinstance(first, dict)
        memory_id = first["memory_id"]
        assert isinstance(memory_id, str)
        added = session.add_block(
            markdown="Noted.",
            citations=[{"kind": "session_memory", "id": memory_id}],
        )
        assert added["ok"] is True
        return True


class _RemoveBlock:
    def __init__(self, block_id: str) -> None:
        self.block_id = block_id

    def edit(self, packet: object, session: object) -> bool:
        assert isinstance(session, EditorSession)
        assert session.remove_block(id=self.block_id) == {"ok": True}
        return True


class _RecordIds:
    def __init__(self) -> None:
        self.block_ids: list[str] = []

    def edit(self, packet: object, session: object) -> bool:
        assert isinstance(packet, dict)
        assert "next_block_ids" not in packet
        assert isinstance(session, EditorSession)
        assert "next_sentence_ids" not in packet
        added = session.add_block(
            markdown="Noted.",
            citations=[],
        )
        block_id = added["id"]
        assert added["ok"] is True and isinstance(block_id, str)
        self.block_ids = [block_id]
        return True


class _BoomConnection:
    def execute(self, *args: object, **kwargs: object) -> None:
        raise AssertionError("topic table was queried")


def _edit(
    connection: Connection,
    topic_id: str,
    memory: SessionMemory,
    editor: EditorCaller,
) -> bool:
    return edit_topic(
        connection,
        topic_id=topic_id,
        project_id=_PROJECT,
        memories=[memory],
        caller=editor,
        char_budget=100_000,
        now="2026-12-09T14:30:00.000Z",
        topic_run_id="run-1",
    )


class _BoomEngine:
    def connect(self) -> object:
        raise AssertionError("topic table was queried")


def _poll(
    engine: Engine,
    memories: list[SessionMemory],
    router: _Router,
    editor: _Editor,
    *,
    char_budget: int = 100_000,
    on_before_finish: object = None,
) -> None:
    poll_project(
        engine,
        project_id=_PROJECT,
        tenant_id=_TENANT,
        memories=memories,
        now=_NOW,
        quiet_seconds=60,
        char_budget=char_budget,
        router=router,
        editor=editor,
        on_before_finish=on_before_finish,  # type: ignore[arg-type]
    )


def _seed_plan(engine: Engine, *, mode: str = "loose") -> str:
    with engine.begin() as connection:
        _project(connection)
        _mode(connection, mode)
        for bus_id in (102, 104, 105):
            _ingest(connection, bus_id, "done")
        created = name_subject(connection, _caller(), "plan")
        connection.execute(
            text(
                "UPDATE delibero_topic.topic SET document = CAST(:document AS jsonb) "
                "WHERE id = CAST(:topic_id AS uuid)"
            ),
            {
                "topic_id": created["topic_id"],
                "document": (
                    '{"head": "b0001", "blocks": {"b0001": {"prev": null, "next": null, '
                    '"sentence_head": "s0001", "created_at": "2026-12-09T14:30:00.000Z", '
                    '"updated_at": "2026-12-09T14:30:00.000Z"}}, "sentences": {"s0001": '
                    '{"block_id": "b0001", "markdown": "UNIQUE_REPORT_BODY", "prev": null, '
                    '"next": null, "citations": [], "created_at": "2026-12-09T14:30:00.000Z", '
                    '"updated_at": "2026-12-09T14:30:00.000Z"}}}'
                ),
            },
        )
        connection.execute(
            text(
                "UPDATE delibero.project SET latest_bus_msg_id = 105 WHERE project_id = :project_id"
            ),
            {"project_id": _PROJECT},
        )
    return created["topic_id"]


def _project(connection: Connection) -> None:
    connection.execute(
        text(
            "INSERT INTO delibero.project (project_id, tenant_id) VALUES (:project_id, :tenant_id)"
        ),
        {"project_id": _PROJECT, "tenant_id": _TENANT},
    )


def _mode(connection: Connection, mode: str) -> None:
    set_project_mode(connection, project_id=_PROJECT, mode=mode)


def _ingest(connection: Connection, bus_id: int, status: str) -> None:
    connection.execute(
        text(
            "INSERT INTO delibero.ingest_run "
            "(bus_msg_id, event_id, event_type, project_id, status, finished_at) "
            "VALUES (:bus_id, :event_id, 'transcript.created', :project_id, :status, :finished_at)"
        ),
        {
            "bus_id": bus_id,
            "event_id": f"event-{bus_id}-{status}",
            "project_id": _PROJECT,
            "status": status,
            "finished_at": None if status == "accepted" else _FINISHED,
        },
    )


def _topic_run(connection: Connection, fingerprint: int) -> None:
    connection.execute(
        text(
            "INSERT INTO delibero_topic.topic_run "
            "(id, project_id, fingerprint, routing, status, finished_at) "
            "VALUES (CAST(:id AS uuid), :project_id, :fingerprint, "
            "'[]'::jsonb, 'done', :finished_at)"
        ),
        {
            "id": str(uuid4()),
            "project_id": _PROJECT,
            "fingerprint": fingerprint,
            "finished_at": _FINISHED,
        },
    )


def _caller() -> AuthorizedCaller:
    return AuthorizedCaller(tenant_id=_TENANT, project_id=_PROJECT, hot_user_id="7")


def _memories() -> list[SessionMemory]:
    return [
        _memory(_MEMORY, 102),
        _memory("mem-104", 104),
        _memory("mem-105", 105),
        _memory("user-mem", 103, kind="user"),
        _memory("pending", 103, ready=False),
        _memory("other-project", 103, project_id=_OTHER, session_id="other-session"),
    ]


def _memory(
    memory_id: str,
    bus_msg_id: int,
    *,
    kind: str = "session",
    ready: bool = True,
    project_id: str = _PROJECT,
    session_id: str = "s4",
) -> SessionMemory:
    return SessionMemory(
        memory_id=memory_id,
        session_id=session_id,
        speaker_id="7",
        bus_msg_id=bus_msg_id,
        text=f"text-{memory_id}",
        tenant_id=_TENANT,
        project_id=project_id,
        kind=kind,
        ready=ready,
    )


def _existing(topic_id: str, memory_ids: list[str]) -> dict[str, object]:
    return {"route": "route_to_existing", "topic_id": topic_id, "memory_ids": memory_ids}


def _new(subject: str, memory_ids: list[str]) -> dict[str, object]:
    return {"route": "route_to_new", "subject": subject, "memory_ids": memory_ids}


def _fingerprint(connection: Connection) -> int | None:
    value = connection.execute(
        text(
            "SELECT fingerprint FROM delibero_topic.topic_run "
            "WHERE project_id = :project_id AND status = 'done' "
            "ORDER BY finished_at DESC LIMIT 1"
        ),
        {"project_id": _PROJECT},
    ).scalar_one_or_none()
    if value is None:
        return None
    return int(value)


def _report_count(connection: Connection, topic_id: str) -> int:
    value = connection.execute(
        text("SELECT count(*) FROM delibero_topic.report WHERE topic_id = CAST(:topic_id AS uuid)"),
        {"topic_id": topic_id},
    ).scalar_one()
    return int(value)


def _topic_count(connection: Connection) -> int:
    value = connection.execute(text("SELECT count(*) FROM delibero_topic.topic")).scalar_one()
    return int(value)


def _run_count(connection: Connection) -> int:
    value = connection.execute(
        text("SELECT count(*) FROM delibero_topic.topic_run WHERE project_id = :project_id"),
        {"project_id": _PROJECT},
    ).scalar_one()
    return int(value)


def _markdowns(document: dict[str, object]) -> list[str]:
    sentences = document["sentences"]
    assert isinstance(sentences, dict)
    found: list[str] = []
    for sentence in sentences.values():
        assert isinstance(sentence, dict)
        markdown = sentence["markdown"]
        assert isinstance(markdown, str)
        found.append(markdown)
    return found


def _markdown(document: dict[str, object], sentence_id: str) -> str:
    sentences = document["sentences"]
    assert isinstance(sentences, dict)
    sentence = sentences[sentence_id]
    assert isinstance(sentence, dict)
    markdown = sentence["markdown"]
    assert isinstance(markdown, str)
    return markdown


def _memory_ids(packet: dict[str, object]) -> set[str]:
    memories = packet["memories"]
    assert isinstance(memories, list)
    found: set[str] = set()
    for item in memories:
        assert isinstance(item, dict)
        memory_id = item["memory_id"]
        assert isinstance(memory_id, str)
        found.add(memory_id)
    return found


def _document(connection: Connection, topic_id: str) -> dict[str, object]:
    value = connection.execute(
        text("SELECT document FROM delibero_topic.topic WHERE id = CAST(:topic_id AS uuid)"),
        {"topic_id": topic_id},
    ).scalar_one()
    assert isinstance(value, dict)
    return value
