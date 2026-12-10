"""Private, fixed-route diagnostics never modify projects or submit forms."""

import json
import sys
from contextlib import asynccontextmanager
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock, Mock

import pytest

from avr.browser.client import BrowserEvidence
from avr.browser.errors import BrowserError
from avr.browser.selection import BrowserSelection
from avr.domain.enums import ProxyProtocol
from avr.domain.errors import TransportError
from avr.http.client import HttpResponse
from avr.persistence.models import ProxyRecord
from avr.proxies.service import ProxyService
from tests.helpers import site_fixture
from tests.unit.test_headless_identity_probe import mock_browser, route_for
from tools import proxy_browser_probe as probe

URL = "https://serveur-minecraft.com/123"
PROXY = "http://test-user:test-password@proxy.invalid:8080"
AGENT = "Synthetic Browser/1"
IP = "198.51.100.1"


@pytest.mark.parametrize(
    "value", [None, "", "private-token", "a" * 129, "1.2.3.999"]
)
def test_bad_echo_values_are_not_exposed(value):
    with pytest.raises(ValueError, match=r"^Invalid IP response$"):
        probe.parse_ip(value)


@pytest.mark.parametrize(
    "http,browser,stable",
    [
        ([IP, IP], [IP, IP], True),
        ([IP, IP], ["198.51.100.2"] * 2, False),
        ([IP, "198.51.100.2"], [IP, IP], False),
        ([IP, IP], [IP, "198.51.100.2"], False),
    ],
)
def test_only_complete_matching_samples_establish_observed_stability(
    http, browser, stable
):
    result = probe.compare_ips(http, browser)
    assert result["all_samples_match"] is stable
    assert IP not in json.dumps(result)
    with pytest.raises(ValueError, match="Incomplete"):
        probe.compare_ips(http[:1], browser)


def test_saved_proxy_read_does_not_change_database_or_keyring(
    session, monkeypatch
):
    monkeypatch.setattr("keyring.set_password", lambda *_: None)
    monkeypatch.setattr("keyring.get_password", lambda *_: "test-password")
    row = ProxyService(session).add(
        "diagnostic",
        ProxyProtocol.HTTP,
        "proxy.invalid",
        8080,
        username="test-user",
        password="test-password",
    )
    database = Path(session.bind.url.database)
    before = database.read_bytes()
    assert probe.load_proxy(row.id, database) == PROXY
    assert database.read_bytes() == before
    session.get(ProxyRecord, row.id).enabled = False
    session.commit()
    with pytest.raises(ValueError, match="enabled HTTP"):
        probe.load_proxy(row.id, database)


@pytest.mark.parametrize(
    "status,error",
    [(200, None), (302, None), (200, TransportError("private failure"))],
)
async def test_http_sample_uses_only_selected_route_and_bounded_response(
    monkeypatch, status, error
):
    session = SimpleNamespace(
        request=AsyncMock(
            return_value=HttpResponse(status, IP, probe.ECHO_URL, {}),
            side_effect=error,
        )
    )
    seen = []

    class Transport:
        def __init__(self, timeout, max_response_bytes):
            assert timeout == 3 and max_response_bytes == 128

        @asynccontextmanager
        async def session(self, *, proxy_url):
            seen.append(proxy_url)
            yield session

    monkeypatch.setattr(probe, "HttpxTransport", Transport)
    if error or status != 200:
        with pytest.raises(TransportError if error else ValueError):
            await probe.http_ip(PROXY, 3000)
    else:
        assert await probe.http_ip(PROXY, 3000) == IP
    assert seen == [PROXY]
    session.request.assert_awaited_once_with(
        "GET",
        probe.ECHO_URL,
        headers={"Cache-Control": "no-cache"},
        follow_redirects=False,
    )


