"""Durable execution intents and explicit operator recovery."""

from dataclasses import dataclass
from datetime import UTC, datetime
from uuid import uuid4

from sqlalchemy import select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from avr.domain.enums import ProjectExecutionState
from avr.domain.errors import AvrError, RecoveryRequiredError
from avr.domain.models import ProjectData
from avr.persistence.models import ExecutionRecord
from avr.persistence.repositories import ProjectRepository, aware, project_data

RECOVERY_MESSAGE = (
    "An execution is in progress or unresolved; stop the runner, inspect "
    "the site, then use projects recover before retrying"
)


@dataclass(frozen=True, slots=True)
class ExecutionData:
    """Credential-free journal entry suitable for CLI and future UI output."""

    id: str
    project_id: str
    proxy_id: str | None
    started_at: datetime | None
    finished_at: datetime | None
    resolved_at: datetime | None
    state: str
    resolution: str | None
    retry_after: datetime | None


class ExecutionRepository:
    """Keep execution intent distinct from an observed vote result."""

    def __init__(self, session: Session) -> None:
        self.session = session

    def unfinished(self, project_id: str) -> ExecutionRecord | None:
        """Return the outstanding intent, including uncertain outcomes."""
        return self.session.scalar(
            select(ExecutionRecord).where(
                ExecutionRecord.project_id == project_id,
                ExecutionRecord.resolved_at.is_(None),
            )
        )

    def begin(
        self, project_id: str, proxy_id: str | None, started_at: datetime
    ) -> str:
        """Commit a guard before executing an adapter, never a success."""
        if self.unfinished(project_id) is not None:
            raise RecoveryRequiredError(RECOVERY_MESSAGE)
        project = ProjectRepository(self.session).get(project_id)
        entry = ExecutionRecord(
            id=str(uuid4()),
            project_id=project_id,
            proxy_id=proxy_id,
            started_at=started_at,
            state="started",
        )
        self.session.add(entry)
        project.execution_state = ProjectExecutionState.RECOVERY_REQUIRED.value
        project.next_attempt_at = None
        try:
            self.session.commit()
        except IntegrityError as exc:
            self.session.rollback()
            raise RecoveryRequiredError(RECOVERY_MESSAGE) from exc
        return entry.id

    def finish(
        self, execution_id: str, finished_at: datetime, *, uncertain: bool
    ) -> None:
        """Stage completion for the same transaction as the vote outcome."""
        entry = self.session.get(ExecutionRecord, execution_id)
        if entry is None or entry.resolved_at is not None:
            raise RecoveryRequiredError("execution intent is no longer open")
        entry.finished_at = finished_at
        entry.state = "uncertain" if uncertain else "completed"
        if not uncertain:
            entry.resolved_at = finished_at

    def recover(
        self,
        identifier: str,
        *,
        not_submitted: bool = False,
        not_before: datetime | None = None,
        now: datetime | None = None,
    ) -> ProjectData:
        """Resolve reviewed intent without inventing a successful vote.

        The caller must hold the database's execution lock so an active
        voter cannot have its guard removed underneath it.
        """
        instant = now or datetime.now(UTC)
        if not_submitted == (not_before is not None):
            raise ValueError(
                "choose exactly one: --not-submitted or --not-before"
            )
        if not_before is not None:
            if not_before.tzinfo is None or not_before.utcoffset() is None:
                raise ValueError("--not-before requires a timezone offset")
            not_before = not_before.astimezone(UTC)
            if not_before <= instant:
                raise ValueError("--not-before must be in the future")
        project = ProjectRepository(self.session).get(identifier)
        entry = self.unfinished(project.id)
        if entry is None:
            raise AvrError("project has no unfinished execution")
        known = aware(project.next_eligible_at)
        deadlines = [d for d in (known, not_before) if d is not None]
        deadline = max(deadlines) if deadlines else None
        # A reviewed not-before deadline protects against --force as well.
        project.next_eligible_at = deadline
        project.next_attempt_at = (
            deadline if deadline is not None and deadline > instant else None
        )
        project.execution_state = (
            ProjectExecutionState.WAITING.value
            if project.next_attempt_at
            else ProjectExecutionState.READY.value
        )
        project.consecutive_failures = 0
        project.updated_at = instant
        entry.resolved_at = instant
        entry.state = "recovered"
        entry.resolution = "not_submitted" if not_submitted else "wait_until"
        entry.retry_after = deadline
        self.session.commit()
        return project_data(project)

    def list(self, project_id: str | None = None) -> list[ExecutionData]:
        """Return the latest 100 execution intents, including resolutions."""
        query = (
            select(ExecutionRecord)
            .order_by(ExecutionRecord.started_at.desc(), ExecutionRecord.id)
            .limit(100)
        )
        if project_id is not None:
            query = query.where(ExecutionRecord.project_id == project_id)
        return [
            ExecutionData(
                row.id,
                row.project_id,
                row.proxy_id,
                aware(row.started_at),
                aware(row.finished_at),
                aware(row.resolved_at),
                row.state,
                row.resolution,
                aware(row.retry_after),
            )
            for row in self.session.scalars(query)
        ]
