"""Step history is stored in the pydantic_ai schema, not in public."""

from __future__ import annotations

from delibero.topic.run.persistence import SCHEMA, TABLE, SearchPathPool
from delibero.utils.db import create_database_engine
from pydantic_ai_harness.step_persistence import PostgresStepStore
from sqlalchemy import text


async def test_step_store_creates_tables_only_in_pydantic_ai(migrated_database: str) -> None:
    store = PostgresStepStore(SearchPathPool(migrated_database), table=TABLE, media_store=None)
    assert await store.list_runs() == []
    engine = create_database_engine(migrated_database)
    try:
        with engine.connect() as connection:
            tables = (
                connection.execute(
                    text(
                        "SELECT table_name FROM information_schema.tables "
                        "WHERE table_schema = :schema AND table_type = 'BASE TABLE' "
                        "ORDER BY table_name"
                    ),
                    {"schema": SCHEMA},
                )
                .scalars()
                .all()
            )
            public = connection.execute(
                text(
                    "SELECT table_name FROM information_schema.tables "
                    "WHERE table_schema = 'public' AND table_name LIKE 'step_persistence%'"
                )
            ).all()
    finally:
        engine.dispose()
    assert "step_persistence_runs" in tables
    assert "step_persistence_messages" in tables
    assert "step_persistence_events" in tables
    assert public == []
