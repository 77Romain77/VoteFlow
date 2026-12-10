"""Navigation retries are bounded and never repeat browser mutations."""

from unittest.mock import AsyncMock, Mock

import pytest
from playwright.async_api import Page
from playwright.async_api import TimeoutError as BrowserTimeoutError

from avr.browser.errors import BrowserError, browser_error_kind
from avr.browser.playwright_client import _PlaywrightSession


@pytest.mark.parametrize(
    ("error", "kind"),
    [
        (BrowserTimeoutError("secret call log"), "timeout"),
        (
            BrowserError("Execution context was destroyed"),
            "navigation_interrupted",
        ),
        (
            BrowserError("Cannot find context with specified id"),
            "navigation_interrupted",
        ),
        (
            BrowserError("Target page, context or browser has been closed"),
            "closed",
        ),
        (BrowserError("unexpected secret call log"), "driver_error"),
    ],
)
def test_browser_errors_have_only_allowlisted_diagnostics(error, kind):
    assert browser_error_kind(error) == kind


@pytest.fixture
def page():
    page = Mock(spec=Page)
    page.evaluate = AsyncMock()
    page.goto = AsyncMock()
    return page


@pytest.fixture(autouse=True)
def no_retry_delay(monkeypatch):
    monkeypatch.setattr(
        "avr.browser.playwright_client.asyncio.sleep", AsyncMock()
    )


@pytest.mark.parametrize(
    "interruption",
    [None, BrowserError("Execution context was destroyed during navigation")],
)
async def test_navigation_interruption_retries_only_the_read(
    page, interruption
):
    page.evaluate.side_effect = [
        interruption,
        {
            "url": "https://fixture.invalid/ready",
            "text": "ready text",
            "html": "<body>ready</body>",
        },
    ]
    session = _PlaywrightSession(page, text_limit=5)
    evidence = await session.snapshot()
    assert evidence.final_url == "https://fixture.invalid/ready"
    assert evidence.html == "<body>ready</body>"
    assert evidence.visible_text == "ready"
    assert not evidence.action_performed
    assert page.evaluate.await_count == 2
    page.goto.assert_not_called()
    page.locator.assert_not_called()


async def test_repeated_navigation_interruption_stops_after_three_reads(page):
    page.evaluate.side_effect = BrowserError("Execution context was destroyed")
    with pytest.raises(BrowserError):
        await _PlaywrightSession(page, text_limit=5).snapshot()
    assert page.evaluate.await_count == 3
    page.goto.assert_not_called()
    page.locator.assert_not_called()


@pytest.mark.parametrize(
    "error",
    [
        BrowserTimeoutError("timed out"),
        BrowserError("Target closed"),
        BrowserError("other"),
    ],
)
async def test_other_browser_errors_are_not_retried(page, error):
    page.evaluate.side_effect = error
    with pytest.raises(BrowserError):
        await _PlaywrightSession(page, text_limit=5).snapshot()
    assert page.evaluate.await_count == 1
    page.goto.assert_not_called()
