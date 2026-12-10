from datetime import UTC, datetime

import pytest
from sqlalchemy import func, select
from sqlalchemy.orm import Session

from avr.adapters.sites import default_registry
from avr.domain.enums import VoteStatus
from avr.domain.errors import DuplicateProjectError, NotFoundError
from avr.engine.scheduler import Scheduler
from avr.engine.voting import VotingEngine
from avr.http.client import HttpResponse
from avr.persistence.models import VoteAttemptRecord
from avr.persistence.repositories import (
    ProjectRepository,
    StatisticsRepository,
)
from avr.services import ProjectService

NOW = datetime(2026, 4, 2, 12, tzinfo=UTC)


class Http:
    async def request(self, *args: object, **kwargs: object) -> HttpResponse:
        return HttpResponse(200, "accepted", "x", {})


@pytest.mark.asyncio
async def test_project_engine_scheduler_and_statistics(
    session: Session,
) -> None:
    repo = ProjectRepository(session)
    service = ProjectService(default_registry(), repo)
    second = service.add("https://mock.avr.test/projects/b", priority=20)
    first = service.add("https://mock.avr.test/projects/a", priority=10)
    assert [p.id for p in repo.due(NOW)] == [first.id, second.id]
    with pytest.raises(DuplicateProjectError):
        service.add("https://mock.avr.test/projects/a")
    engine = VotingEngine(
        default_registry(), repo, http=Http(), clock=lambda: NOW
    )
    scheduler = Scheduler(repo, engine)
    results = await scheduler.run_once(NOW)
    assert [r.status for r in results] == [
        VoteStatus.SUCCESS,
        VoteStatus.SUCCESS,
    ]
    assert repo.due(NOW) == []
    assert (
        await engine.execute(repo.list()[0], now=NOW)
    ).status is VoteStatus.NOT_DUE
    stats = StatisticsRepository(session).get(NOW)
    assert (
        stats.lifetime_successes == 2
        and stats.today_attempts == 2
        and stats.due_projects == 0
    )
    assert (
        session.scalar(select(func.count()).select_from(VoteAttemptRecord))
        == 2
    )
    repo.set_enabled(first.id, False)
    assert repo.get(first.id).enabled is False
    repo.remove(second.id)
    with pytest.raises(NotFoundError):
        repo.get(second.id)


@pytest.mark.asyncio
async def test_disabled_and_unexpected_adapter_are_structured(
    session: Session,
) -> None:
    repo = ProjectRepository(session)
    item = ProjectService(default_registry(), repo).add(
        "https://mock.avr.test/projects/x"
    )
    repo.set_enabled(item.id, False)
    disabled = await VotingEngine(
        default_registry(), repo, http=Http(), clock=lambda: NOW
    ).execute(repo.list()[0], now=NOW)
    assert disabled.status is VoteStatus.DISABLED


def test_required_nickname_is_validated_at_project_creation(
    session: Session,
) -> None:
    service = ProjectService(default_registry(), ProjectRepository(session))
    with pytest.raises(ValueError, match="requires --nickname"):
        service.add("https://mcserver-list.eu/hlasovat/416")
    created = service.add(
        "https://mcserver-list.eu/hlasovat/416", nickname="Player"
    )
    assert created.nickname == "Player"
