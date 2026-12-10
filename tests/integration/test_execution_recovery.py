"""Recovery guards survive process exit and database reopen."""

import asyncio
import subprocess
import sys
from datetime import UTC, datetime, timedelta

import pytest
from sqlalchemy import select
from sqlalchemy.orm import Session

from avr.adapters.registry import AdapterRegistry
from avr.adapters.sites import default_registry
from avr.adapters.sites.mock import MockDirectAdapter
from avr.domain.enums import ProjectExecutionState, VoteStatus
from avr.domain.errors import RecoveryRequiredError
from avr.domain.models import ParsedProject
from avr.domain.results import VoteResult
from avr.engine.voting import VotingEngine
from avr.http.client import HttpResponse
from avr.persistence.database import create_database, upgrade_database
from avr.persistence.executions import ExecutionRepository
from avr.persistence.models import ExecutionRecord, VoteAttemptRecord
from avr.persistence.repositories import (
    ProjectRepository,
    StatisticsRepository,
)

NOW = datetime(2026, 10, 13, tzinfo=UTC)


class CountingHttp:
    def __init__(self):
        self.calls = 0

    async def request(self, *args, **kwargs):
        self.calls += 1
        return HttpResponse(200, "accepted", "https://fixture.invalid", {})


def project(repo):
    return repo.add(
        "mock-direct",
        ParsedProject("recovery", "https://mock.avr.test/projects/recovery"),
    )


async def test_real_process_exit_leaves_durable_guard(tmp_path):
    path = tmp_path / "recovery.sqlite"
    engine = create_database(path)
    upgrade_database(engine)
    with Session(engine) as session:
        item = project(ProjectRepository(session))
    marker = tmp_path / "submitted"
    code = """
import asyncio
import os
import sys
from pathlib import Path
from sqlalchemy.orm import Session
from avr.adapters.sites import default_registry
from avr.engine.voting import VotingEngine
from avr.persistence.database import create_database
from avr.persistence.repositories import ProjectRepository, project_data
class InterruptedHttp:
    async def request(self, *args, **kwargs):
        Path(sys.argv[3]).write_text('submitted')
        os._exit(71)
with Session(create_database(Path(sys.argv[1]))) as session:
    repo = ProjectRepository(session)
    asyncio.run(VotingEngine(default_registry(), repo, http=InterruptedHttp())
        .execute(project_data(repo.get(sys.argv[2]))))
"""
    result = subprocess.run(
        [sys.executable, "-c", code, str(path), item.id, str(marker)],
        capture_output=True,
        text=True,
        timeout=30,
    )
    assert result.returncode == 71, result.stderr
    assert marker.read_text() == "submitted"
    # Reopen the database, as a freshly launched CLI would.
    with Session(engine) as session:
        repo = ProjectRepository(session)
        http = CountingHttp()
        voter = VotingEngine(default_registry(), repo, http=http)
        assert repo.due(datetime.now(UTC) + timedelta(days=1)) == []
        blocked = await voter.execute(item, force=True)
        assert blocked.error_code == "recovery_required"
        assert http.calls == 0
        assert list(session.scalars(select(VoteAttemptRecord))) == []
        entry = ExecutionRepository(session).list(item.id)[0]
        assert entry.state == "started"
        assert entry.resolved_at is None
        with pytest.raises(RecoveryRequiredError):
            repo.set_enabled(item.id, True)
        with pytest.raises(RecoveryRequiredError):
            repo.remove(item.id)
        assert (
            StatisticsRepository(session).get(NOW).unresolved_executions == 1
        )
    engine.dispose()


async def test_cancellation_does_not_clear_guard(session):
    class CancelledHttp:
        async def request(self, *args, **kwargs):
            raise asyncio.CancelledError

    repo = ProjectRepository(session)
    item = project(repo)
    with pytest.raises(asyncio.CancelledError):
        await VotingEngine(
            default_registry(), repo, http=CancelledHttp()
        ).execute(item)
    assert ExecutionRepository(session).unfinished(item.id) is not None
    assert session.query(VoteAttemptRecord).count() == 0


async def test_persistence_failure_preserves_intent_and_no_false_success(
    session, monkeypatch
):
    repo = ProjectRepository(session)
    item = project(repo)
    http = CountingHttp()

    def fail_record(*args, **kwargs):
        session.flush()  # Even staged journal completion must roll back.
        raise RuntimeError("simulated persistence failure")

    monkeypatch.setattr(repo, "record", fail_record)
    with pytest.raises(RuntimeError, match="persistence failure"):
        await VotingEngine(default_registry(), repo, http=http).execute(item)
    assert http.calls == 1
    assert ExecutionRepository(session).unfinished(item.id).state == "started"
    assert session.query(VoteAttemptRecord).count() == 0
    assert repo.due(datetime.now(UTC) + timedelta(days=1)) == []


