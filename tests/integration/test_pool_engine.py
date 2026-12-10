"""Pool routing must not alter site eligibility or duplicate attempts."""

from datetime import UTC, datetime, timedelta

from avr.adapters.registry import AdapterRegistry
from avr.adapters.sites.priority import PRIORITY_ADAPTERS
from avr.domain.enums import ProjectExecutionState, VoteStatus
from avr.engine.voting import VotingEngine
from avr.persistence.models import VoteAttemptRecord
from avr.persistence.repositories import project_data
from avr.proxies.service import ProxyService
from tests.adapters.test_priority import URLS, FakeBrowser
from tests.unit.test_pools import configured


async def test_engine_pool_route_is_recorded_and_cooldown_survives(session):
    _pool, repo, identifier, members = configured(session)
    adapter = PRIORITY_ADAPTERS[0]
    # Use the configured project URL, not the fixture's arbitrary ID.
    data = project_data(repo.get(identifier))
    browser = FakeBrowser(adapter, data.source_url)
    engine = VotingEngine(
        AdapterRegistry([adapter]),
        repo,
        browser=browser,
        proxies=ProxyService(session),
    )
    result = await engine.execute(data)
    assert result.status is VoteStatus.SUCCESS
    assert result.metadata["proxy_id"] in members
    again = await engine.execute(
        project_data(repo.get(identifier)), force=True
    )
    assert again.status is VoteStatus.NOT_DUE
    assert browser.clicks == 1
    assert session.query(VoteAttemptRecord).count() == 1


async def test_pool_quarantine_waits_without_attempt_record(session):
    pool, repo, identifier, members = configured(session)
    now = datetime.now(UTC)
    for proxy in members:
        pool.health(proxy, False, now=now)
    engine = VotingEngine(
        AdapterRegistry(PRIORITY_ADAPTERS), repo, proxies=ProxyService(session)
    )
    result = await engine.execute(project_data(repo.get(identifier)), now=now)
    assert result.status is VoteStatus.CONFIGURATION_ERROR
    data = project_data(repo.get(identifier))
    assert data.execution_state is ProjectExecutionState.WAITING
    assert data.next_attempt_at == now + timedelta(seconds=60)
    assert session.query(VoteAttemptRecord).count() == 0


def test_same_server_distinct_nicknames_and_ambiguous_id(session):
    _, repo, _, _ = configured(session)
    adapter = PRIORITY_ADAPTERS[0]
    second = repo.add(
        adapter.metadata.identifier,
        adapter.parse_url(URLS[0]),
        nickname="SecondPlayer",
    )
    assert repo.get(second.id).nickname == "SecondPlayer"
