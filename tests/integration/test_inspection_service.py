"""Inspection service persistence and lookup regression tests."""

from datetime import UTC, datetime

import pytest
from sqlalchemy import func, select

from avr.adapters.registry import AdapterRegistry
from avr.adapters.sites.mock import MockDirectAdapter
from avr.domain.enums import InspectionStatus
from avr.persistence.models import ProjectRecord, VoteAttemptRecord
from avr.persistence.repositories import ProjectRepository
from avr.services import InspectionService

NOW = datetime(2026, 8, 30, tzinfo=UTC)


class Proxies:
    def url(self, identifier: str) -> str:
        raise AssertionError("project has no proxy")


@pytest.mark.asyncio
async def test_inspection_leaves_disabled_project_and_history_unchanged(
    session,
):
    repository = ProjectRepository(session)
    adapter = MockDirectAdapter()
    created = repository.add(
        adapter.metadata.identifier,
        adapter.parse_url("https://mock.avr.test/projects/inspect"),
    )
    repository.set_enabled(created.id, False, now=NOW)
    before = (
        session.execute(select(ProjectRecord)).scalars().one().__dict__.copy()
    )
    before.pop("_sa_instance_state")
    attempts_before = session.scalar(
        select(func.count()).select_from(VoteAttemptRecord)
    )

    service = InspectionService(
        AdapterRegistry((adapter,)),
        repository,
        Proxies(),
        object(),
        object(),
        lambda: NOW,
    )
    result = await service.inspect("inspect")

    session.expire_all()
    after = (
        session.execute(select(ProjectRecord)).scalars().one().__dict__.copy()
    )
    after.pop("_sa_instance_state")
    assert result.status is InspectionStatus.COMPLETED
    assert after == before
    assert (
        session.scalar(select(func.count()).select_from(VoteAttemptRecord))
        == attempts_before
        == 0
    )
