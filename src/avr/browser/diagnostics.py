"""Browser startup checks with safe, channel-specific diagnostics."""

from dataclasses import dataclass
from pathlib import Path

from avr.browser.errors import BrowserError, browser_error_kind
from avr.browser.selection import (
    CHANNEL_NAMES,
    BrowserSelectionError,
    resolve_browser,
)


@dataclass(frozen=True, slots=True)
class BrowserCheck:
    """A browser probe result containing no raw driver logs or paths."""

    channel: str
    headless: bool
    version: str | None
    error_code: str | None
    detail: str


def _failure(error: Exception, channel: str) -> tuple[str, str]:
    if isinstance(error, BrowserError):
        message = str(error).casefold()
        if "executable doesn't exist" in message or (
            "chromium distribution" in message and "is not found" in message
        ):
            advice = (
                "Run uv run --locked playwright install chromium."
                if channel in ("bundled", "chromium")
                else f"Install or repair {CHANNEL_NAMES[channel]} in its "
                "standard location, or select an installed browser channel."
            )
            return "executable_missing", advice
        if "host system is missing dependencies" in message:
            return (
                "host_dependencies_missing",
                "Browser runtime libraries are missing; on Linux run "
                "uv run --locked playwright install-deps chromium.",
            )
        kind = browser_error_kind(error)
        if kind == "timeout":
            return "launch_timeout", "Browser startup exceeded its timeout."
        if kind == "closed":
            return (
                "browser_closed",
                "Browser exited or closed during the check. Check whether "
                "it starts normally and whether local policies restrict it.",
            )
        if "eacces" in message or "access is denied" in message:
            return "permission_denied", "Browser startup was denied access."
    if isinstance(error, PermissionError):
        return "permission_denied", "Browser startup was denied access."
    return (
        "launch_failed",
        "Browser startup or shutdown failed for an unclassified reason.",
    )


def check_browser(
    *,
    channel: str | None,
    headless: bool,
    timeout_ms: int,
    executable_path: Path | None = None,
) -> BrowserCheck:
    """Launch once without navigating or restoring project browser state."""
    try:
        selection = resolve_browser(channel, executable_path)
    except BrowserSelectionError as exc:
        return BrowserCheck(exc.label, headless, None, exc.code, str(exc))
    selected = selection.label
    from playwright.sync_api import sync_playwright

    version = None
    try:
        with sync_playwright() as api:
            browser = api.chromium.launch(
                **selection.launch_options(
                    headless=headless, timeout_ms=timeout_ms
                )
            )
            try:
                version = browser.version
            finally:
                browser.close()
    except Exception as exc:
        code, detail = _failure(exc, selected)
        return BrowserCheck(selected, headless, version, code, detail)
    return BrowserCheck(
        selected, headless, version, None, "Browser startup and shutdown OK."
    )
