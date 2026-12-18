"""Alembic creates the Delibero schemas on Delibero's own database."""

from __future__ import annotations

import logging
import threading
from pathlib import Path

import pytest
from alembic.config import Config
from delibero.main import run
from delibero.utils.db import create_database_engine
from sqlalchemy import Engine, text
from sqlalchemy.engine import Connection, make_url
from sqlalchemy.exc import DBAPIError, IntegrityError

from alembic import command

ROOT = Path(__file__).resolve().parents[2]
_ROLE = "delibero_runtime"
_ROLE_PASSWORD = "delibero-runtime"


def test_upgrade_creates_the_schemas_and_a_second_upgrade_does_nothing(
    delibero_database: str,
    caplog: pytest.LogCaptureFixture,
) -> None:
    config = _alembic_config()
    command.upgrade(config, "head")
    engine = create_database_engine(delibero_database)
    try:
        with engine.connect() as connection:
            assert _schema_names(connection) == [
                "delibero",
                "delibero_ask",
                "delibero_topic",
                "delibero_vote",
            ]
            assert (
                connection.execute(
                    text("SELECT nspname FROM pg_namespace WHERE nspname = 'pydantic_ai'")
                ).scalar()
                == "pydantic_ai"
            )
            assert (
                connection.execute(
                    text(
                        "SELECT table_name FROM information_schema.tables "
                        "WHERE table_schema = 'pydantic_ai' AND table_type = 'BASE TABLE'"
                    )
                ).all()
                == []
            )
            assert connection.execute(
                text(
                    "SELECT table_name FROM information_schema.tables "
                    "WHERE table_schema = 'delibero' AND table_type = 'BASE TABLE' "
                    "ORDER BY table_name"
                )
            ).scalars().all() == ["alembic_version", "ingest_run", "ingest_step", "project"]
            assert sorted(
                connection.execute(
                    text(
                        "SELECT table_schema, table_name FROM information_schema.tables "
                        "WHERE table_schema IN ('delibero_topic', 'delibero_ask', "
                        "'delibero_vote', 'public', 'ceho_core') "
                        "AND table_type = 'BASE TABLE'"
                    )
                ).all()
            ) == [
                ("delibero_topic", "project_mode"),
                ("delibero_topic", "report"),
                ("delibero_topic", "topic"),
                ("delibero_topic", "topic_run"),
            ]
            columns = connection.execute(
                text(
                    "SELECT column_name, data_type, is_nullable "
                    "FROM information_schema.columns "
                    "WHERE table_schema = 'delibero' AND table_name = 'project' "
                    "ORDER BY ordinal_position"
                )
            ).all()
            assert columns == [
                ("project_id", "text", "NO"),
                ("tenant_id", "text", "NO"),
                ("latest_bus_msg_id", "bigint", "YES"),
                ("updated_at", "timestamp with time zone", "NO"),
            ]
            assert connection.execute(
                text(
                    "SELECT a.attname FROM pg_index i "
                    "JOIN pg_attribute a ON a.attrelid = i.indrelid AND a.attnum = ANY(i.indkey) "
                    "WHERE i.indrelid = 'delibero.project'::regclass AND i.indisprimary"
                )
            ).scalars().all() == ["project_id"]
            assert (
                connection.execute(
                    text(
                        "SELECT conname FROM pg_constraint "
                        "WHERE conrelid = 'delibero.project'::regclass AND contype = 'f'"
                    )
                ).all()
                == []
            )
            assert (
                connection.execute(
                    text(
                        "SELECT column_name FROM information_schema.columns "
                        "WHERE table_schema = 'delibero' AND table_name = 'project' "
                        "AND column_name IN ('quote', 'vector', 'user_id', 'hot_user_id')"
                    )
                ).all()
                == []
            )
        before = _schema_names(engine)
        caplog.clear()
        caplog.set_level(logging.INFO, logger="alembic.runtime.migration")
        command.upgrade(config, "head")
        assert _schema_names(engine) == before
        assert not any("Running upgrade" in record.getMessage() for record in caplog.records)
    finally:
        engine.dispose()


