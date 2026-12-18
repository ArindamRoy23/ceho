"""Pydantic AI step history. The harness owns the tables in ``pydantic_ai``."""

from __future__ import annotations

import asyncpg
from pydantic_ai_harness import StepPersistence
from pydantic_ai_harness.step_persistence import PostgresStepStore

SCHEMA = "pydantic_ai"
TABLE = "step_persistence"


class _Acquire:
    def __init__(self, dsn: str) -> None:
        self._dsn = dsn
        self._connection: asyncpg.Connection | None = None

    async def __aenter__(self) -> asyncpg.Connection:
        connection = await asyncpg.connect(self._dsn)
        await connection.execute(f"SET search_path TO {SCHEMA}")
        self._connection = connection
        return connection

    async def __aexit__(self, *_exc: object) -> None:
        if self._connection is not None:
            await self._connection.close()


class SearchPathPool:
    """One asyncpg connection per acquire, with ``search_path`` set to ``pydantic_ai``.

    ``PostgresStepStore`` creates unqualified tables. The path is what puts them
    in that schema. The pool does not create the schema and does not close a
    process-wide pool; each acquire opens and closes its own connection.
    """

    def __init__(self, database_url: str) -> None:
        self._dsn = _asyncpg_dsn(database_url)

    def acquire(self) -> _Acquire:
        return _Acquire(self._dsn)


def step_persistence(database_url: str, agent_name: str) -> StepPersistence:
    """A step-persistence capability whose tables live in ``pydantic_ai``."""
    store = PostgresStepStore(SearchPathPool(database_url), table=TABLE, media_store=None)
    return StepPersistence(store=store, agent_name=agent_name)


def _asyncpg_dsn(database_url: str) -> str:
    if database_url.startswith("postgresql+psycopg://"):
        return "postgresql://" + database_url.removeprefix("postgresql+psycopg://")
    if database_url.startswith("postgres://"):
        return "postgresql://" + database_url.removeprefix("postgres://")
    return database_url
