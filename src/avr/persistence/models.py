"""SQLAlchemy persistence records."""

from datetime import datetime
from typing import Any

from sqlalchemy import (
    JSON,
    Boolean,
    DateTime,
    ForeignKey,
    Index,
    Integer,
    String,
    Text,
    UniqueConstraint,
)
from sqlalchemy.orm import DeclarativeBase, Mapped, mapped_column, relationship


class Base(DeclarativeBase):
    """Declarative persistence base."""


class ProxyRecord(Base):
    """Static proxy profile record; password material is never stored here."""

    __tablename__ = "proxy_profiles"
    id: Mapped[str] = mapped_column(String(36), primary_key=True)
    name: Mapped[str] = mapped_column(String(100), unique=True)
    protocol: Mapped[str] = mapped_column(String(10))
    host: Mapped[str] = mapped_column(String(255))
    port: Mapped[int] = mapped_column(Integer)
    username: Mapped[str | None]
    secret_reference: Mapped[str | None]
    enabled: Mapped[bool] = mapped_column(Boolean, default=True)
    last_health_check_at: Mapped[datetime | None] = mapped_column(
        DateTime(timezone=True)
    )
    health_status: Mapped[str] = mapped_column(default="unknown")
    quarantine_until: Mapped[datetime | None] = mapped_column(
        DateTime(timezone=True)
    )
    consecutive_failures: Mapped[int] = mapped_column(default=0)


class ProjectRecord(Base):
    """Configured voting project record."""

    __tablename__ = "projects"
    __table_args__ = (
        UniqueConstraint("adapter_id", "external_id", "nickname"),
    )
    id: Mapped[str] = mapped_column(String(36), primary_key=True)
    adapter_id: Mapped[str] = mapped_column(String(100))
    source_url: Mapped[str] = mapped_column(Text)
    external_id: Mapped[str] = mapped_column(String(255))
    nickname: Mapped[str | None]
    enabled: Mapped[bool] = mapped_column(Boolean, default=True)
    priority: Mapped[int] = mapped_column(Integer, default=100)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))
    updated_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))
    last_attempt_at: Mapped[datetime | None] = mapped_column(
        DateTime(timezone=True)
    )
    last_success_at: Mapped[datetime | None] = mapped_column(
        DateTime(timezone=True)
    )
    next_eligible_at: Mapped[datetime | None] = mapped_column(
        DateTime(timezone=True)
    )
    next_attempt_at: Mapped[datetime | None] = mapped_column(
        DateTime(timezone=True)
    )
    execution_state: Mapped[str] = mapped_column(String(40), default="ready")
    consecutive_failures: Mapped[int] = mapped_column(Integer, default=0)
    proxy_profile_id: Mapped[str | None] = mapped_column(
        ForeignKey("proxy_profiles.id", ondelete="SET NULL")
    )
    proxy_pool_id: Mapped[str | None] = mapped_column(
        ForeignKey("proxy_pools.id", ondelete="RESTRICT")
    )
    adapter_config: Mapped[dict[str, Any]] = mapped_column(JSON, default=dict)
    attempts: Mapped[list[VoteAttemptRecord]] = relationship(
        cascade="all, delete-orphan"
    )


class VoteAttemptRecord(Base):
    """Immutable record of an engine execution."""

    __tablename__ = "vote_attempts"
    id: Mapped[int] = mapped_column(primary_key=True, autoincrement=True)
    project_id: Mapped[str] = mapped_column(
        ForeignKey("projects.id", ondelete="CASCADE"), index=True
    )
    started_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))
    finished_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))
    status: Mapped[str] = mapped_column(String(40))
    message: Mapped[str] = mapped_column(Text)
    next_eligible_at: Mapped[datetime | None] = mapped_column(
        DateTime(timezone=True)
    )
    adapter_id: Mapped[str] = mapped_column(String(100))
    duration_ms: Mapped[int]
    diagnostic_metadata: Mapped[dict[str, Any]] = mapped_column(
        JSON, default=dict
    )


class ProxyPoolRecord(Base):
    """A named pool with a persistent round-robin cursor."""

    __tablename__ = "proxy_pools"
    id: Mapped[str] = mapped_column(String(36), primary_key=True)
    name: Mapped[str] = mapped_column(String(100), unique=True)
    cursor: Mapped[int] = mapped_column(default=0)


class ExecutionRecord(Base):
    """Durable intent and resolution journal, separate from vote outcomes."""

    __tablename__ = "execution_journal"
    id: Mapped[str] = mapped_column(String(36), primary_key=True)
    project_id: Mapped[str] = mapped_column(
        ForeignKey("projects.id", ondelete="CASCADE"), index=True
    )
    # Historical route ID survives proxy removal; never store its URL/secret.
    proxy_id: Mapped[str | None] = mapped_column(String(36))
    started_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))
    finished_at: Mapped[datetime | None] = mapped_column(
        DateTime(timezone=True)
    )
    resolved_at: Mapped[datetime | None] = mapped_column(
        DateTime(timezone=True)
    )
    state: Mapped[str] = mapped_column(String(20), default="started")
    resolution: Mapped[str | None] = mapped_column(String(30))
    retry_after: Mapped[datetime | None] = mapped_column(
        DateTime(timezone=True)
    )
    __table_args__ = (
        Index(
            "uq_execution_journal_unresolved",
            "project_id",
            unique=True,
            sqlite_where=resolved_at.is_(None),
        ),
    )


class PoolMemberRecord(Base):
    """Explicit membership in a proxy pool."""

    __tablename__ = "proxy_pool_members"
    pool_id: Mapped[str] = mapped_column(
        ForeignKey("proxy_pools.id", ondelete="CASCADE"), primary_key=True
    )
    proxy_id: Mapped[str] = mapped_column(
        ForeignKey("proxy_profiles.id", ondelete="CASCADE"), primary_key=True
    )
