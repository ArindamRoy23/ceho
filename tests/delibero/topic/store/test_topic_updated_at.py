"""Topic table metadata the Alembic revision must carry."""

from __future__ import annotations

from delibero.utils.db import create_database_engine
from sqlalchemy import text

from alembic import command
from tests.delibero.conftest import alembic_config


def test_topic_revision_adds_updated_at(migrated_database: str) -> None:
    engine = create_database_engine(migrated_database)
    try:
        with engine.connect() as connection:
            column = connection.execute(
                text(
                    "SELECT data_type, is_nullable FROM information_schema.columns "
                    "WHERE table_schema = 'delibero_topic' AND table_name = 'topic' "
                    "AND column_name = 'updated_at'"
                )
            ).one_or_none()
            trigger = connection.execute(
                text(
                    "SELECT tgname FROM pg_trigger "
                    "WHERE tgrelid = 'delibero_topic.topic'::regclass "
                    "AND tgname = 'topic_set_updated_at'"
                )
            ).scalar_one_or_none()
    finally:
        engine.dispose()

    assert column == ("timestamp with time zone", "NO")
    assert trigger == "topic_set_updated_at"


def test_upgrade_head_is_idempotent_after_updated_at(delibero_database: str) -> None:
    command.upgrade(alembic_config(), "head")
    command.upgrade(alembic_config(), "head")
