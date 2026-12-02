"""create ingest run and ingest step

Revision ID: c4e8a1b07d32
Revises: e7b1c4a92d08
Create Date: 2026-12-02 11:30:00.000000

"""

from collections.abc import Sequence

import sqlalchemy as sa
from sqlalchemy.dialects import postgresql

from alembic import op

revision: str = "c4e8a1b07d32"
down_revision: str | Sequence[str] | None = "e7b1c4a92d08"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    """Add the run and its steps. Checks are written by hand."""
    op.create_table(
        "ingest_run",
        sa.Column("bus_msg_id", sa.BigInteger(), nullable=False),
        sa.Column("event_id", sa.Text(), nullable=False),
        sa.Column("event_type", sa.Text(), nullable=False),
        sa.Column("project_id", sa.Text(), nullable=False),
        sa.Column("session_id", sa.Text(), nullable=True),
        sa.Column("status", sa.Text(), nullable=False),
        sa.Column(
            "created_at",
            sa.DateTime(timezone=True),
            server_default=sa.text("now()"),
            nullable=False,
        ),
        sa.Column("finished_at", sa.DateTime(timezone=True), nullable=True),
        sa.CheckConstraint(
            "status IN ('accepted', 'done', 'failed')",
            name="ingest_run_status_check",
        ),
        sa.CheckConstraint("btrim(event_id) <> ''", name="ingest_run_event_id_check"),
        sa.CheckConstraint("btrim(event_type) <> ''", name="ingest_run_event_type_check"),
        sa.CheckConstraint(
            "session_id IS NULL OR btrim(session_id) <> ''",
            name="ingest_run_session_id_check",
        ),
        sa.ForeignKeyConstraint(
            ["project_id"],
            ["delibero.project.project_id"],
            name="ingest_run_project_id_fkey",
        ),
        sa.PrimaryKeyConstraint("bus_msg_id", name="ingest_run_pkey"),
        sa.UniqueConstraint("event_id", name="ingest_run_event_id_key"),
        schema="delibero",
    )
    op.create_table(
        "ingest_step",
        sa.Column("run_id", sa.BigInteger(), nullable=False),
        sa.Column("step", sa.Text(), nullable=False),
        sa.Column("status", sa.Text(), nullable=False),
        sa.Column("attempt_count", sa.Integer(), server_default=sa.text("0"), nullable=False),
        sa.Column(
            "metadata",
            postgresql.JSONB(),
            server_default=sa.text("'{}'::jsonb"),
            nullable=False,
        ),
        sa.Column("last_error", sa.Text(), nullable=True),
        sa.CheckConstraint(
            "status IN ('pending', 'done', 'failed')",
            name="ingest_step_status_check",
        ),
        sa.CheckConstraint(
            "step IN ('new', 'vectorize', 'memory', 'delete', 'finalize')",
            name="ingest_step_step_check",
        ),
        sa.CheckConstraint("attempt_count >= 0", name="ingest_step_attempt_count_check"),
        sa.ForeignKeyConstraint(
            ["run_id"],
            ["delibero.ingest_run.bus_msg_id"],
            name="ingest_step_run_id_fkey",
        ),
        sa.PrimaryKeyConstraint("run_id", "step", name="ingest_step_pkey"),
        schema="delibero",
    )


def downgrade() -> None:
    """Drop the step table and then the run it references."""
    op.drop_table("ingest_step", schema="delibero")
    op.drop_table("ingest_run", schema="delibero")
