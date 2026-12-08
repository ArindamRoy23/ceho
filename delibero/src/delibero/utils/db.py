"""Database engine for Delibero. The URL is the only connection this process opens."""

from __future__ import annotations

from sqlalchemy import Engine, create_engine
from sqlalchemy.exc import SQLAlchemyError

from delibero.logging import get_logger

logger = get_logger(__name__)

_CONNECT_TIMEOUT_SECONDS = 5


def postgres_driver_url(database_url: str) -> str:
    """Return a SQLAlchemy URL that uses the psycopg driver."""
    if database_url.startswith("postgresql+"):
        return database_url
    if database_url.startswith("postgresql://"):
        return "postgresql+psycopg://" + database_url.removeprefix("postgresql://")
    if database_url.startswith("postgres://"):
        return "postgresql+psycopg://" + database_url.removeprefix("postgres://")
    return database_url


def create_database_engine(database_url: str) -> Engine:
    """Open an engine. The connection is not made until the first use."""
    return create_engine(
        postgres_driver_url(database_url),
        pool_pre_ping=True,
        connect_args={"connect_timeout": _CONNECT_TIMEOUT_SECONDS},
    )


def database_reachable(engine: Engine) -> bool:
    """Return whether ``SELECT 1`` succeeds. The caller decides how to exit.

    The driver error is not logged. Its text repeats the database URL.
    """
    logger.debug("database check started")
    try:
        with engine.connect() as connection:
            connection.exec_driver_sql("SELECT 1")
    except SQLAlchemyError as error:
        logger.error("database check failed", error=type(error).__name__)
        return False
    logger.debug("database check finished")
    return True
