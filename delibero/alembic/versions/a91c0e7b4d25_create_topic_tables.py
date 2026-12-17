"""create topic tables

Revision ID: a91c0e7b4d25
Revises: c4e8a1b07d32
Create Date: 2026-12-15 14:30:00.000000

"""

from collections.abc import Sequence

import sqlalchemy as sa
from sqlalchemy.dialects import postgresql

from alembic import op

revision: str = "a91c0e7b4d25"
down_revision: str | Sequence[str] | None = "c4e8a1b07d32"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

_EMPTY_DOCUMENT = """'{"head": null, "blocks": {}, "sentences": {}}'::jsonb"""


def upgrade() -> None:
    """Add the topic-report tables. Checks are written by hand. A topic has no fingerprint."""
    op.create_table(
        "project_mode",
        sa.Column("project_id", sa.Text(), nullable=False),
        sa.Column("mode", sa.Text(), nullable=False),
        sa.CheckConstraint(
            "mode IN ('strict', 'loose', 'agent')",
            name="project_mode_mode_check",
        ),
        sa.CheckConstraint("btrim(project_id) <> ''", name="project_mode_project_id_check"),
        sa.ForeignKeyConstraint(
            ["project_id"],
            ["delibero.project.project_id"],
            name="project_mode_project_id_fkey",
        ),
        sa.PrimaryKeyConstraint("project_id", name="project_mode_pkey"),
        schema="delibero_topic",
    )
    op.create_table(
        "topic_run",
        sa.Column("id", sa.Uuid(), nullable=False),
        sa.Column("project_id", sa.Text(), nullable=False),
        sa.Column("fingerprint", sa.BigInteger(), nullable=True),
        sa.Column(
            "routing",
            postgresql.JSONB(),
            server_default=sa.text("'[]'::jsonb"),
            nullable=False,
        ),
        sa.Column("status", sa.Text(), nullable=False),
        sa.Column(
            "started_at",
            sa.DateTime(timezone=True),
            server_default=sa.text("now()"),
            nullable=False,
        ),
        sa.Column("finished_at", sa.DateTime(timezone=True), nullable=True),
        sa.CheckConstraint(
            "status IN ('running', 'done', 'failed')",
            name="topic_run_status_check",
        ),
        sa.CheckConstraint(
            "status <> 'done' OR fingerprint IS NOT NULL",
            name="topic_run_fingerprint_check",
        ),
        sa.CheckConstraint(
            "status <> 'running' OR (fingerprint IS NULL AND finished_at IS NULL)",
            name="topic_run_running_check",
        ),
        sa.ForeignKeyConstraint(
            ["project_id"],
            ["delibero.project.project_id"],
            name="topic_run_project_id_fkey",
        ),
        sa.PrimaryKeyConstraint("id", name="topic_run_pkey"),
        schema="delibero_topic",
    )
    op.create_table(
        "topic",
        sa.Column("id", sa.Uuid(), nullable=False),
        sa.Column("project_id", sa.Text(), nullable=False),
        sa.Column("tenant_id", sa.Text(), nullable=False),
        sa.Column("subject", sa.Text(), nullable=False),
        sa.Column("origin", sa.Text(), nullable=False),
        sa.Column(
            "document",
            postgresql.JSONB(),
            server_default=sa.text(_EMPTY_DOCUMENT),
            nullable=False,
        ),
        sa.Column("block_high", sa.Integer(), server_default=sa.text("0"), nullable=False),
        sa.Column("sentence_high", sa.Integer(), server_default=sa.text("0"), nullable=False),
        sa.Column(
            "created_at",
            sa.DateTime(timezone=True),
            server_default=sa.text("now()"),
            nullable=False,
        ),
        sa.CheckConstraint("origin IN ('user', 'agent')", name="topic_origin_check"),
        sa.CheckConstraint("btrim(subject) <> ''", name="topic_subject_check"),
        sa.CheckConstraint("btrim(tenant_id) <> ''", name="topic_tenant_id_check"),
        sa.CheckConstraint("btrim(project_id) <> ''", name="topic_project_id_check"),
        sa.CheckConstraint("block_high >= 0", name="topic_block_high_check"),
        sa.CheckConstraint("sentence_high >= 0", name="topic_sentence_high_check"),
        sa.ForeignKeyConstraint(
            ["project_id"],
            ["delibero.project.project_id"],
            name="topic_project_id_fkey",
        ),
        sa.PrimaryKeyConstraint("id", name="topic_pkey"),
        schema="delibero_topic",
    )
    op.create_table(
        "report",
        sa.Column("id", sa.Uuid(), nullable=False),
        sa.Column("topic_id", sa.Uuid(), nullable=False),
        sa.Column("operations", postgresql.JSONB(), nullable=False),
        sa.Column("snapshot", postgresql.JSONB(), nullable=True),
        sa.Column(
            "created_at",
            sa.DateTime(timezone=True),
            server_default=sa.text("now()"),
            nullable=False,
        ),
        sa.ForeignKeyConstraint(
            ["topic_id"],
            ["delibero_topic.topic.id"],
            name="report_topic_id_fkey",
        ),
        sa.PrimaryKeyConstraint("id", name="report_pkey"),
        schema="delibero_topic",
    )


def downgrade() -> None:
    """Drop the report, the topic it cites, the run, and the mode."""
    op.drop_table("report", schema="delibero_topic")
    op.drop_table("topic", schema="delibero_topic")
    op.drop_table("topic_run", schema="delibero_topic")
    op.drop_table("project_mode", schema="delibero_topic")
