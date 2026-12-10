from datetime import UTC, datetime, timedelta

import pytest
from sqlalchemy import func, select
from sqlalchemy.orm import Session

from avr.adapters.registry import AdapterRegistry
from avr.adapters.sites import default_registry
from avr.adapters.sites.mock import MockDirectAdapter
from avr.domain.enums import ProjectExecutionState, VoteStatus
from avr.domain.models import ParsedProject, ProjectData, VoteContext
from avr.domain.results import VoteResult
from avr.engine.voting import VotingEngine
from avr.http.client import HttpResponse
from avr.persistence.models import VoteAttemptRecord
from avr.persistence.repositories import ProjectRepository

NOW = datetime(2026, 6, 1, 12, tzinfo=UTC)


class CountingHttp:
    def __init__(self) -> None:
        self.calls = 0

    async def request(self, *args: object, **kwargs: object) -> HttpResponse:
        self.calls += 1
        return HttpResponse(200, "accepted", "https://fixture.invalid", {})


class ExplodingAdapter(MockDirectAdapter):
    async def vote(self, context: VoteContext) -> VoteResult:
        """Raise to exercise the engine's structured exception boundary."""
        raise RuntimeError("adapter exploded")


def create_project(
    repository: ProjectRepository, external_id: str = "project"
) -> ProjectData:
    """Create a deterministic direct project for scheduling tests."""
    return repository.add(
        "mock-direct",
        ParsedProject(
            external_id, f"https://mock.avr.test/projects/{external_id}"
        ),
    )


def test_reenable_preserves_future_eligibility(session: Session) -> None:
    repo = ProjectRepository(session)
    project = create_project(repo)
    row = repo.get(project.id)
    row.enabled = False
    row.next_eligible_at = NOW + timedelta(hours=1)
    row.execution_state = ProjectExecutionState.MANUAL_ACTION_REQUIRED.value
    session.commit()

    repo.set_enabled(project.id, True, now=NOW)
    reactivated = repo.get(project.id)
    assert reactivated.execution_state == ProjectExecutionState.WAITING.value
    assert reactivated.next_attempt_at == NOW + timedelta(hours=1)
    assert repo.due(NOW) == []


@pytest.mark.parametrize(
    "blocked_state",
    [
        ProjectExecutionState.MANUAL_ACTION_REQUIRED,
        ProjectExecutionState.CONFIGURATION_REQUIRED,
        ProjectExecutionState.RETRY_EXHAUSTED,
    ],
)
def test_reenable_clears_local_blocks_when_eligible(
    session: Session, blocked_state: ProjectExecutionState
) -> None:
    repo = ProjectRepository(session)
    project = create_project(repo, blocked_state.value)
    row = repo.get(project.id)
    row.enabled = False
    row.next_eligible_at = NOW - timedelta(seconds=1)
    row.execution_state = blocked_state.value
    row.consecutive_failures = 4
    session.commit()

    repo.set_enabled(project.id, True, now=NOW)
    reactivated = repo.get(project.id)
    assert reactivated.execution_state == ProjectExecutionState.READY.value
    assert reactivated.next_attempt_at is None
    assert reactivated.consecutive_failures == 0
    assert [item.id for item in repo.due(NOW)] == [project.id]


@pytest.mark.asyncio
async def test_force_respects_site_eligibility_without_attempt(
    session: Session,
) -> None:
    repo = ProjectRepository(session)
    project = create_project(repo)
    row = repo.get(project.id)
    row.next_eligible_at = NOW + timedelta(hours=1)
    row.execution_state = ProjectExecutionState.RETRY_EXHAUSTED.value
    session.commit()
    http = CountingHttp()

    result = await VotingEngine(
        default_registry(), repo, http=http, clock=lambda: NOW
    ).execute(repo.list()[0], now=NOW, force=True)

    assert result.status is VoteStatus.NOT_DUE
    assert result.next_eligible_at == NOW + timedelta(hours=1)
    assert http.calls == 0
    assert (
        session.scalar(select(func.count()).select_from(VoteAttemptRecord))
        == 0
    )


@pytest.mark.asyncio
async def test_force_executes_locally_blocked_eligible_project(
    session: Session,
) -> None:
    repo = ProjectRepository(session)
    project = create_project(repo)
    row = repo.get(project.id)
    row.execution_state = ProjectExecutionState.RETRY_EXHAUSTED.value
    session.commit()
    http = CountingHttp()

    result = await VotingEngine(
        default_registry(), repo, http=http, clock=lambda: NOW
    ).execute(repo.list()[0], now=NOW, force=True)

    assert result.status is VoteStatus.SUCCESS
    assert http.calls == 1
    assert (
        session.scalar(select(func.count()).select_from(VoteAttemptRecord))
        == 1
    )


@pytest.mark.asyncio
async def test_engine_owns_attempt_timing_for_success_and_exception(
    session: Session,
) -> None:
    repo = ProjectRepository(session)
    success_project = create_project(repo, "timed")
    finish = NOW + timedelta(milliseconds=250)
    clock_values = iter((NOW, finish))
    timer_values = iter((10.0, 10.25))
    engine = VotingEngine(
        default_registry(),
        repo,
        http=CountingHttp(),
        clock=lambda: next(clock_values),
        timer=lambda: next(timer_values),
    )
    await engine.execute(success_project, now=NOW)
    attempt = session.scalar(select(VoteAttemptRecord))
    assert attempt is not None
    assert attempt.started_at == NOW.replace(tzinfo=None)
    assert attempt.finished_at == finish.replace(tzinfo=None)
    assert attempt.duration_ms == 250

    exploding_project = create_project(repo, "exploding")
    exception_finish = NOW + timedelta(milliseconds=500)
    exception_clock = iter((NOW, exception_finish))
    exception_timer = iter((20.0, 20.5))
    exception_engine = VotingEngine(
        AdapterRegistry((ExplodingAdapter(),)),
        repo,
        clock=lambda: next(exception_clock),
        timer=lambda: next(exception_timer),
    )
    result = await exception_engine.execute(exploding_project, now=NOW)
    attempts = list(
        session.scalars(
            select(VoteAttemptRecord).order_by(VoteAttemptRecord.id)
        )
    )
    assert result.status is VoteStatus.SITE_ERROR
    assert attempts[-1].finished_at == exception_finish.replace(tzinfo=None)
    assert attempts[-1].duration_ms == 500
