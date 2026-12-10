"""Create the initial AVR Next schema.

Revision ID: 0001_cli
"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = "0001_cli"
down_revision: str | None = None
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    """Create proxy, project, attempt, constraint, and index structures."""
    op.create_table(
        "proxy_profiles",
        sa.Column("id", sa.String(36), primary_key=True),
        sa.Column("name", sa.String(100), nullable=False, unique=True),
        sa.Column("protocol", sa.String(10), nullable=False),
        sa.Column("host", sa.String(255), nullable=False),
        sa.Column("port", sa.Integer(), nullable=False),
        sa.Column("username", sa.String(), nullable=True),
        sa.Column("secret_reference", sa.String(), nullable=True),
        sa.Column("enabled", sa.Boolean(), nullable=False),
        sa.Column(
            "last_health_check_at", sa.DateTime(timezone=True), nullable=True
        ),
        sa.Column("health_status", sa.String(), nullable=False),
    )
    op.add_column(
        "proxy_profiles",
        sa.Column("quarantine_until", sa.DateTime(timezone=True)),
    )
    op.add_column(
        "proxy_profiles",
        sa.Column(
            "consecutive_failures",
            sa.Integer(),
            nullable=False,
            server_default="0",
        ),
    )
    op.create_table(
        "proxy_pools",
        sa.Column("id", sa.String(36), primary_key=True),
        sa.Column("name", sa.String(100), nullable=False, unique=True),
        sa.Column("cursor", sa.Integer(), nullable=False, server_default="0"),
    )
    op.create_table(
        "proxy_pool_members",
        sa.Column(
            "pool_id",
            sa.String(36),
            sa.ForeignKey("proxy_pools.id", ondelete="CASCADE"),
            primary_key=True,
        ),
        sa.Column(
            "proxy_id",
            sa.String(36),
            sa.ForeignKey("proxy_profiles.id", ondelete="CASCADE"),
            primary_key=True,
        ),
    )
    op.create_table(
        "projects",
        sa.Column("id", sa.String(36), primary_key=True),
        sa.Column("adapter_id", sa.String(100), nullable=False),
        sa.Column("source_url", sa.Text(), nullable=False),
        sa.Column("external_id", sa.String(255), nullable=False),
        sa.Column("nickname", sa.String(), nullable=True),
        sa.Column("enabled", sa.Boolean(), nullable=False),
        sa.Column("priority", sa.Integer(), nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("updated_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column(
            "last_attempt_at", sa.DateTime(timezone=True), nullable=True
        ),
        sa.Column(
            "last_success_at", sa.DateTime(timezone=True), nullable=True
        ),
        sa.Column(
            "next_eligible_at", sa.DateTime(timezone=True), nullable=True
        ),
        sa.Column(
            "next_attempt_at", sa.DateTime(timezone=True), nullable=True
        ),
        sa.Column(
            "execution_state",
            sa.String(40),
            nullable=False,
            server_default="ready",
        ),
        sa.Column(
            "consecutive_failures",
            sa.Integer(),
            nullable=False,
            server_default="0",
        ),
        sa.Column("proxy_profile_id", sa.String(36), nullable=True),
        sa.Column(
            "proxy_pool_id",
            sa.String(36),
            sa.ForeignKey("proxy_pools.id", ondelete="RESTRICT"),
        ),
        sa.Column("adapter_config", sa.JSON(), nullable=False),
        sa.ForeignKeyConstraint(
            ["proxy_profile_id"], ["proxy_profiles.id"], ondelete="SET NULL"
        ),
        sa.UniqueConstraint("adapter_id", "external_id", "nickname"),
    )
    op.create_index(
        "ix_projects_schedule",
        "projects",
        ["enabled", "execution_state", "next_attempt_at"],
    )
    op.create_table(
        "vote_attempts",
        sa.Column("id", sa.Integer(), primary_key=True, autoincrement=True),
        sa.Column("project_id", sa.String(36), nullable=False),
        sa.Column("started_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("finished_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("status", sa.String(40), nullable=False),
        sa.Column("message", sa.Text(), nullable=False),
        sa.Column(
            "next_eligible_at", sa.DateTime(timezone=True), nullable=True
        ),
        sa.Column("adapter_id", sa.String(100), nullable=False),
        sa.Column("duration_ms", sa.Integer(), nullable=False),
        sa.Column("diagnostic_metadata", sa.JSON(), nullable=False),
        sa.ForeignKeyConstraint(
            ["project_id"], ["projects.id"], ondelete="CASCADE"
        ),
    )
    op.create_index(
        "ix_vote_attempts_project_id", "vote_attempts", ["project_id"]
    )


def downgrade() -> None:
    """Drop the initial schema in dependency order."""
    op.drop_index("ix_vote_attempts_project_id", table_name="vote_attempts")
    op.drop_table("vote_attempts")
    op.drop_index("ix_projects_schedule", table_name="projects")
    op.drop_table("projects")
    op.drop_table("proxy_pool_members")
    op.drop_table("proxy_pools")
    op.drop_table("proxy_profiles")
