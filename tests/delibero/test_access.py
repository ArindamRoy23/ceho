"""Enforce project access strictly from the login presentation hot provides."""

from __future__ import annotations

import ast
import logging
from collections.abc import Mapping
from pathlib import Path
from typing import Any

import pytest
from delibero.access import (
    DENIAL_BODY,
    DENIAL_STATUS,
    AccessDenied,
    AuthorizedCaller,
    DenialResponse,
    PresentedPrincipal,
    ResourceNotFound,
    assert_entrypoints_guarded,
    guarded_entrypoint,
    require_project_access,
)
from delibero.pipeline.accept import accept_message
from delibero.pipeline.models import Base
from delibero.pipeline.steps import claim_next
from delibero.utils.db import create_database_engine
from sqlalchemy import text
from sqlalchemy.engine import Connection

ROOT = Path(__file__).resolve().parents[2]
ACCESS = ROOT / "delibero" / "src" / "delibero" / "access.py"
_TENANT = "tenant-1"
_PROJECT_A = "project-a"
_PROJECT_B = "project-b"


class FakeFeatureStore:
    """In-memory topic/ask/vote store that counts calls to prove gate runs first."""

    def __init__(self) -> None:
        self.topics: dict[tuple[str, str], dict[str, object]] = {
            (_PROJECT_A, "topic-1"): {
                "subject": "secret subject",
                "document": "secret document body",
                "quote": "secret turn quote",
                "bus_id": 42,
            }
        }
        self.answers: list[dict[str, object]] = []
        self.votes: list[dict[str, object]] = []
        self.read_calls = 0
        self.write_calls = 0

    def read_topic(self, *, project_id: str, topic_id: str) -> dict[str, object]:
        self.read_calls += 1
        found = self.topics.get((project_id, topic_id))
        if found is None:
            raise ResourceNotFound()
        return found

    def create_answer(
        self,
        *,
        caller: AuthorizedCaller,
        question: str,
    ) -> dict[str, object]:
        self.write_calls += 1
        row: dict[str, object] = {
            "tenant_id": caller.tenant_id,
            "project_id": caller.project_id,
            "hot_user_id": caller.hot_user_id,
            "question": question,
        }
        self.answers.append(row)
        return row

    def create_vote(
        self,
        *,
        caller: AuthorizedCaller,
        question: str,
    ) -> dict[str, object]:
        self.write_calls += 1
        row: dict[str, object] = {
            "tenant_id": caller.tenant_id,
            "project_id": caller.project_id,
            "hot_user_id": caller.hot_user_id,
            "question": question,
            "score": "agree",
        }
        self.votes.append(row)
        return row


def _make_routes(store: FakeFeatureStore) -> dict[str, Any]:
    @guarded_entrypoint
    def read_topic(
        caller: AuthorizedCaller,
        body: Mapping[str, object],
    ) -> dict[str, object]:
        topic_id = str(body.get("topic_id", ""))
        return store.read_topic(project_id=caller.project_id, topic_id=topic_id)

    @guarded_entrypoint
    def submit_ask(
        caller: AuthorizedCaller,
        body: Mapping[str, object],
    ) -> dict[str, object]:
        return store.create_answer(caller=caller, question=str(body.get("question", "")))

    @guarded_entrypoint
    def submit_vote(
        caller: AuthorizedCaller,
        body: Mapping[str, object],
    ) -> dict[str, object]:
        return store.create_vote(caller=caller, question=str(body.get("question", "")))

    return {"topic": read_topic, "ask": submit_ask, "vote": submit_vote}


def test_access_module_does_not_import_hot_or_open_producer_db() -> None:
    source = ACCESS.read_text()
    tree = ast.parse(source)
    modules = [
        node.module
        for node in ast.walk(tree)
        if isinstance(node, ast.ImportFrom) and node.module is not None
    ]
    assert "ceho.hot" not in modules
    assert "ceho.models" not in modules
    assert "DATABASE_URL" not in source
    assert "create_engine" not in source