def test_project_insert_stores_the_given_ids_and_rejects_duplicates(
    delibero_database: str,
) -> None:
    command.upgrade(_alembic_config(), "head")
    engine = create_database_engine(delibero_database)
    try:
        with engine.begin() as connection:
            connection.execute(
                text(
                    "INSERT INTO delibero.project (project_id, tenant_id) "
                    "VALUES ('project/not-a-uuid', 'tenant-1')"
                )
            )
            row = connection.execute(
                text(
                    "SELECT project_id, tenant_id, latest_bus_msg_id, updated_at "
                    "FROM delibero.project WHERE project_id = 'project/not-a-uuid'"
                )
            ).one()
        assert row.project_id == "project/not-a-uuid"
        assert row.tenant_id == "tenant-1"
        assert row.latest_bus_msg_id is None
        assert row.updated_at is not None

        with engine.begin() as connection:
            connection.execute(
                text(
                    "INSERT INTO delibero.project (project_id, tenant_id, latest_bus_msg_id) "
                    "VALUES ('wide', 'tenant-1', :bus_id)"
                ),
                {"bus_id": 2**63 - 1},
            )
        with pytest.raises(IntegrityError):
            with engine.begin() as connection:
                connection.execute(
                    text(
                        "INSERT INTO delibero.project (project_id, tenant_id) "
                        "VALUES ('project/not-a-uuid', 'other-tenant')"
                    )
                )
        with engine.connect() as connection:
            stored = connection.execute(
                text(
                    "SELECT tenant_id, latest_bus_msg_id FROM delibero.project "
                    "WHERE project_id = 'project/not-a-uuid'"
                )
            ).one()
        assert stored.tenant_id == "tenant-1"
        assert stored.latest_bus_msg_id is None

        with engine.begin() as connection:
            updated = connection.execute(
                text(
                    "UPDATE delibero.project SET updated_at = '2000-01-01T00:00:00Z' "
                    "WHERE project_id = 'project/not-a-uuid' RETURNING updated_at"
                )
            ).scalar_one()
        assert updated.year > 2000
    finally:
        engine.dispose()


@pytest.mark.parametrize(
    "statement",
    [
        "INSERT INTO delibero.project (project_id, tenant_id) VALUES (NULL, 'tenant-1')",
        "INSERT INTO delibero.project (project_id, tenant_id) VALUES ('project-1', NULL)",
        "INSERT INTO delibero.project (project_id, tenant_id) VALUES ('', 'tenant-1')",
        "INSERT INTO delibero.project (project_id, tenant_id) VALUES ('project-1', '   ')",
    ],
)
def test_project_rejects_blank_or_null_ids(delibero_database: str, statement: str) -> None:
    command.upgrade(_alembic_config(), "head")
    engine = create_database_engine(delibero_database)
    try:
        with pytest.raises(IntegrityError):
            with engine.begin() as connection:
                connection.execute(text(statement))
    finally:
        engine.dispose()


def test_latest_bus_id_rejects_a_non_integer(delibero_database: str) -> None:
    command.upgrade(_alembic_config(), "head")
    engine = create_database_engine(delibero_database)
    try:
        with pytest.raises(DBAPIError):
            with engine.begin() as connection:
                connection.execute(
                    text(
                        "INSERT INTO delibero.project "
                        "(project_id, tenant_id, latest_bus_msg_id) "
                        "VALUES ('project-1', 'tenant-1', 'nope')"
                    )
                )
    finally:
        engine.dispose()


