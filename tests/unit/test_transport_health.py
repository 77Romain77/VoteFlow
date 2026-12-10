"""Proxy quarantine requires explicit evidence, never a generic site outage."""

from contextlib import asynccontextmanager
from datetime import UTC, datetime
from unittest.mock import AsyncMock, Mock

import httpx
import pytest

from avr.adapters.sites import default_registry
from avr.browser.errors import BrowserError
from avr.domain.enums import HealthStatus, ProxyProtocol, VoteStatus
from avr.domain.errors import ProxyTransportError, TransportError
from avr.domain.models import ParsedProject
from avr.engine.transport_health import (
    ObservedBrowserSession,
    ObservedBrowserTransport,
    ObservedHttpTransport,
    TransportHealth,
)
from avr.engine.voting import VotingEngine
from avr.http.httpx_client import HttpxTransport, _HttpxSession
from avr.persistence.repositories import ProjectRepository
from avr.proxies.service import ProxyService
from avr.proxies.validation import validate_proxy


@pytest.mark.parametrize(
    "error,quarantine",
    [
        (ProxyTransportError("proxy down"), True),
        (TransportError("target timed out"), False),
        (BrowserError("net::ERR_PROXY_CONNECTION_FAILED"), True),
        (BrowserError("net::ERR_SOCKS_CONNECTION_FAILED"), True),
        (BrowserError("net::ERR_TUNNEL_CONNECTION_FAILED"), False),
        (BrowserError("net::ERR_NAME_NOT_RESOLVED"), False),
        (BrowserError("Timeout 30000ms exceeded"), False),
    ],
)
def test_only_unambiguous_proxy_errors_affect_health(error, quarantine):
    health = TransportHealth()
    health.observe(error)
    assert health.proxy_failed is quarantine


@pytest.mark.parametrize(
    "error,quarantine",
    [
        (ProxyTransportError("proxy failed"), True),
        (TransportError("site failed"), False),
    ],
)
async def test_engine_retains_proxy_evidence_when_adapter_handles_error(
    session, error, quarantine
):
    class Http:
        async def request(self, *args, **kwargs):
            raise error

    repo = ProjectRepository(session)
    item = repo.add(
        "mock-direct",
        ParsedProject("route", "https://mock.avr.test/projects/route"),
    )
    proxies = ProxyService(session)
    profile = proxies.add("proxy", ProxyProtocol.HTTP, "proxy.invalid", 8080)
    repo.assign_proxy(item.id, profile.id)
    now = datetime(2026, 10, 13, tzinfo=UTC)
    result = await VotingEngine(
        default_registry(),
        repo,
        http=Http(),
        proxies=proxies,
        clock=lambda: now,
    ).execute(item, now=now)
    assert result.status is VoteStatus.NETWORK_ERROR
    assert result.metadata["proxy_failure"] is quarantine
    row = proxies.get(profile.id)
    assert (row.health_status == HealthStatus.UNHEALTHY.value) is quarantine
    assert (row.quarantine_until is not None) is quarantine
    assert row.consecutive_failures == int(quarantine)


async def test_httpx_proxy_errors_are_distinct_and_redacted():
    def fail(request):
        raise httpx.ProxyError("http://user:SECRET@proxy", request=request)

    transport = HttpxTransport(transport=httpx.MockTransport(fail))
    with pytest.raises(ProxyTransportError) as error:
        await transport.request("GET", "https://fixture.invalid")
    assert "SECRET" not in str(error.value)


@pytest.mark.parametrize("status", [403, 502, 503, 504])
async def test_connect_target_rejection_does_not_blame_proxy(status):
    def fail(request):
        raise httpx.ProxyError(f"{status} upstream response", request=request)

    transport = HttpxTransport(transport=httpx.MockTransport(fail))
    health = TransportHealth()
    observed = ObservedHttpTransport(transport, health)
    with pytest.raises(TransportError):
        await observed.request("GET", "https://fixture.invalid")
    assert not health.proxy_failed


async def test_http_proxy_auth_response_is_not_a_healthy_route():
    async with httpx.AsyncClient(
        transport=httpx.MockTransport(lambda _: httpx.Response(407))
    ) as client:
        session = _HttpxSession(client, 1000, proxy_in_use=True)
        with pytest.raises(ProxyTransportError):
            await session.request("GET", "https://fixture.invalid")


@pytest.mark.parametrize(
    "status,healthy,proxy_failure",
    [
        (200, True, False),
        (403, False, False),
        (503, False, False),
        (407, False, True),
    ],
)
async def test_probe_separates_target_response_from_proxy_failure(
    status, healthy, proxy_failure
):
    transport = HttpxTransport(
        transport=httpx.MockTransport(lambda _: httpx.Response(status))
    )

    # Ignore the proxy URL in this fixture so no network request can escape.
    class Probe:
        async def request(self, method, url, **kwargs):
            return await transport.request(method, url)

    check = await validate_proxy(Probe(), "http://fixture.invalid:8080")
    assert check.healthy is healthy
    assert check.proxy_failure is proxy_failure


async def test_http_session_observation_survives_caught_error():
    class Transport:
        @asynccontextmanager
        async def session(self, **kwargs):
            yield self

        async def request(self, *args, **kwargs):
            raise ProxyTransportError("proxy failure")

    health = TransportHealth()
    async with ObservedHttpTransport(Transport(), health).session() as session:
        with pytest.raises(TransportError):
            await session.request("GET", "https://fixture.invalid")
    assert health.proxy_failed


async def test_browser_observation_survives_caught_error():
    class Transport:
        manual_timeout_seconds = 0

        @asynccontextmanager
        async def session(self, **kwargs):
            yield self

        async def navigate(self, url):
            raise BrowserError("net::ERR_PROXY_CONNECTION_FAILED at SECRET")

    health = TransportHealth()
    async with ObservedBrowserTransport(
        Transport(), health
    ).session() as browser:
        with pytest.raises(BrowserError):
            await browser.navigate("https://fixture.invalid")
    assert health.proxy_failed
    assert "SECRET" not in repr(health)


@pytest.mark.parametrize("proxy_failure", [False, True])
async def test_form_diagnostics_survive_health_wrapper_without_replay(
    proxy_failure,
):
    target = "https://vote.fixture.invalid/vote/example"
    error = BrowserError("net::ERR_PROXY_CONNECTION_FAILED")
    session = Mock(manual_timeout_seconds=180)
    session.click = AsyncMock(side_effect=error if proxy_failure else None)
    health = TransportHealth()
    browser = ObservedBrowserSession(session, health)
    if proxy_failure:
        with pytest.raises(BrowserError) as caught:
            await browser.click("#vote", document_post_urls=(target,))
        assert caught.value is error
    else:
        await browser.click("#vote", document_post_urls=(target,))
    session.click.assert_awaited_once_with(
        "#vote", document_post_urls=(target,)
    )
    assert health.proxy_failed is proxy_failure
