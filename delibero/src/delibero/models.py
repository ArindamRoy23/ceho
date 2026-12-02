"""Mapped classes for the Delibero control plane.

``delibero.project``, ``ingest_run``, and ``ingest_step`` are the pipeline
tables. Feature schemas stay empty until a feature issue adds its own tables.
These classes are the schema source of truth. They have no foreign key to a
producer table.
"""

from __future__ import annotations

from datetime import datetime

from sqlalchemy import (
    BigInteger,
    CheckConstraint,
    DateTime,
    ForeignKey,
    Integer,
    MetaData,
    Text,
    UniqueConstraint,
    text,
)
from sqlalchemy.dialects.postgresql import JSONB
from sqlalchemy.orm import DeclarativeBase, Mapped, mapped_column

SCHEMA = "delibero"
FEATURE_SCHEMAS = ("delibero_topic", "delibero_ask", "delibero_vote")
SCHEMAS = (SCHEMA, *FEATURE_SCHEMAS)

SET_UPDATED_AT_FUNCTION = """
CREATE OR REPLACE FUNCTION delibero.set_updated_at()
RETURNS trigger
LANGUAGE plpgsql
AS $$
BEGIN
    NEW.updated_at = now();
    RETURN NEW;
END;
$$;
"""


def updated_at_trigger_statements(table_names: tuple[str, ...]) -> tuple[str, ...]:
    """Build BEFORE UPDATE triggers for the named Delibero tables."""
    return tuple(
        f"""
        CREATE TRIGGER {table_name}_set_updated_at
            BEFORE UPDATE ON delibero.{table_name}
            FOR EACH ROW EXECUTE FUNCTION delibero.set_updated_at()
        """.strip()
        for table_name in table_names
    )


class Base(DeclarativeBase):
    metadata = MetaData(schema=SCHEMA)


class Project(Base):
    """One hot project, stored by the ids the event already carries."""

    __tablename__ = "project"
    __table_args__ = (
        CheckConstraint("btrim(project_id) <> ''", name="project_project_id_check"),
        CheckConstraint("btrim(tenant_id) <> ''", name="project_tenant_id_check"),
    )

    project_id: Mapped[str] = mapped_column(Text, primary_key=True)
    tenant_id: Mapped[str] = mapped_column(Text, nullable=False)
    latest_bus_msg_id: Mapped[int | None] = mapped_column(BigInteger, nullable=True)
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True),
        nullable=False,
        server_default=text("now()"),
    )


class IngestRun(Base):
    """One accepted or rejected bus message. The payload stays on the bus."""

    __tablename__ = "ingest_run"
    __table_args__ = (
        UniqueConstraint("event_id", name="ingest_run_event_id_key"),
        CheckConstraint(
            "status IN ('accepted', 'done', 'failed')",
            name="ingest_run_status_check",
        ),
        CheckConstraint("btrim(event_id) <> ''", name="ingest_run_event_id_check"),
        CheckConstraint("btrim(event_type) <> ''", name="ingest_run_event_type_check"),
        CheckConstraint(
            "session_id IS NULL OR btrim(session_id) <> ''",
            name="ingest_run_session_id_check",
        ),
    )

    bus_msg_id: Mapped[int] = mapped_column(BigInteger, primary_key=True)
    event_id: Mapped[str] = mapped_column(Text, nullable=False)
    event_type: Mapped[str] = mapped_column(Text, nullable=False)
    project_id: Mapped[str] = mapped_column(
        Text,
        ForeignKey("delibero.project.project_id", name="ingest_run_project_id_fkey"),
        nullable=False,
    )
    session_id: Mapped[str | None] = mapped_column(Text, nullable=True)
    status: Mapped[str] = mapped_column(Text, nullable=False)
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True),
        nullable=False,
        server_default=text("now()"),
    )
    finished_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)


class IngestStep(Base):
    """One step of a run. The claim predicate is a pending step at attempt 0."""

    __tablename__ = "ingest_step"
    __table_args__ = (
        CheckConstraint(
            "status IN ('pending', 'done', 'failed')",
            name="ingest_step_status_check",
        ),
        CheckConstraint(
            "step IN ('new', 'vectorize', 'memory', 'delete', 'finalize')",
            name="ingest_step_step_check",
        ),
        CheckConstraint("attempt_count >= 0", name="ingest_step_attempt_count_check"),
    )

    run_id: Mapped[int] = mapped_column(
        BigInteger,
        ForeignKey("delibero.ingest_run.bus_msg_id", name="ingest_step_run_id_fkey"),
        primary_key=True,
    )
    step: Mapped[str] = mapped_column(Text, primary_key=True)
    status: Mapped[str] = mapped_column(Text, nullable=False)
    attempt_count: Mapped[int] = mapped_column(Integer, nullable=False, server_default=text("0"))
    details: Mapped[dict[str, object]] = mapped_column(
        "metadata",
        JSONB,
        nullable=False,
        server_default=text("'{}'::jsonb"),
    )
    last_error: Mapped[str | None] = mapped_column(Text, nullable=True)
