from contextlib import asynccontextmanager
from datetime import UTC, datetime, timedelta

import pytest
from sqlalchemy import func, select
from sqlalchemy.orm import Session

from avr.adapters.sites import default_registry
from avr.browser.client import BrowserEvidence
from avr.domain.enums import ProjectExecutionState, VoteStatus
from avr.domain.errors import AmbiguousProjectError, TransportError
from avr.domain.models import ParsedProject
from avr.engine.retry import RetryPolicy
from avr.engine.scheduler import Scheduler
from avr.engine.voting import VotingEngine
from avr.http.client import HttpResponse
from avr.persistence.models import ExecutionRecord, VoteAttemptRecord
from avr.persistence.repositories import (
    ProjectRepository,
    StatisticsRepository,
)

NOW = datetime(2026, 5, 1, 12, tzinfo=UTC)


class FailingHttp:
    async def request(self, *args: object, **kwargs: object) -> HttpResponse:
        raise TransportError("offline")


class ManualBrowser:
    manual_timeout_seconds = 0

    @asynccontextmanager
    async def session(self, **kwargs: object):
        yield self

    async def navigate(self, url: str) -> BrowserEvidence:
        return BrowserEvidence(url, "page", (), False)

    async def snapshot(
        self, selectors: tuple[str, ...] = ()
    ) -> BrowserEvidence:
        return BrowserEvidence(
            "https://minecraftservers.org/vote/44",
            "captcha",
            (".auth-msg",),
            False,
        )


@pytest.mark.asyncio
async def test_retry_exhaustion_persists_across_scheduler_passes(
    session: Session,
) -> None:
    repo = ProjectRepository(session)
    project = repo.add(
        "mock-direct",
        ParsedProject("retry", "https://mock.avr.test/projects/retry"),
    )
    engine = VotingEngine(
        default_registry(),
        repo,
        http=FailingHttp(),
        retry=RetryPolicy(maximum_attempts=2),
        clock=lambda: NOW,
    )
    scheduler = Scheduler(repo, engine)
    assert (await scheduler.run_once(NOW))[
        0
    ].status is VoteStatus.NETWORK_ERROR
    waiting = repo.list()[0]
    assert waiting.execution_state is ProjectExecutionState.WAITING
    assert waiting.next_eligible_at is None
    assert waiting.next_attempt_at == NOW + timedelta(seconds=2)
    restarted_repository = ProjectRepository(session)
    assert restarted_repository.due(NOW + timedelta(seconds=1)) == []
    assert await scheduler.run_once(NOW + timedelta(seconds=1)) == []
    await scheduler.run_once(NOW + timedelta(seconds=2))
    exhausted = repo.list()[0]
    assert exhausted.execution_state is ProjectExecutionState.RETRY_EXHAUSTED
    assert exhausted.next_attempt_at is None
    assert await scheduler.run_once(NOW + timedelta(days=1)) == []
    repo.set_enabled(project.id, True)
    assert repo.list()[0].execution_state is ProjectExecutionState.READY


@pytest.mark.asyncio
async def test_manual_and_configuration_results_suspend(
    session: Session,
) -> None:
    repo = ProjectRepository(session)
    browser_project = repo.add(
        "minecraftservers-org",
        ParsedProject("44", "https://minecraftservers.org/vote/44"),
        nickname="FixturePlayer",
    )
    direct_project = repo.add(
        "mock-direct",
        ParsedProject("config", "https://mock.avr.test/projects/config"),
    )
    browser_engine = VotingEngine(
        default_registry(), repo, browser=ManualBrowser(), clock=lambda: NOW
    )
    manual = await browser_engine.execute(
        next(p for p in repo.list() if p.id == browser_project.id), now=NOW
    )
    assert manual.status is VoteStatus.MANUAL_ACTION_REQUIRED
    assert (
        repo.get(browser_project.id).execution_state
        == "manual_action_required"
    )
    config = await VotingEngine(
        default_registry(), repo, clock=lambda: NOW
    ).execute(
        next(p for p in repo.list() if p.id == direct_project.id), now=NOW
    )
    assert config.status is VoteStatus.CONFIGURATION_ERROR
    assert (
        repo.get(direct_project.id).execution_state == "configuration_required"
    )
    assert repo.due(NOW + timedelta(days=1)) == []
    stats = StatisticsRepository(session).get(NOW)
    assert stats.today_manual_actions == 1
    assert stats.today_configuration_issues == 1
    assert stats.today_errors == 0