def test_metadata_has_no_user_or_membership_table_or_hot_fk(migrated_database: str) -> None:
    forbidden_names = {"user", "users", "account", "accounts", "member", "members", "membership"}
    for table in Base.metadata.tables.values():
        assert table.name not in forbidden_names
        for fk in table.foreign_keys:
            assert not fk.target_fullname.startswith("ceho_core.")

    engine = create_database_engine(migrated_database)
    try:
        with engine.connect() as connection:
            tables = connection.execute(
                text(
                    "SELECT table_schema, table_name FROM information_schema.tables "
                    "WHERE table_schema IN "
                    "('delibero', 'delibero_topic', 'delibero_ask', 'delibero_vote') "
                    "AND table_type = 'BASE TABLE'"
                )
            ).all()
            for _, table_name in tables:
                assert str(table_name) not in forbidden_names
    finally:
        engine.dispose()


def test_presented_member_passes_gate_for_topic_ask_and_vote() -> None:
    store = FakeFeatureStore()
    routes = _make_routes(store)
    principal = PresentedPrincipal.for_project(
        tenant_id=_TENANT,
        project_id=_PROJECT_A,
        hot_user_id="7",
        member=True,
    )

    caller = require_project_access(principal, tenant_id=_TENANT, project_id=_PROJECT_A)
    assert caller == AuthorizedCaller(tenant_id=_TENANT, project_id=_PROJECT_A, hot_user_id="7")

    topic = routes["topic"](
        principal, tenant_id=_TENANT, project_id=_PROJECT_A, body={"topic_id": "topic-1"}
    )
    assert isinstance(topic, dict)
    assert topic["subject"] == "secret subject"

    answer = routes["ask"](
        principal, tenant_id=_TENANT, project_id=_PROJECT_A, body={"question": "why?"}
    )
    assert isinstance(answer, dict)
    assert answer["hot_user_id"] == "7"

    vote = routes["vote"](
        principal, tenant_id=_TENANT, project_id=_PROJECT_A, body={"question": "ship?"}
    )
    assert isinstance(vote, dict)
    assert vote["hot_user_id"] == "7"


@pytest.mark.parametrize(
    ("principal", "tenant_id", "project_id"),
    [
        (None, _TENANT, _PROJECT_A),
        (
            PresentedPrincipal.for_project(
                tenant_id=_TENANT, project_id=_PROJECT_A, hot_user_id="", member=True
            ),
            _TENANT,
            _PROJECT_A,
        ),
        (
            PresentedPrincipal.for_project(
                tenant_id=_TENANT, project_id=_PROJECT_A, hot_user_id="   ", member=True
            ),
            _TENANT,
            _PROJECT_A,
        ),
        (
            PresentedPrincipal.for_project(
                tenant_id="", project_id=_PROJECT_A, hot_user_id="7", member=True
            ),
            _TENANT,
            _PROJECT_A,
        ),
        (
            PresentedPrincipal.for_project(
                tenant_id=_TENANT, project_id="", hot_user_id="7", member=True
            ),
            _TENANT,
            _PROJECT_A,
        ),
        (
            PresentedPrincipal.for_project(
                tenant_id=_TENANT, project_id=_PROJECT_A, hot_user_id="7", member=True
            ),
            "tenant-other",
            _PROJECT_A,
        ),
        (
            PresentedPrincipal.for_project(
                tenant_id=_TENANT, project_id=_PROJECT_A, hot_user_id="7", member=False
            ),
            _TENANT,
            _PROJECT_A,
        ),
        (
            PresentedPrincipal.for_project(
                tenant_id=_TENANT, project_id=_PROJECT_B, hot_user_id="7", member=True
            ),
            _TENANT,
            _PROJECT_A,
        ),
        (
            PresentedPrincipal.for_project(
                tenant_id=_TENANT,
                project_id=_PROJECT_A,
                hot_user_id="7",
                member=True,
                removed=True,
            ),
            _TENANT,
            _PROJECT_A,
        ),
    ],
)
def test_invalid_or_unauthorized_presentation_is_denied_before_store_call(
    principal: PresentedPrincipal | None,
    tenant_id: str,
    project_id: str,
) -> None:
    store = FakeFeatureStore()
    routes = _make_routes(store)

    with pytest.raises(AccessDenied):
        require_project_access(principal, tenant_id=tenant_id, project_id=project_id)

    response = routes["topic"](
        principal, tenant_id=tenant_id, project_id=project_id, body={"topic_id": "topic-1"}
    )
    assert response == DenialResponse(status_code=DENIAL_STATUS, body=DENIAL_BODY)
    assert store.read_calls == 0
    assert store.write_calls == 0