async def test_completed_execution_and_stale_snapshot_do_not_repeat(session):
    repo = ProjectRepository(session)
    item = project(repo)
    http = CountingHttp()
    voter = VotingEngine(
        default_registry(), repo, http=http, clock=lambda: NOW
    )
    accepted = await voter.execute(item, now=NOW)
    assert accepted.status is VoteStatus.SUCCESS
    assert (
        await voter.execute(item, now=NOW, force=True)
    ).status is VoteStatus.NOT_DUE
    assert http.calls == 1
    entry = ExecutionRepository(session).list(item.id)[0]
    assert entry.id == accepted.metadata["execution_id"]
    assert entry.state == "completed"
    assert entry.finished_at == entry.resolved_at == NOW
    assert session.query(VoteAttemptRecord).count() == 1


@pytest.mark.parametrize("raises", [False, True])
async def test_uncertain_outcome_requires_recovery_even_with_force(
    session, raises
):
    class UncertainAdapter(MockDirectAdapter):
        async def vote(self, context):
            if raises:
                raise RuntimeError("unexpected after submission")
            return VoteResult(
                VoteStatus.SITE_ERROR,
                "unknown",
                context.now,
                error_code="unconfirmed_submission",
            )

    repo = ProjectRepository(session)
    item = project(repo)
    voter = VotingEngine(AdapterRegistry([UncertainAdapter()]), repo)
    assert (await voter.execute(item)).status is VoteStatus.SITE_ERROR
    assert (
        await voter.execute(item, force=True)
    ).error_code == "recovery_required"
    assert session.query(VoteAttemptRecord).count() == 1
    entry = ExecutionRepository(session).unfinished(item.id)
    assert entry.state == "uncertain"
    assert entry.finished_at is not None


async def test_explicit_recovery_preserves_cooldowns_and_history(session):
    repo = ProjectRepository(session)
    item = project(repo)
    row = repo.get(item.id)
    row.next_eligible_at = NOW + timedelta(hours=3)
    session.commit()
    journal = ExecutionRepository(session)
    journal.begin(item.id, "historical-proxy-id", NOW)
    recovered = journal.recover(
        item.id, not_before=NOW + timedelta(hours=1), now=NOW
    )
    assert recovered.next_eligible_at == NOW + timedelta(hours=3)
    assert recovered.execution_state is ProjectExecutionState.WAITING
    assert journal.unfinished(item.id) is None
    assert journal.list(item.id)[0].resolution == "wait_until"
    assert session.query(VoteAttemptRecord).count() == 0
    assert StatisticsRepository(session).get(NOW).lifetime_successes == 0
    http = CountingHttp()
    blocked = await VotingEngine(default_registry(), repo, http=http).execute(
        recovered, now=NOW, force=True
    )
    assert blocked.status is VoteStatus.NOT_DUE
    assert http.calls == 0


def test_recovery_without_submission_keeps_disabled_project_disabled(session):
    repo = ProjectRepository(session)
    item = project(repo)
    journal = ExecutionRepository(session)
    journal.begin(item.id, None, NOW)
    repo.set_enabled(item.id, False)
    data = journal.recover(item.id, not_submitted=True, now=NOW)
    assert not data.enabled
    assert repo.due(NOW) == []
    repo.set_enabled(item.id, True, now=NOW)
    assert [p.id for p in repo.due(NOW)] == [item.id]


@pytest.mark.parametrize(
    "options",
    [
        {},
        {"not_submitted": True, "not_before": NOW + timedelta(hours=1)},
        {"not_before": NOW},
        {"not_before": NOW.replace(tzinfo=None)},
    ],
)
def test_invalid_recovery_does_not_remove_guard(session, options):
    repo = ProjectRepository(session)
    item = project(repo)
    journal = ExecutionRepository(session)
    journal.begin(item.id, None, NOW)
    with pytest.raises(ValueError):
        journal.recover(item.id, now=NOW, **options)
    assert journal.unfinished(item.id) is not None


def test_database_rejects_two_unresolved_intents(session):
    item = project(ProjectRepository(session))
    journal = ExecutionRepository(session)
    journal.begin(item.id, None, NOW)
    with (
        Session(session.get_bind()) as concurrent,
        pytest.raises(RecoveryRequiredError),
    ):
        ExecutionRepository(concurrent).begin(item.id, None, NOW)
    assert session.query(ExecutionRecord).count() == 1
