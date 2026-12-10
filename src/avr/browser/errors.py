"""Browser driver failure exposed through the transport boundary."""

from playwright.async_api import Error as BrowserError
from playwright.async_api import TimeoutError as BrowserTimeoutError

__all__ = ["BrowserError", "browser_error_kind"]


def browser_error_kind(error: BrowserError) -> str:
    """Classify a driver failure without exposing its message or call log."""
    if isinstance(error, BrowserTimeoutError):
        return "timeout"
    message = str(error).casefold()
    if any(
        text in message
        for text in (
            "execution context was destroyed",
            "cannot find context with specified id",
            "document is not ready for a snapshot",
        )
    ):
        return "navigation_interrupted"
    if any(
        text in message
        for text in (
            "target page, context or browser has been closed",
            "target closed",
            "browser has been closed",
        )
    ):
        return "closed"
    return "driver_error"
