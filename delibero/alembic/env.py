"""Alembic environment for the Delibero schemas.

Reads ``DELIBERO_DATABASE_URL`` only. The producer's ``DATABASE_URL`` is not
consulted, so a hot migration and a Delibero migration cannot share a history.
"""

import os
from logging.config import fileConfig

import delibero.topic.store.models  # noqa: F401
from delibero.pipeline.models import SCHEMAS, Base
from delibero.utils.db import postgres_driver_url
from sqlalchemy import engine_from_config, pool, text

from alembic import context

config = context.config

if config.config_file_name is not None:
    fileConfig(config.config_file_name)

target_metadata = Base.metadata


def database_url() -> str:
    url = os.environ.get("DELIBERO_DATABASE_URL", "").strip()
    if not url:
        raise RuntimeError("DELIBERO_DATABASE_URL is not set")
    return postgres_driver_url(url)


def include_name(name: str | None, type_: str, parent_names: object) -> bool:
    if type_ == "schema":
        return name in SCHEMAS
    return True


def run_migrations_offline() -> None:
    context.configure(
        url=database_url(),
        target_metadata=target_metadata,
        literal_binds=True,
        dialect_opts={"paramstyle": "named"},
        include_schemas=True,
        include_name=include_name,
        version_table_schema="delibero",
    )

    with context.begin_transaction():
        context.run_migrations()


def run_migrations_online() -> None:
    section = config.get_section(config.config_ini_section)
    if section is None:
        raise RuntimeError("alembic.ini is missing the alembic section")
    section["sqlalchemy.url"] = database_url()
    connectable = engine_from_config(
        section,
        prefix="sqlalchemy.",
        poolclass=pool.NullPool,
    )

    with connectable.connect() as connection:
        connection.execute(text("CREATE SCHEMA IF NOT EXISTS delibero"))
        connection.commit()
        context.configure(
            connection=connection,
            target_metadata=target_metadata,
            include_schemas=True,
            include_name=include_name,
            version_table_schema="delibero",
        )

        with context.begin_transaction():
            context.run_migrations()


if context.is_offline_mode():
    run_migrations_offline()
else:
    run_migrations_online()
