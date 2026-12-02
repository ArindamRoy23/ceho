"""Mapped classes for the Delibero control plane.

``delibero.project`` is the only table. The feature schemas exist so a later
feature does not create its tables here. These classes are the schema source
of truth. They have no foreign key to a producer table.
"""

from __future__ import annotations

from datetime import datetime

from sqlalchemy import BigInteger, CheckConstraint, DateTime, MetaData, Text, text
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