async def test_manual_pause_explains_explicit_retry_without_new_execution(
    session: Session,
) -> None:
    repo = ProjectRepository(session)
    project = repo.add(
        "minecraftservers-org",
        ParsedProject("44", "https://minecraftservers.org/vote/44"),
        nickname="FixturePlayer",
    )
    engine = VotingEngine(
        default_registry(), repo, browser=ManualBrowser(), clock=lambda: NOW
    )
    assert (
        await engine.execute(project)
    ).status is VoteStatus.MANUAL_ACTION_REQUIRED
    paused = await engine.execute(project)
    assert paused.status is VoteStatus.NOT_DUE
    assert "paused after manual action" in paused.message
    assert "vote PROJECT --force" in paused.message
    assert paused.next_eligible_at is None
    assert paused.metadata == {"execution_state": "manual_action_required"}
    for record in (VoteAttemptRecord, ExecutionRecord):
        assert session.scalar(select(func.count()).select_from(record)) == 1
    assert (
        await engine.execute(project, force=True)
    ).status is VoteStatus.MANUAL_ACTION_REQUIRED
    for record in (VoteAttemptRecord, ExecutionRecord):
        assert session.scalar(select(func.count()).select_from(record)) == 2


@pytest.mark.parametrize("force", [False, True])
async def test_cooldown_precedes_manual_pause_advice(session: Session, force):
    repo = ProjectRepository(session)
    project = repo.add(
        "mock-direct", ParsedProject("paused", "https://mock.avr.test/paused")
    )
    row = repo.get(project.id)
    row.execution_state = ProjectExecutionState.MANUAL_ACTION_REQUIRED.value
    row.next_eligible_at = NOW + timedelta(hours=1)
    session.commit()
    result = await VotingEngine(default_registry(), repo).execute(
        project, now=NOW, force=force
    )
    assert result.status is VoteStatus.NOT_DUE
    assert result.message == "The site is not yet eligible for another vote"
    assert result.next_eligible_at == NOW + timedelta(hours=1)
    for record in (VoteAttemptRecord, ExecutionRecord):
        assert session.scalar(select(func.count()).select_from(record)) == 0


class TopGNotDueBrowser:
    """Return the historical pre-action TopG cooldown without permitting
    mutation.
    """

    manual_timeout_seconds = 0

    @asynccontextmanager
    async def session(self, **kwargs: object):
        yield self

    async def navigate(self, url: str) -> BrowserEvidence:
        return BrowserEvidence(url, "page", (), False)

    async def snapshot(
        self, selectors: tuple[str, ...] = ()
    ) -> BrowserEvidence:
        return BrowserEvidence(
            "https://topg.org/minecraft-servers/server-42",
            "You already voted; retry in 2 hour 3 min 4 sec",
            ("#vote", "#game_user", "#submit", ".alert.alert-warning"),
            False,
        )

    async def fill(self, selector: str, value: str) -> None:
        raise AssertionError("pre-action cooldown must not fill")

    async def click(self, selector: str) -> None:
        raise AssertionError("pre-action cooldown must not click")


@pytest.mark.asyncio
async def test_executed_pre_action_not_due_waits_until_utc_eligibility(
    session: Session,
) -> None:
    repo = ProjectRepository(session)
    item = repo.add(
        "topg-org",
        ParsedProject(
            "server-42",
            "https://topg.org/minecraft-servers/server-42",
            {"game": "minecraft-servers"},
        ),
        nickname="FixturePlayer",
    )
    result = await VotingEngine(
        default_registry(),
        repo,
        browser=TopGNotDueBrowser(),
        clock=lambda: NOW,
    ).execute(item, now=NOW)
    expected = NOW + timedelta(hours=2, minutes=3, seconds=4)
    assert result.status is VoteStatus.NOT_DUE
    assert result.detected_cooldown == timedelta(hours=2, minutes=3, seconds=4)
    assert result.next_eligible_at == expected
    persisted = repo.get(item.id)
    assert persisted.execution_state == ProjectExecutionState.WAITING
    assert persisted.next_eligible_at.replace(tzinfo=UTC) == expected
    assert persisted.next_attempt_at.replace(tzinfo=UTC) == expected


def test_unambiguous_project_lookup(session: Session) -> None:
    repo = ProjectRepository(session)
    first = repo.add(
        "mock-direct",
        ParsedProject("same", "https://mock.avr.test/projects/same"),
    )
    second = repo.add(
        "other-adapter",
        ParsedProject("same", "https://other.invalid/projects/same"),
    )
    assert repo.get(first.id).id == first.id
    with pytest.raises(AmbiguousProjectError, match="use the project UUID"):
        repo.get("same")
    assert repo.get(second.id).id == second.id


@pytest.mark.asyncio
async def test_precondition_results_are_not_attempts_and_stats_are_classified(
    session: Session,
) -> None:
    repo = ProjectRepository(session)
    item = repo.add(
        "mock-direct",
        ParsedProject("disabled", "https://mock.avr.test/projects/disabled"),
    )
    repo.set_enabled(item.id, False)
    engine = VotingEngine(default_registry(), repo, clock=lambda: NOW)
    assert (
        await engine.execute(repo.list()[0], now=NOW)
    ).status is VoteStatus.DISABLED
    assert (
        session.scalar(select(func.count()).select_from(VoteAttemptRecord))
        == 0
    )
    stats = StatisticsRepository(session).get(NOW)
    assert stats.today_attempts == 0
    assert stats.today_errors == 0
    assert stats.today_manual_actions == 0