def test_body_identity_and_member_flag_are_ignored() -> None:
    store = FakeFeatureStore()
    routes = _make_routes(store)

    # Body claims user 7, presentation says user 8 -> caller is user 8
    member = PresentedPrincipal.for_project(
        tenant_id=_TENANT, project_id=_PROJECT_A, hot_user_id="8", member=True
    )
    answer = routes["ask"](
        member,
        tenant_id=_TENANT,
        project_id=_PROJECT_A,
        body={
            "hot_user_id": "7",
            "tenant_id": "other-tenant",
            "project_id": _PROJECT_B,
            "question": "status?",
        },
    )
    assert isinstance(answer, dict)
    assert answer["hot_user_id"] == "8"
    assert answer["tenant_id"] == _TENANT
    assert answer["project_id"] == _PROJECT_A

    # Body claims member=True while presentation says member=False -> denied
    non_member = PresentedPrincipal.for_project(
        tenant_id=_TENANT, project_id=_PROJECT_A, hot_user_id="8", member=False
    )
    denied = routes["ask"](
        non_member,
        tenant_id=_TENANT,
        project_id=_PROJECT_A,
        body={"member": True, "hot_user_id": "7", "question": "status?"},
    )
    assert denied == DenialResponse(status_code=DENIAL_STATUS, body=DENIAL_BODY)
    assert len(store.answers) == 1


def test_denial_for_hidden_topic_matches_missing_topic_and_leaks_nothing() -> None:
    store = FakeFeatureStore()
    routes = _make_routes(store)
    member = PresentedPrincipal.for_project(
        tenant_id=_TENANT, project_id=_PROJECT_A, hot_user_id="7", member=True
    )
    non_member = PresentedPrincipal.for_project(
        tenant_id=_TENANT, project_id=_PROJECT_A, hot_user_id="9", member=False
    )

    missing = routes["topic"](
        member, tenant_id=_TENANT, project_id=_PROJECT_A, body={"topic_id": "does-not-exist"}
    )
    hidden = routes["topic"](
        non_member, tenant_id=_TENANT, project_id=_PROJECT_A, body={"topic_id": "topic-1"}
    )

    assert missing == hidden
    assert isinstance(hidden, DenialResponse)
    text_body = str(hidden.body)
    for leaked in ("secret subject", "secret document", "secret turn quote", "42", "agree"):
        assert leaked not in text_body


def test_two_projects_in_presentation_allow_one_and_deny_removed_one() -> None:
    store = FakeFeatureStore()
    routes = _make_routes(store)
    # Removed from project A, still member of project B (plus unrelated project C)
    principal = PresentedPrincipal(
        tenant_id=_TENANT,
        hot_user_id="7",
        project_memberships={_PROJECT_A: False, _PROJECT_B: True, "project-c": True},
    )

    denied_a = routes["ask"](
        principal, tenant_id=_TENANT, project_id=_PROJECT_A, body={"question": "q"}
    )
    allowed_b = routes["ask"](
        principal, tenant_id=_TENANT, project_id=_PROJECT_B, body={"question": "q"}
    )

    assert denied_a == DenialResponse(status_code=DENIAL_STATUS, body=DENIAL_BODY)
    assert isinstance(allowed_b, dict)
    assert allowed_b["project_id"] == _PROJECT_B
    assert allowed_b["hot_user_id"] == "7"


def test_architecture_check_rejects_unguarded_entrypoint() -> None:
    store = FakeFeatureStore()
    routes = _make_routes(store)
    assert_entrypoints_guarded(routes.values())

    def unguarded(caller: object, body: Mapping[str, object]) -> dict[str, object]:
        return {}

    with pytest.raises(AssertionError, match="guarded"):
        assert_entrypoints_guarded([routes["topic"], unguarded])


