"""Passive, bounded collection of Turnstile-formatted error codes."""

import re
from urllib.parse import urlsplit

from playwright.async_api import ConsoleMessage, Error, Page

_ERROR = re.compile(r"\[Cloudflare Turnstile\] Error: ([0-9]{6})\.?\Z")


def _turnstile_source(url: str) -> bool:
    try:
        parsed = urlsplit(url)
        return (
            parsed.scheme == "https"
            and parsed.hostname == "challenges.cloudflare.com"
            and parsed.port in (None, 443)
            and parsed.username is None
            and parsed.password is None
            and parsed.path.startswith(
                ("/turnstile/", "/cdn-cgi/challenge-platform/")
            )
        )
    except ValueError:
        return False


class TurnstileObserver:
    """Keep at most eight distinct codes emitted during one browser session.

    Console warnings/errors must originate from a Cloudflare challenge script.
    Unhandled page errors must have the TurnstileError name and exact message
    format. These are diagnostic observations, not authenticated verdicts or
    terminal failures: a widget can recover later. No raw message, stack,
    source URL, console argument or token is retained.
    """

    def __init__(self, page: Page) -> None:
        self._page = page
        self._active = False
        self._codes: list[str] = []
        self.truncated = False

    def start(self) -> None:
        """Attach before navigation without changing the page or widget."""
        if not self._active:
            self._active = True
            self._page.on("console", self._on_console)
            self._page.on("pageerror", self._on_page_error)

    def stop(self) -> None:
        """Freeze diagnostics before saving state or holding the browser."""
        if self._active:
            self._active = False
            self._page.remove_listener("console", self._on_console)
            self._page.remove_listener("pageerror", self._on_page_error)

    def snapshot(self) -> tuple[str, ...]:
        """Return observed codes in arrival order, without browser objects."""
        return tuple(self._codes)

    def _on_console(self, message: ConsoleMessage) -> None:
        if (
            self._active
            and message.type in ("warning", "error")
            and _turnstile_source(message.location.get("url", ""))
        ):
            self._record(message.text)

    def _on_page_error(self, error: Error) -> None:
        if self._active and error.name == "TurnstileError":
            self._record(error.message)

    def _record(self, message: str) -> None:
        # Require the entire narrow format; do not extract arbitrary numbers
        # or preserve extra text that could contain page/session secrets.
        match = _ERROR.fullmatch(message) if len(message) <= 64 else None
        if match is None or match[1] in self._codes:
            return
        if len(self._codes) >= 8:
            self.truncated = True
        else:
            self._codes.append(match[1])
