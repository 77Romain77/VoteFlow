"""Persistence repositories and statistics queries."""

import builtins
from dataclasses import dataclass
from datetime import UTC, datetime
from uuid import uuid4

from sqlalchemy import case, func, select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from avr.domain.enums import ProjectExecutionState, VoteStatus
from avr.domain.errors import (
    AmbiguousProjectError,
    DuplicateProjectError,
    NotFoundError,
    RecoveryRequiredError,
)
from avr.domain.models import ParsedProject, ProjectData
from avr.domain.results import VoteResult
from avr.persistence.models import (
    ExecutionRecord,
    ProjectRecord,
    VoteAttemptRecord,
)


def utcnow() -> datetime:
    return datetime.now(UTC)


def aware(value: datetime | None) -> datetime | None:
    """Restore UTC awareness stripped by SQLite."""
    if value is not None and value.tzinfo is None:
        return value.replace(tzinfo=UTC)
    return value


def project_data(row: ProjectRecord) -> ProjectData:
    """Map a persistence record to an immutable domain project."""
    return ProjectData(
        row.id,
        row.adapter_id,
        row.source_url,
        row.external_id,
        row.nickname,
        row.enabled,
        row.priority,
        aware(row.next_eligible_at),
        aware(row.next_attempt_at),
        ProjectExecutionState(row.execution_state),
        row.consecutive_failures,
        row.proxy_profile_id,
        row.proxy_pool_id,
    )


class ProjectRepository:
    """Project persistence operations."""

    def __init__(self, session: Session) -> None:
        self.session = session

    def add(
        self,
        adapter_id: str,
        parsed: ParsedProject,
        *,
        nickname: str | None = None,
        priority: int = 100,
    ) -> ProjectData:
        nickname = nickname.strip() if nickname else None
        existing = self.session.scalar(
            select(ProjectRecord).where(
                ProjectRecord.adapter_id == adapter_id,
                ProjectRecord.external_id == parsed.external_id,
                ProjectRecord.nickname == nickname,
            )
        )
        if existing is not None:
            raise DuplicateProjectError("project and nickname already exist")
        now = utcnow()
        row = ProjectRecord(
            id=str(uuid4()),
            adapter_id=adapter_id,
            source_url=parsed.canonical_url,
            external_id=parsed.external_id,
            nickname=nickname,
            enabled=True,
            priority=priority,
            created_at=now,
            updated_at=now,
            adapter_config=dict(parsed.adapter_config),
        )
        self.session.add(row)
        try:
            self.session.commit()
        except IntegrityError as exc:
            self.session.rollback()
            raise DuplicateProjectError("project already exists") from exc
        return project_data(row)

    def get(self, identifier: str) -> ProjectRecord:
        """Resolve UUID directly or an external ID only when unambiguous."""
        row = self.session.get(ProjectRecord, identifier)
        if row is not None:
            return row
        matches = list(
            self.session.scalars(
                select(ProjectRecord)
                .where(ProjectRecord.external_id == identifier)
                .limit(2)
            )
        )
        if not matches:
            raise NotFoundError(f"project not found: {identifier}")
        if len(matches) > 1:
            raise AmbiguousProjectError(
                f"external project ID {identifier!r} is ambiguous; "
                "use the project UUID"
            )
        return matches[0]

    def list(self) -> list[ProjectData]:
        return [
            project_data(row)
            for row in self.session.scalars(
                select(ProjectRecord).order_by(
                    ProjectRecord.priority, ProjectRecord.id
                )
            )
        ]

    def due(self, now: datetime) -> builtins.list[ProjectData]:
        query = (
            select(ProjectRecord)
            .where(
                ProjectRecord.enabled.is_(True),
                ~select(ExecutionRecord.id)
                .where(
                    ExecutionRecord.project_id == ProjectRecord.id,
                    ExecutionRecord.resolved_at.is_(None),
                )
                .exists(),
                ProjectRecord.execution_state.in_(
                    (
                        ProjectExecutionState.READY.value,
                        ProjectExecutionState.WAITING.value,
                    )
                ),
                (ProjectRecord.next_attempt_at.is_(None))
                | (ProjectRecord.next_attempt_at <= now),
            )
            .order_by(
                ProjectRecord.priority,
                ProjectRecord.next_attempt_at,
                ProjectRecord.id,
            )
        )
        return [project_data(row) for row in self.session.scalars(query)]

    def set_enabled(
        self, identifier: str, enabled: bool, *, now: datetime | None = None
    ) -> None:
        """Enable or disable without bypassing known external eligibility."""
        row = self.get(identifier)
        instant = now or utcnow()
        if enabled and self.session.scalar(
            select(ExecutionRecord.id).where(
                ExecutionRecord.project_id == row.id,
                ExecutionRecord.resolved_at.is_(None),
            )
        ):
            raise RecoveryRequiredError(
                "project has an unresolved execution; use projects recover"
            )
        row.enabled = enabled
        row.updated_at = instant
        if enabled:
            row.consecutive_failures = 0
            eligible_at = aware(row.next_eligible_at)
            if eligible_at is not None and eligible_at > instant:
                row.execution_state = ProjectExecutionState.WAITING.value
                row.next_attempt_at = eligible_at
            else:
                row.execution_state = ProjectExecutionState.READY.value
                row.next_attempt_at = None
        self.session.commit()

    def remove(self, identifier: str) -> None:
        row = self.get(identifier)
        if self.session.scalar(
            select(ExecutionRecord.id).where(
                ExecutionRecord.project_id == row.id,
                ExecutionRecord.resolved_at.is_(None),
            )
        ):
            raise RecoveryRequiredError(
                "resolve the unfinished execution before removing the project"
            )
        self.session.delete(row)
        self.session.commit()

    def assign_proxy(self, project: str, proxy: str | None) -> None:
        row = self.get(project)
        row.proxy_profile_id = proxy
        row.proxy_pool_id = None
        self.session.commit()

    def record(
        self,
        project_id: str,
        result: VoteResult,
        started_at: datetime,
        finished_at: datetime,
        duration_ms: int,
        *,
        next_eligible_at: datetime | None,
        next_attempt_at: datetime | None,
        execution_state: ProjectExecutionState,
        consecutive_failures: int,
    ) -> None:
        """Persist an actual adapter execution and its independent
        scheduling state.
        """
        row = self.get(project_id)
        row.last_attempt_at = finished_at
        row.next_eligible_at = next_eligible_at
        row.next_attempt_at = next_attempt_at
        row.execution_state = execution_state.value
        row.consecutive_failures = consecutive_failures
        if result.status is VoteStatus.SUCCESS:
            row.last_success_at = finished_at
        self.session.add(
            VoteAttemptRecord(
                project_id=row.id,
                started_at=started_at,
                finished_at=finished_at,
                status=result.status.value,
                message=result.message,
                next_eligible_at=next_eligible_at,
                adapter_id=row.adapter_id,
                duration_ms=duration_ms,
                diagnostic_metadata=dict(result.metadata),
            )
        )
        self.session.commit()


