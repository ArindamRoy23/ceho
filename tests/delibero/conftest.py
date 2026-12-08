"""Shared Delibero database fixtures."""

from __future__ import annotations

import os
from collections.abc import Iterator
from pathlib import Path
from uuid import uuid4

import pytest
from alembic.config import Config
from delibero.config import process_environment
from delibero.utils.db import create_database_engine, postgres_driver_url
from sqlalchemy import Engine, text
from sqlalchemy.engine import make_url

from alembic import command

ROOT = Path(__file__).resolve().parents[2]
_ROLE = "delibero_runtime"


@pytest.fixture
def delibero_database(monkeypatch: pytest.MonkeyPatch) -> Iterator[str]:
    """Create an empty database and point Delibero at it."""
    process_environment()
    admin_url = os.environ.get("DATABASE_URL", "").strip()
    if not admin_url:
        pytest.skip("DATABASE_URL is not set")
    admin = create_database_engine(admin_url)
    admin.update_execution_options(isolation_level="AUTOCOMMIT")
    try:
        with admin.connect() as connection:
            connection.execute(text("SELECT 1"))
    except Exception as error:
        admin.dispose()
        pytest.skip(f"PostgreSQL is not reachable: {error}")
    name = f"delibero_{uuid4().hex[:12]}"
    producer_before = _schema_names(admin)
    with admin.connect() as connection:
        connection.execute(text(f'CREATE DATABASE "{name}" TEMPLATE template0'))
    url = (
        make_url(postgres_driver_url(admin_url))
        .set(database=name)
        .render_as_string(hide_password=False)
    )
    monkeypatch.setenv("DELIBERO_DATABASE_URL", url)
    try:
        yield url
    finally:
        with admin.connect() as connection:
            connection.execute(
                text(
                    "SELECT pg_terminate_backend(pid) FROM pg_stat_activity "
                    "WHERE datname = :name AND pid <> pg_backend_pid()"
                ),
                {"name": name},
            )
            connection.execute(text(f'DROP DATABASE IF EXISTS "{name}"'))
            connection.execute(text(f"DROP ROLE IF EXISTS {_ROLE}"))
        assert _schema_names(admin) == producer_before
        admin.dispose()


@pytest.fixture
def migrated_database(delibero_database: str) -> str:
    """Apply Delibero migrations to the empty database."""
    command.upgrade(alembic_config(), "head")
    return delibero_database


def alembic_config() -> Config:
    """Return an Alembic config that uses ``DELIBERO_DATABASE_URL``."""
    config = Config()
    config.set_main_option("script_location", str(ROOT / "delibero" / "alembic"))
    return config


def _schema_names(source: Engine) -> list[str]:
    statement = text(
        "SELECT nspname FROM pg_namespace WHERE nspname LIKE 'delibero%' ORDER BY nspname"
    )
    with source.connect() as connection:
        return list(connection.execute(statement).scalars().all())
