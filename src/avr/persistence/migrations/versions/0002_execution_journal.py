"""Persist execution intent before any possible remote submission."""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = "0002_execution_journal"
down_revision: str | None = "0001_cli"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    """Add an execution journal without changing existing user data."""
    op.create_table(
        "execution_journal",
        sa.Column("id", sa.String(36), primary_key=True),
        sa.Column(
            "project_id",
            sa.String(36),
            sa.ForeignKey("projects.id", ondelete="CASCADE"),
            nullable=False,
        ),
        sa.Column("proxy_id", sa.String(36)),
        sa.Column("started_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("finished_at", sa.DateTime(timezone=True)),
        sa.Column("resolved_at", sa.DateTime(timezone=True)),
        sa.Column("state", sa.String(20), nullable=False),
        sa.Column("resolution", sa.String(30)),
        sa.Column("retry_after", sa.DateTime(timezone=True)),
    )
    op.create_index(
        "ix_execution_journal_project_id", "execution_journal", ["project_id"]
    )
    op.create_index(
        "uq_execution_journal_unresolved",
        "execution_journal",
        ["project_id"],
        unique=True,
        sqlite_where=sa.text("resolved_at IS NULL"),
    )


def downgrade() -> None:
    """Refuse to discard unresolved intents; otherwise remove the journal."""
    connection = op.get_bind()
    if connection.scalar(
        sa.text(
            "SELECT COUNT(*) FROM execution_journal WHERE resolved_at IS NULL"
        )
    ):
        raise RuntimeError("resolve unfinished executions before downgrading")
    op.drop_index("uq_execution_journal_unresolved", "execution_journal")
    op.drop_index("ix_execution_journal_project_id", "execution_journal")
    op.drop_table("execution_journal")