@dataclass(frozen=True)
class Statistics:
    """Attempt-derived status summary with explicit outcome classes."""

    enabled_projects: int
    due_projects: int
    next_attempt_at: datetime | None
    lifetime_successes: int
    today_attempts: int
    today_successes: int
    today_errors: int
    today_manual_actions: int
    today_configuration_issues: int
    today_skipped: int
    month_successes: int
    unresolved_executions: int = 0


class StatisticsRepository:
    """Aggregate attempt queries."""

    def __init__(self, session: Session) -> None:
        self.session = session

    def get(self, now: datetime) -> Statistics:
        """Return explicitly classified project and attempt aggregates."""
        day = now.replace(hour=0, minute=0, second=0, microsecond=0)
        month = day.replace(day=1)
        enabled = (
            self.session.scalar(
                select(func.count())
                .select_from(ProjectRecord)
                .where(ProjectRecord.enabled.is_(True))
            )
            or 0
        )
        schedulable = (
            ProjectExecutionState.READY.value,
            ProjectExecutionState.WAITING.value,
        )
        due = (
            self.session.scalar(
                select(func.count())
                .select_from(ProjectRecord)
                .where(
                    ProjectRecord.enabled.is_(True),
                    ProjectRecord.execution_state.in_(schedulable),
                    (ProjectRecord.next_attempt_at.is_(None))
                    | (ProjectRecord.next_attempt_at <= now),
                )
            )
            or 0
        )
        nxt = self.session.scalar(
            select(func.min(ProjectRecord.next_attempt_at)).where(
                ProjectRecord.enabled.is_(True),
                ProjectRecord.execution_state.in_(schedulable),
                ProjectRecord.next_attempt_at > now,
            )
        )
        success = VoteStatus.SUCCESS.value
        errors = (VoteStatus.NETWORK_ERROR.value, VoteStatus.SITE_ERROR.value)
        manual = VoteStatus.MANUAL_ACTION_REQUIRED.value
        configuration = VoteStatus.CONFIGURATION_ERROR.value
        skipped = VoteStatus.SKIPPED.value
        today = VoteAttemptRecord.started_at >= day
        values = self.session.execute(
            select(
                func.sum(
                    case((VoteAttemptRecord.status == success, 1), else_=0)
                ),
                func.sum(case((today, 1), else_=0)),
                func.sum(
                    case(
                        (today & (VoteAttemptRecord.status == success), 1),
                        else_=0,
                    )
                ),
                func.sum(
                    case(
                        (today & VoteAttemptRecord.status.in_(errors), 1),
                        else_=0,
                    )
                ),
                func.sum(
                    case(
                        (today & (VoteAttemptRecord.status == manual), 1),
                        else_=0,
                    )
                ),
                func.sum(
                    case(
                        (
                            today
                            & (VoteAttemptRecord.status == configuration),
                            1,
                        ),
                        else_=0,
                    )
                ),
                func.sum(
                    case(
                        (today & (VoteAttemptRecord.status == skipped), 1),
                        else_=0,
                    )
                ),
                func.sum(
                    case(
                        (
                            (VoteAttemptRecord.started_at >= month)
                            & (VoteAttemptRecord.status == success),
                            1,
                        ),
                        else_=0,
                    )
                ),
            )
        ).one()
        return Statistics(
            enabled_projects=enabled,
            due_projects=due,
            next_attempt_at=aware(nxt),
            lifetime_successes=int(values[0] or 0),
            today_attempts=int(values[1] or 0),
            today_successes=int(values[2] or 0),
            today_errors=int(values[3] or 0),
            today_manual_actions=int(values[4] or 0),
            today_configuration_issues=int(values[5] or 0),
            today_skipped=int(values[6] or 0),
            month_successes=int(values[7] or 0),
            unresolved_executions=self.session.scalar(
                select(func.count())
                .select_from(ExecutionRecord)
                .where(ExecutionRecord.resolved_at.is_(None))
            )
            or 0,
        )
