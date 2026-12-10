"""Distinguish scheduler preconditions from site-discovered ineligibility."""

from datetime import UTC, datetime, timedelta, timezone

import pytest
from sqlalchemy import func, select
from sqlalchemy.orm import Session

from avr.adapters.registry import AdapterRegistry
from avr.adapters.sites import default_registry
from avr.adapters.sites.mock import MockDirectAdapter
from avr.domain.enums import ProjectExecutionState, VoteStatus
from avr.domain.models import ParsedProject, VoteContext
from avr.domain.results import VoteResult
from avr.engine.voting import VotingEngine
from avr.http.client import HttpResponse
from avr.persistence.models import VoteAttemptRecord
from avr.persistence.repositories import ProjectRepository
from avr.services import ProjectService

NOW = datetime(2026, 8, 1, 12, tzinfo=UTC)


class CooldownHttp:
    def __init__(self) -> None:
        self.calls = 0

    async def request(self, *args: object, **kwargs: object) -> HttpResponse:
        self.calls += 1
        return HttpResponse(
            200, '{"data":{"error":"username_voted"}}', "fixture", {}
        )


class EligibilityAdapter(MockDirectAdapter):
    def __init__(self, eligibility: datetime) -> None:
        self.eligibility = eligibility

    async def vote(self, context: VoteContext) -> VoteResult:
        """Return controlled site-provided eligibility evidence."""
        return VoteResult(
            VoteStatus.NOT_DUE,
            "site cooldown",
            context.now,
            next_eligible_at=self.eligibility,
        )


@pytest.mark.asyncio
async def test_executed_not_due_is_persisted_and_scheduled(
    session: Session,
) -> None:
    repo = ProjectRepository(session)
    project = ProjectService(default_registry(), repo).add(
        "https://mcserver-list.eu/hlasovat/416", nickname="Player"
    )
    http = CooldownHttp()
    result = await VotingEngine(
        default_registry(), repo, http=http, clock=lambda: NOW
    ).execute(project, now=NOW)

    assert result.status is VoteStatus.NOT_DUE
    assert http.calls == 1
    assert (
        session.scalar(select(func.count()).select_from(VoteAttemptRecord))
        == 1
    )
    persisted = repo.list()[0]
    assert persisted.execution_state is ProjectExecutionState.WAITING
    assert persisted.next_eligible_at == NOW + timedelta(hours=2)
    assert persisted.next_attempt_at == persisted.next_eligible_at


@pytest.mark.asyncio
async def test_precondition_not_due_has_no_execution_or_attempt(
    session: Session,
) -> None:
    repo = ProjectRepository(session)
    project = repo.add(
        "mock-direct",
        ParsedProject("future", "https://mock.avr.test/projects/future"),
    )
    row = repo.get(project.id)
    row.next_eligible_at = NOW + timedelta(hours=3)
    session.commit()
    http = CooldownHttp()
    result = await VotingEngine(
        default_registry(), repo, http=http, clock=lambda: NOW
    ).execute(repo.list()[0], now=NOW)

    assert result.status is VoteStatus.NOT_DUE
    assert http.calls == 0
    assert (
        session.scalar(select(func.count()).select_from(VoteAttemptRecord))
        == 0
    )


@pytest.mark.asyncio
async def test_adapter_eligibility_is_normalized_or_rejected(
    session: Session,
) -> None:
    repo = ProjectRepository(session)
    project = repo.add(
        "mock-direct",
        ParsedProject("timezone", "https://mock.avr.test/projects/timezone"),
    )
    offset_eligibility = (NOW + timedelta(hours=4)).astimezone(
        timezone(timedelta(hours=2))
    )
    adapter = EligibilityAdapter(offset_eligibility)
    result = await VotingEngine(
        AdapterRegistry((adapter,)), repo, clock=lambda: NOW
    ).execute(project, now=NOW)
    assert result.status is VoteStatus.NOT_DUE
    assert repo.list()[0].next_eligible_at == NOW + timedelta(hours=4)

    naive_project = repo.add(
        "mock-direct",
        ParsedProject("naive", "https://mock.avr.test/projects/naive"),
    )
    naive = EligibilityAdapter(datetime(2026, 8, 2))
    result = await VotingEngine(
        AdapterRegistry((naive,)), repo, clock=lambda: NOW
    ).execute(naive_project, now=NOW)
    assert result.status is VoteStatus.SITE_ERROR
    assert result.error_code == "invalid_eligibility"
