"""Headless identity comes from the running binary without page requests."""

import json
from unittest.mock import AsyncMock, MagicMock, Mock

import pytest

from avr.browser.errors import BrowserError
from avr.browser.identity import headless_user_agent
from avr.browser.playwright_client import PlaywrightTransport
from avr.browser.state import IDENTITY_KEY

HEADLESS = "Mozilla/5.0 HeadlessChrome/155.0.0.0 Safari/537.36"
STANDARD = HEADLESS.replace("HeadlessChrome/", "Chrome/")


def browser_metadata(agent):
    connection = Mock()
    connection.send = AsyncMock(return_value={"userAgent": agent})
    connection.detach = AsyncMock()
    browser = Mock()
    browser.new_browser_cdp_session = AsyncMock(return_value=connection)
    return browser, connection


@pytest.mark.parametrize(
    "platform,version",
    [
        ("Windows NT 10.0; Win64; x64", "155.0.0.0"),
        ("Macintosh; Intel Mac OS X 10_15_7", "156.1.2.3"),
        ("X11; Linux x86_64", "153.0.8010.12"),
    ],
)
async def test_headless_identity_keeps_actual_platform_and_version(
    platform, version
):
    agent = (
        f"Mozilla/5.0 ({platform}) AppleWebKit/537.36 (KHTML, like Gecko) "
        f"HeadlessChrome/{version} Safari/537.36"
    )
    browser, connection = browser_metadata(agent)
    assert await headless_user_agent(browser) == agent.replace(
        "HeadlessChrome/", "Chrome/"
    )
    connection.send.assert_awaited_once_with("Browser.getVersion")
    connection.detach.assert_awaited_once()
    browser.new_context.assert_not_called()
    browser.new_page.assert_not_called()


async def test_standard_user_agent_needs_no_override():
    browser, connection = browser_metadata("Mozilla/5.0 Chrome/155.0.0.0")
    assert await headless_user_agent(browser) is None
    connection.detach.assert_awaited_once()


@pytest.mark.parametrize(
    "agent",
    [
        None,
        "",
        42,
        "private\nvalue",
        "x" * 1025,
        "HeadlessChrome/private",
        "HeadlessChrome/155.0.0.0 HeadlessChrome/155.0.0.0",
        "PrefixHeadlessChrome/155.0.0.0",
    ],
)
async def test_invalid_metadata_stops_and_detaches_without_echoing(agent):
    browser, connection = browser_metadata(agent)
    with pytest.raises(BrowserError) as error:
        await headless_user_agent(browser)
    assert "private" not in str(error.value)
    connection.detach.assert_awaited_once()
    browser.new_context.assert_not_called()


async def test_metadata_driver_error_still_detaches():
    browser, connection = browser_metadata(None)
    connection.send.side_effect = BrowserError("Target closed")
    with pytest.raises(BrowserError):
        await headless_user_agent(browser)
    connection.detach.assert_awaited_once()


@pytest.fixture
def transport_browser(monkeypatch):
    browser, connection = browser_metadata(HEADLESS)
    context, page = Mock(), Mock()
    browser.new_context = AsyncMock(return_value=context)
    browser.close = AsyncMock()
    context.new_page = AsyncMock(return_value=page)
    context.close = AsyncMock()
    context.storage_state = AsyncMock(
        return_value={"cookies": [], "origins": []}
    )
    page.evaluate = AsyncMock(return_value=STANDARD)
    manager = MagicMock()
    api = manager.__aenter__.return_value
    api.chromium.launch = AsyncMock(return_value=browser)
    monkeypatch.setattr(
        "avr.browser.playwright_client.async_playwright", lambda: manager
    )
    return browser, connection, context, page, api


@pytest.mark.parametrize("headless", [False, True])
@pytest.mark.parametrize("saved", [None, "Provider HeadlessChrome/123.0.0.0"])
async def test_saved_provider_identity_precedes_launch_default(
    transport_browser, tmp_path, headless, saved
):
    browser, connection, context, page, api = transport_browser
    transport = PlaywrightTransport(headless=headless).for_project(
        tmp_path, "project", "proxy"
    )
    storage = {"cookies": [], "origins": []}
    if saved:
        transport.state_path.write_text(
            json.dumps({**storage, IDENTITY_KEY: saved})
        )
    expected = saved or (STANDARD if headless else None)
    page.evaluate.return_value = expected
    async with transport.session(proxy_url="http://proxy.invalid:8080"):
        page.goto.assert_not_called()
    browser.new_context.assert_awaited_once_with(
        service_workers="allow",
        proxy={"server": "http://proxy.invalid:8080"},
        storage_state=storage if saved else None,
        user_agent=expected,
    )
    assert api.chromium.launch.call_args.kwargs["headless"] is headless
    assert connection.send.await_count == int(headless and saved is None)
    assert page.evaluate.await_count == int(expected is not None)
    # Derived defaults are recomputed after browser updates, not persisted
    # as if they were provider requirements. Provider identities persist.
    assert json.loads(transport.state_path.read_text()) == (
        {**storage, IDENTITY_KEY: saved} if saved else storage
    )
    browser.close.assert_awaited_once()
    context.close.assert_awaited_once()


async def test_unapplied_identity_stops_before_navigation_or_saving(
    transport_browser, tmp_path
):
    browser, connection, context, page, _ = transport_browser
    page.evaluate.return_value = "Unexpected Browser"
    transport = PlaywrightTransport().for_project(tmp_path, "project", None)
    with pytest.raises(BrowserError, match="Could not apply browser identity"):
        async with transport.session():
            pytest.fail("Unverified identity must not reach the adapter")
    page.goto.assert_not_called()
    context.storage_state.assert_not_called()
    assert not transport.state_path.exists()
    connection.detach.assert_awaited_once()
    context.close.assert_awaited_once()
    browser.close.assert_awaited_once()


async def test_invalid_browser_metadata_closes_before_context_creation(
    transport_browser,
):
    browser, connection, _, _, _ = transport_browser
    connection.send.return_value = {"userAgent": "private\ninvalid"}
    with pytest.raises(BrowserError, match="invalid identity"):
        async with PlaywrightTransport().session():
            pytest.fail("Invalid identity must not reach the adapter")
    browser.new_context.assert_not_called()
    connection.detach.assert_awaited_once()
    browser.close.assert_awaited_once()
