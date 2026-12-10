"""Browser startup failures have actionable, redacted diagnostics."""

from unittest.mock import MagicMock

import pytest
from playwright.sync_api import Error as BrowserError
from playwright.sync_api import TimeoutError as BrowserTimeoutError

from avr.browser.diagnostics import check_browser

SECRET = "https://user:private-password@host.invalid/?token=private-token"


@pytest.fixture
def api(monkeypatch):
    manager = MagicMock()
    monkeypatch.setattr("playwright.sync_api.sync_playwright", lambda: manager)
    return manager.__enter__.return_value


@pytest.mark.parametrize(
    ("channel", "error", "code", "advice"),
    [
        (
            None,
            BrowserError("Executable doesn't exist at " + SECRET),
            "executable_missing",
            "playwright install chromium",
        ),
        (
            "chromium",
            BrowserError("Executable doesn't exist at " + SECRET),
            "executable_missing",
            "playwright install chromium",
        ),
        (
            "msedge",
            BrowserError(
                "Chromium distribution 'msedge' is not found " + SECRET
            ),
            "executable_missing",
            "Microsoft Edge",
        ),
        (
            "chrome-beta",
            BrowserError("Chromium distribution 'chrome-beta' is not found"),
            "executable_missing",
            "Google Chrome Beta",
        ),
        ("msedge", BrowserTimeoutError(SECRET), "launch_timeout", "timeout"),
        (
            "msedge",
            BrowserError(
                "Target page, context or browser has been closed " + SECRET
            ),
            "browser_closed",
            "exited or closed",
        ),
        (
            None,
            BrowserError("Host system is missing dependencies! " + SECRET),
            "host_dependencies_missing",
            "install-deps chromium",
        ),
        (
            "chrome",
            BrowserError("spawn EACCES " + SECRET),
            "permission_denied",
            "access",
        ),
        ("msedge", PermissionError(SECRET), "permission_denied", "access"),
        ("msedge", BrowserError(SECRET), "launch_failed", "unclassified"),
        (None, RuntimeError(SECRET), "launch_failed", "unclassified"),
    ],
)
def test_browser_failure_categories_do_not_leak_driver_logs(
    api, channel, error, code, advice
):
    api.chromium.launch.side_effect = error
    result = check_browser(channel=channel, headless=False, timeout_ms=1500)
    assert result.error_code == code
    assert advice in result.detail
    assert "private-password" not in repr(result)
    assert "private-token" not in repr(result)
    if channel not in (None, "chromium"):
        assert "install chromium" not in result.detail
    api.chromium.launch.assert_called_once_with(
        channel=channel, headless=False, timeout=1500
    )
    api.chromium.launch.return_value.new_page.assert_not_called()
    api.chromium.launch.return_value.new_context.assert_not_called()


@pytest.mark.parametrize("channel", ["invalid", "", "bundled", SECRET])
def test_invalid_channel_is_reported_without_launch_or_fallback(api, channel):
    result = check_browser(channel=channel, headless=True, timeout_ms=1000)
    assert result.error_code == "unsupported_channel"
    assert result.channel == "unsupported"
    assert "private-password" not in repr(result)
    api.chromium.launch.assert_not_called()


def test_shutdown_failure_keeps_browser_version_and_fails_check(api):
    browser = api.chromium.launch.return_value
    browser.version = "130.0.0.0"
    browser.close.side_effect = BrowserError("Target closed " + SECRET)
    result = check_browser(channel=None, headless=True, timeout_ms=1000)
    assert result.error_code == "browser_closed"
    assert result.version == "130.0.0.0"
    assert "private-token" not in repr(result)
    browser.close.assert_called_once()