@pytest.mark.parametrize("failure", [False, True])
async def test_browser_proxy_gate_and_cleanup_without_state_save(failure):
    browser, context, page = mock_browser()
    page.evaluate = AsyncMock(side_effect=[AGENT, IP])
    page.goto = AsyncMock(
        return_value=SimpleNamespace(status=200),
        side_effect=BrowserError("private proxy credential")
        if failure
        else None,
    )
    if failure:
        with pytest.raises(BrowserError):
            await probe.browser_ip(browser, PROXY, AGENT, 3000)
    else:
        assert await probe.browser_ip(browser, PROXY, AGENT, 3000) == IP
    browser.new_context.assert_awaited_once_with(
        proxy={
            "server": "http://proxy.invalid:8080",
            "username": "test-user",
            "password": "test-password",
        },
        user_agent=AGENT,
        service_workers="block",
        accept_downloads=False,
    )
    route = route_for(page, "POST", probe.ECHO_URL, navigation=True)
    await context.route.call_args.args[1](route)
    route.abort.assert_awaited_once()
    context.storage_state.assert_not_called()
    context.close.assert_awaited_once()
    page.locator.assert_not_called()


async def test_site_is_read_only_and_returns_no_html_or_tokens(monkeypatch):
    browser, context, page = mock_browser(AGENT)
    session = Mock()
    session.navigate = AsyncMock(
        return_value=BrowserEvidence(
            URL,
            "private",
            (),
            False,
            site_fixture("serveur-minecraft-com", "provider-form.html"),
            page_status_code=200,
        )
    )
    monkeypatch.setattr(probe, "_PlaywrightSession", lambda *a, **kw: session)
    result = await probe.inspect_site(browser, PROXY, AGENT, 3000, URL)
    assert result["assessment"] == "manual" and result["nickname_found"]
    assert result["submit_found"]
    assert "synthetic" not in json.dumps(result)
    session.fill.assert_not_called()
    session.click.assert_not_called()
    session.stop_diagnostics.assert_called_once()
    context.close.assert_awaited_once()
    route = route_for(page, "POST", URL)
    await context.route.call_args.args[1](route)
    route.abort.assert_awaited_once()


@pytest.mark.parametrize(
    "error",
    [
        None,
        BrowserError("test-password"),
        TransportError("test-password"),
        ValueError("test-password"),
    ],
)
async def test_probe_samples_twice_without_direct_fallback_or_secret_output(
    monkeypatch, error
):
    browser, _context, _page = mock_browser()
    manager = Mock()
    manager.__aenter__ = AsyncMock(
        return_value=SimpleNamespace(
            chromium=SimpleNamespace(launch=AsyncMock(return_value=browser)),
        )
    )
    manager.__aexit__ = AsyncMock(return_value=None)
    monkeypatch.setattr(probe, "async_playwright", lambda: manager)
    monkeypatch.setattr(
        probe, "headless_user_agent", AsyncMock(return_value=AGENT)
    )
    http = AsyncMock(return_value=IP, side_effect=error)
    chromium = AsyncMock(return_value=IP)
    site = AsyncMock(return_value={"assessment": "ready"})
    monkeypatch.setattr(probe, "http_ip", http)
    monkeypatch.setattr(probe, "browser_ip", chromium)
    monkeypatch.setattr(probe, "inspect_site", site)
    monkeypatch.setattr(probe.asyncio, "sleep", AsyncMock())
    result = await probe.probe(URL, PROXY, BrowserSelection("brave"), 3000, 50)
    assert http.await_count == (1 if error else 2)
    assert all(c.args == (PROXY, 3000) for c in http.await_args_list)
    if error:
        assert result["stage"] == "http_ip_1" and "error_code" in result
        chromium.assert_not_awaited()
        site.assert_not_awaited()
    else:
        assert result["all_samples_match"]
        assert chromium.await_count == 2
        site.assert_awaited_once_with(browser, PROXY, AGENT, 3000, URL)
        probe.asyncio.sleep.assert_awaited_once_with(50)
    assert "test-password" not in json.dumps(result) and IP not in json.dumps(
        result
    )
    browser.close.assert_awaited_once()


def test_main_hides_configuration_errors(monkeypatch, capsys):
    monkeypatch.setattr(sys, "argv", ["probe", "saved", URL])
    monkeypatch.setattr(
        probe,
        "load_settings",
        Mock(side_effect=ValueError("private credential")),
    )
    assert probe.main() == 1
    assert json.loads(capsys.readouterr().out) == {
        "error_code": "probe_configuration"
    }