def test_principal_removed_and_membership_changed_finish_without_access_rows(
    migrated_database: str,
) -> None:
    engine = create_database_engine(migrated_database)
    try:
        with engine.connect() as connection:
            msg_member = {
                "bus_msg_id": 10,
                "event_id": "evt-mem-1",
                "event_type": "membership.changed",
                "tenant_id": _TENANT,
                "project_id": _PROJECT_A,
                "payload": {"hot_user_id": "55", "member": True},
            }
            msg_removed = {
                "bus_msg_id": 11,
                "event_id": "evt-rem-1",
                "event_type": "principal.removed",
                "tenant_id": _TENANT,
                "project_id": _PROJECT_A,
                "payload": {"hot_user_id": "55"},
            }
            r1 = accept_message(connection, msg_member, tenant_id=_TENANT, chunks=_NoChunks())
            r2 = accept_message(connection, msg_removed, tenant_id=_TENANT, chunks=_NoChunks())
            # Repeated membership.changed with same event_id dedupes to None
            r1_dup = accept_message(connection, msg_member, tenant_id=_TENANT, chunks=_NoChunks())

            assert r1 is not None and r1.status == "accepted"
            assert r2 is not None and r2.status == "accepted"
            assert r1_dup is None

            # Both have only new (done) and finalize (pending)
            for run_id in (10, 11):
                steps = _steps(connection, run_id)
                assert set(steps) == {"new", "finalize"}
                assert steps["new"] == "done"
                assert steps["finalize"] == "pending"

            # Claiming advances through finalize only (no vectorize/delete/memory)
            for run_id in (10, 11):
                claimed = claim_next(connection)
                assert claimed is not None
                assert claimed.run_id == run_id
                assert claimed.step == "finalize"
                _finish_finalize(connection, run_id=run_id, project_id=_PROJECT_A)

            assert _latest(connection, _PROJECT_A) == 11

            # Membership events do not write topic rows, and ask and vote stay empty.
            topic_rows = connection.execute(
                text(
                    "SELECT "
                    "(SELECT count(*) FROM delibero_topic.project_mode) + "
                    "(SELECT count(*) FROM delibero_topic.topic_run) + "
                    "(SELECT count(*) FROM delibero_topic.topic) + "
                    "(SELECT count(*) FROM delibero_topic.report)"
                )
            ).scalar_one()
            assert topic_rows == 0
            ask_vote = connection.execute(
                text(
                    "SELECT table_name FROM information_schema.tables "
                    "WHERE table_schema IN ('delibero_ask', 'delibero_vote') "
                    "AND table_type = 'BASE TABLE'"
                )
            ).all()
            assert ask_vote == []

            # A membership.changed event alone does NOT grant access without presentation
            with pytest.raises(AccessDenied):
                require_project_access(None, tenant_id=_TENANT, project_id=_PROJECT_A)
    finally:
        engine.dispose()


def test_denial_logs_project_and_user_without_document(
    caplog: pytest.LogCaptureFixture,
) -> None:
    caplog.set_level(logging.DEBUG, logger="delibero.access")
    principal = PresentedPrincipal.for_project(
        tenant_id=_TENANT, project_id=_PROJECT_A, hot_user_id="77", member=False
    )
    with pytest.raises(AccessDenied):
        require_project_access(principal, tenant_id=_TENANT, project_id=_PROJECT_A)

    denied_logs = [record for record in caplog.records if record.message == "access denied"]
    assert denied_logs
    fields = denied_logs[-1].delibero_fields  # type: ignore[attr-defined]
    assert fields["project_id"] == _PROJECT_A
    assert fields["hot_user_id"] == "77"


class _NoChunks:
    def quote_for_turn(self, *, session_id: str, turn_id: str) -> str | None:
        return None


def _steps(connection: Connection, run_id: int) -> dict[str, str]:
    rows = connection.execute(
        text("SELECT step, status FROM delibero.ingest_step WHERE run_id = :run_id"),
        {"run_id": run_id},
    ).all()
    return {str(row.step): str(row.status) for row in rows}


def _finish_finalize(connection: Connection, *, run_id: int, project_id: str) -> None:
    connection.execute(
        text(
            "UPDATE delibero.ingest_step SET status = 'done' "
            "WHERE run_id = :run_id AND step = 'finalize'"
        ),
        {"run_id": run_id},
    )
    connection.execute(
        text(
            "UPDATE delibero.ingest_run SET status = 'done', finished_at = now() "
            "WHERE bus_msg_id = :run_id"
        ),
        {"run_id": run_id},
    )
    connection.execute(
        text(
            "UPDATE delibero.project SET latest_bus_msg_id = :run_id "
            "WHERE project_id = :project_id "
            "AND (latest_bus_msg_id IS NULL OR latest_bus_msg_id < :run_id)"
        ),
        {"run_id": run_id, "project_id": project_id},
    )
    connection.commit()


def _latest(connection: Connection, project_id: str) -> int | None:
    value = connection.execute(
        text("SELECT latest_bus_msg_id FROM delibero.project WHERE project_id = :project_id"),
        {"project_id": project_id},
    ).scalar_one()
    return None if value is None else int(value)
