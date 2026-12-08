"""create delibero schemas

Revision ID: e7b1c4a92d08
Revises:
Create Date: 2026-12-01 15:50:00.000000

"""

from collections.abc import Sequence

import sqlalchemy as sa
from delibero.pipeline.models import (
    FEATURE_SCHEMAS,
    SET_UPDATED_AT_FUNCTION,
    updated_at_trigger_statements,
)

from alembic import op

revision: str = "e7b1c4a92d08"
down_revision: str | Sequence[str] | None = None
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    """Create the control-plane schema, the empty feature schemas, and project."""
    op.execute("CREATE SCHEMA IF NOT EXISTS delibero")
    for schema in FEATURE_SCHEMAS:
        op.execute(f"CREATE SCHEMA {schema}")
    op.execute(SET_UPDATED_AT_FUNCTION)
    op.create_table(
        "project",
        sa.Column("project_id", sa.Text(), nullable=False),
        sa.Column("tenant_id", sa.Text(), nullable=False),
        sa.Column("latest_bus_msg_id", sa.BigInteger(), nullable=True),
        sa.Column(
            "updated_at",
            sa.DateTime(timezone=True),
            server_default=sa.text("now()"),
            nullable=False,
        ),
        sa.CheckConstraint("btrim(project_id) <> ''", name="project_project_id_check"),
        sa.CheckConstraint("btrim(tenant_id) <> ''", name="project_tenant_id_check"),
        sa.PrimaryKeyConstraint("project_id"),
        schema="delibero",
    )
    for statement in updated_at_trigger_statements(("project",)):
        op.execute(statement)


def downgrade() -> None:
    """Drop the project table and the feature schemas.

    ``delibero`` itself stays. The Alembic version table lives in that schema.
    """
    op.execute("DROP TRIGGER IF EXISTS project_set_updated_at ON delibero.project")
    op.drop_table("project", schema="delibero")
    op.execute("DROP FUNCTION delibero.set_updated_at()")
    for schema in reversed(FEATURE_SCHEMAS):
        op.execute(f"DROP SCHEMA {schema}")