def test_runtime_role_cannot_read_a_producer_schema(delibero_database: str) -> None:
    command.upgrade(_alembic_config(), "head")
    admin = create_database_engine(delibero_database)
    admin.update_execution_options(isolation_level="AUTOCOMMIT")
    database = make_url(delibero_database).database
    with admin.connect() as connection:
        connection.execute(text(f"CREATE ROLE {_ROLE} NOINHERIT LOGIN PASSWORD '{_ROLE_PASSWORD}'"))
        connection.execute(text("CREATE SCHEMA producer_probe"))
        connection.execute(text("CREATE TABLE producer_probe.secret (id integer)"))
        connection.execute(text("REVOKE ALL ON SCHEMA producer_probe FROM PUBLIC"))
        connection.execute(text(f'GRANT CONNECT ON DATABASE "{database}" TO {_ROLE}'))
        connection.execute(text(f"GRANT USAGE ON SCHEMA delibero TO {_ROLE}"))
        connection.execute(text(f"GRANT SELECT ON delibero.project TO {_ROLE}"))
    admin.dispose()

    runtime_url = (
        make_url(delibero_database)
        .set(username=_ROLE, password=_ROLE_PASSWORD)
        .render_as_string(hide_password=False)
    )
    stop = threading.Event()
    stop.set()
    assert (
        run(
            {
                "LOG_LEVEL": "INFO",
                "DELIBERO_DATABASE_URL": runtime_url,
                "DELIBERO_EMBEDDING_MODEL_ID": "text-model",
                "DELIBERO_PROMPT_VERSION": "prompt-1",
                "DELIBERO_TENANT_ID": "tenant-1",
                "DELIBERO_BUS_URL": "pgmq://ceho",
                "DELIBERO_QDRANT_URL": "http://qdrant:6333",
                "DELIBERO_LLM_MODEL": "openrouter/anthropic/claude-3.5-sonnet",
            },
            stop_event=stop,
        )
        == 0
    )
    engine = create_database_engine(runtime_url)
    try:
        with engine.connect() as connection:
            assert (
                connection.execute(text("SELECT latest_bus_msg_id FROM delibero.project")).all()
                == []
            )
            with pytest.raises(DBAPIError):
                connection.execute(text("SELECT * FROM producer_probe.secret"))
    finally:
        engine.dispose()


def test_ingest_constraints_and_indexes_match_the_revision(delibero_database: str) -> None:
    command.upgrade(_alembic_config(), "head")
    engine = create_database_engine(delibero_database)
    try:
        with engine.connect() as connection:
            assert connection.execute(
                text(
                    "SELECT indexname FROM pg_indexes "
                    "WHERE schemaname = 'delibero' AND tablename = 'ingest_run' "
                    "ORDER BY indexname"
                )
            ).scalars().all() == ["ingest_run_event_id_key", "ingest_run_pkey"]
            assert connection.execute(
                text(
                    "SELECT indexname FROM pg_indexes "
                    "WHERE schemaname = 'delibero' AND tablename = 'ingest_step' "
                    "ORDER BY indexname"
                )
            ).scalars().all() == ["ingest_step_pkey"]
            assert connection.execute(
                text(
                    "SELECT conname FROM pg_constraint "
                    "WHERE conrelid = 'delibero.ingest_run'::regclass ORDER BY conname"
                )
            ).scalars().all() == [
                "ingest_run_event_id_check",
                "ingest_run_event_id_key",
                "ingest_run_event_type_check",
                "ingest_run_pkey",
                "ingest_run_project_id_fkey",
                "ingest_run_session_id_check",
                "ingest_run_status_check",
            ]
            assert connection.execute(
                text(
                    "SELECT conname FROM pg_constraint "
                    "WHERE conrelid = 'delibero.ingest_step'::regclass ORDER BY conname"
                )
            ).scalars().all() == [
                "ingest_step_attempt_count_check",
                "ingest_step_pkey",
                "ingest_step_run_id_fkey",
                "ingest_step_status_check",
                "ingest_step_step_check",
            ]
            forbidden = connection.execute(
                text(
                    "SELECT column_name FROM information_schema.columns "
                    "WHERE table_schema = 'delibero' "
                    "AND table_name IN ('ingest_run', 'ingest_step') "
                    "AND column_name IN "
                    "('quote', 'vector', 'payload', 'text', 'embedding', 'audio')"
                )
            ).all()
            assert forbidden == []
    finally:
        engine.dispose()


def _alembic_config() -> Config:
    config = Config()
    config.set_main_option("script_location", str(ROOT / "delibero" / "alembic"))
    return config


def _schema_names(source: Engine | Connection) -> list[str]:
    statement = text(
        "SELECT nspname FROM pg_namespace WHERE nspname LIKE 'delibero%' ORDER BY nspname"
    )
    if isinstance(source, Engine):
        with source.connect() as connection:
            return list(connection.execute(statement).scalars().all())
    return list(source.execute(statement).scalars().all())
