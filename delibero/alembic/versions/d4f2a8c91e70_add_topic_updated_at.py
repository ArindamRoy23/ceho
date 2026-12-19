"""add topic updated_at

Revision ID: d4f2a8c91e70
Revises: b3e91c0a7d44
Create Date: 2026-12-18 22:50:00.000000

"""

from collections.abc import Sequence

import sqlalchemy as sa

from alembic import op

revision: str = "d4f2a8c91e70"
down_revision: str | Sequence[str] | None = "b3e91c0a7d44"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    """Record when a topic edition last changed. The trigger owns later updates."""
    op.add_column(
        "topic",
        sa.Column(
            "updated_at",
            sa.DateTime(timezone=True),
            server_default=sa.text("now()"),
            nullable=False,
        ),
        schema="delibero_topic",
    )
    op.execute(
        """
        CREATE TRIGGER topic_set_updated_at
            BEFORE UPDATE ON delibero_topic.topic
            FOR EACH ROW EXECUTE FUNCTION delibero.set_updated_at()
        """.strip()
    )


def downgrade() -> None:
    """Drop the topic update trigger and the column."""
    op.execute("DROP TRIGGER IF EXISTS topic_set_updated_at ON delibero_topic.topic")
    op.drop_column("topic", "updated_at", schema="delibero_topic")
