"""Observed verification errors inform diagnostics, never voting decisions."""

from dataclasses import replace
from unittest.mock import AsyncMock

import pytest

from avr.adapters.sites.priority import PRIORITY_ADAPTERS
from avr.browser.errors import BrowserError
from tests.adapters.test_priority import URLS, FakeBrowser, context_for


class DiagnosticBrowser(FakeBrowser):
    async def snapshot(self, selectors=()):
        return replace(
            await super().snapshot(selectors),
            turnstile_error_codes=("600010", "110600"),
            turnstile_errors_truncated=True,
        )


@pytest.mark.parametrize("operation", ["inspect", "vote"])
@pytest.mark.parametrize("state", ["manual", "form"])
async def test_codes_are_reported_without_overriding_site_outcome(
    operation, state
):
    adapter = PRIORITY_ADAPTERS[0]
    browser = DiagnosticBrowser(adapter, URLS[0], start=state)
    result = await getattr(adapter, operation)(
        context_for(adapter, 0, browser)
    )
    assert result.metadata["turnstile_error_codes"] == ["600010", "110600"]
    assert result.metadata["turnstile_errors_truncated"]
    if state == "manual":
        assert result.status.value == "manual_action_required"
    else:
        assert result.status.value == (
            "completed" if operation == "inspect" else "success"
        )
    assert browser.clicks == int(operation == "vote" and state == "form")
    assert result.error_code is None
    if operation == "vote":
        assert not result.retryable
        assert result.metadata["submission_attempted"] is bool(browser.clicks)


@pytest.mark.parametrize("operation", ["inspect", "vote"])
async def test_browser_close_keeps_last_observed_code(operation, monkeypatch):
    monkeypatch.setattr(
        "avr.adapters.sites.priority.asyncio.sleep", AsyncMock()
    )

    class ClosedBrowser(DiagnosticBrowser):
        manual_timeout_seconds = 1
        reads = 0

        async def snapshot(self, selectors=()):
            self.reads += 1
            if self.reads > 1:
                raise BrowserError(
                    "Target page, context or browser has been closed: secret"
                )
            return await super().snapshot(selectors)

    adapter = PRIORITY_ADAPTERS[0]
    browser = ClosedBrowser(adapter, URLS[0], start="manual")
    result = await getattr(adapter, operation)(
        context_for(adapter, 0, browser)
    )
    assert result.status.value == "manual_action_required"
    assert result.error_code == "browser_closed"
    assert result.metadata["turnstile_error_codes"] == ["600010", "110600"]
    assert "secret" not in repr(result)
    assert not browser.clicks
