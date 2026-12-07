"""add project_id to outbox events

Revision ID: b7e4c91a2d18
Revises: a3d91c6e5b40
Create Date: 2026-12-07 08:00:00.000000

"""

from collections.abc import Sequence

import sqlalchemy as sa

from alembic import op

# revision identifiers, used by Alembic.
revision: str = "b7e4c91a2d18"
down_revision: str | Sequence[str] | None = "a3d91c6e5b40"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

SCHEMA = "ceho_core"


def upgrade() -> None:
    """Copy each session's channel id onto its outbox rows as project_id."""
    op.add_column(
        "outbox_events",
        sa.Column("project_id", sa.Text(), nullable=True),
        schema=SCHEMA,
    )
    op.execute(
        """
        UPDATE ceho_core.outbox_events AS event
        SET project_id = session.channel_id::text
        FROM ceho_core.sessions AS session
        WHERE event.tenant_id = session.tenant_id
          AND event.session_id = session.session_id
        """
    )
    op.alter_column("outbox_events", "project_id", nullable=False, schema=SCHEMA)
    op.create_check_constraint(
        "outbox_events_project_id_check",
        "outbox_events",
        "btrim(project_id) <> ''",
        schema=SCHEMA,
    )


def downgrade() -> None:
    """Remove the published project id from outbox events."""
    op.drop_constraint(
        "outbox_events_project_id_check",
        "outbox_events",
        schema=SCHEMA,
        type_="check",
    )
    op.drop_column("outbox_events", "project_id", schema=SCHEMA)
