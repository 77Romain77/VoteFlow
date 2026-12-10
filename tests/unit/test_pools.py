"""Route isolation and persistent proxy pool behavior."""

from datetime import UTC, datetime, timedelta

import pytest

from avr.adapters.sites.priority import PRIORITY_ADAPTERS
from avr.browser.playwright_client import browser_proxy
from avr.domain.enums import ProxyProtocol
from avr.domain.errors import AvrError
from avr.persistence.repositories import ProjectRepository, project_data
from avr.proxies.importing import parse_proxy_lines
from avr.proxies.pools import NoRouteError, PoolService
from avr.proxies.service import ProxyService


def configured(session):
    proxy = ProxyService(session)
    a = proxy.add("one", ProxyProtocol.HTTP, "one.example", 8080)
    b = proxy.add("two", ProxyProtocol.HTTP, "two.example", 8080)
    pool = PoolService(session)
    identifier = pool.create("pool")
    pool.add(identifier, a.id)
    pool.add(identifier, b.id)
    repo = ProjectRepository(session)
    adapter = PRIORITY_ADAPTERS[0]
    project = repo.add(
        adapter.metadata.identifier,
        adapter.parse_url("https://top-serveurs.net/minecraft/example"),
        nickname="Player",
    )
    pool.assign(project.id, identifier)
    return pool, repo, project.id, (a.id, b.id)


def test_rotation_persists_and_inspection_does_not_advance(session):
    pool, repo, project, members = configured(session)
    data = project_data(repo.get(project))
    now = datetime.now(UTC)
    first = pool.select(data, now)
    second = PoolService(session).select(data, now)
    assert {first.proxy_id, second.proxy_id} == set(members)
    assert pool.select(data, now, advance=False).proxy_id == first.proxy_id
    assert pool.select(data, now).proxy_id == first.proxy_id
    with pytest.raises(AvrError):
        pool.remove("pool")
    repo.assign_proxy(project, members[1])
    fixed = project_data(repo.get(project))
    assert fixed.proxy_pool_id is None
    assert pool.select(fixed, now).proxy_id == members[1]
    with pytest.raises(AvrError):
        ProxyService(session).remove(members[1])
    repo.assign_proxy(project, None)
    assert pool.select(project_data(repo.get(project)), now).url is None
    pool.remove("pool")


def test_quarantine_expiry_and_no_direct_fallback(session):
    pool, repo, project, members = configured(session)
    data = project_data(repo.get(project))
    now = datetime.now(UTC)
    pool.health(members[0], False, now=now)
    assert pool.select(data, now).proxy_id == members[1]
    pool.health(members[1], False, now=now)
    with pytest.raises(NoRouteError) as exc:
        pool.select(data, now)
    assert exc.value.retry_at == now + timedelta(seconds=60)
    assert pool.select(data, now + timedelta(seconds=61)).proxy_id in members
    pool.health(members[0], True, now=now)
    assert pool.select(data, now).proxy_id == members[0]
    pool.remove_member("pool", members[0])
    pool.remove_member("pool", members[1])
    with pytest.raises(NoRouteError) as exc:
        pool.select(data, now)
    assert exc.value.retry_at is None


def test_pool_validation(session):
    pools = PoolService(session)
    with pytest.raises(ValueError):
        pools.create(" ")
    pools.create("duplicate")
    with pytest.raises(AvrError):
        pools.create("duplicate")
    with pytest.raises(AvrError):
        pools.get("missing")


def test_proxy_import_and_browser_credentials():
    values = parse_proxy_lines(
        "# list\nproxy.example:8080\nhttp://user:p%40ss@host:80\nsocks5://[::1]:1080"
    )
    assert len(values) == 3
    assert values[1].password == "p@ss"
    assert values[2].host == "::1"
    assert browser_proxy("http://user:p%40ss@host:80") == {
        "server": "http://host:80",
        "username": "user",
        "password": "p@ss",
    }
    assert browser_proxy(None) is None
    assert browser_proxy("socks5://[::1]:1080") == {
        "server": "socks5://[::1]:1080"
    }
    with pytest.raises(ValueError, match="authenticated SOCKS5"):
        browser_proxy("socks5://user:password@proxy:1080")
    for invalid in (
        "",
        "host:0",
        "http://u:SECRET@host:99/path",
        "ftp://host:80",
    ):
        with pytest.raises(ValueError) as exc:
            parse_proxy_lines(invalid)
        assert "SECRET" not in str(exc.value)
