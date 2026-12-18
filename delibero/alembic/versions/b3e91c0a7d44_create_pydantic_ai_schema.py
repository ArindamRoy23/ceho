"""create pydantic_ai schema

Revision ID: b3e91c0a7d44
Revises: a91c0e7b4d25
Create Date: 2026-12-18 12:10:00.000000

"""

from collections.abc import Sequence

from alembic import op

revision: str = "b3e91c0a7d44"
down_revision: str | Sequence[str] | None = "a91c0e7b4d25"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    """Create the empty schema Pydantic AI step persistence uses.

    The harness creates its own tables on first use. This revision does not.
    """
    op.execute("CREATE SCHEMA IF NOT EXISTS pydantic_ai")


def downgrade() -> None:
    """Drop the schema and any harness tables in it."""
    op.execute("DROP SCHEMA IF EXISTS pydantic_ai CASCADE")
