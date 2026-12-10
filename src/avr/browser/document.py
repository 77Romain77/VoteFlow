"""Minimal diagnostics for the most recent main-frame document response."""

import re
from urllib.parse import urldefrag

from playwright.async_api import Page, Request, Response

from avr.browser.errors import BrowserError

_RAY_ID = re.compile(r"[0-9a-f]{16}(?:-[a-z]{3})?", re.IGNORECASE)


class DocumentObserver:
    """Passively retain one HTTP status and a validated Cloudflare Ray ID.

    The request is retained only to correlate its response with the snapshot.
    No request URL, cookies, bodies or other headers are exported.
    """

    def __init__(self, page: Page) -> None:
        self._page = page
        self._active = False
        self._request: Request | None = None
        self._status: int | None = None
        self._ray: str | None = None

    def start(self) -> None:
        """Observe navigation before the first page load."""
        if not self._active:
            self._active = True
            self._page.on("request", self._on_request)
            self._page.on("response", self._on_response)

    def stop(self) -> None:
        """Freeze diagnostics before a finalized debug hold."""
        if self._active:
            self._active = False
            self._page.remove_listener("request", self._on_request)
            self._page.remove_listener("response", self._on_response)

    def snapshot(self, url: str) -> tuple[int | None, str | None]:
        """Return facts only for the document matching the DOM snapshot."""
        try:
            if self._request is not None and (
                urldefrag(self._request.url)[0] == urldefrag(url)[0]
            ):
                return self._status, self._ray
        except BrowserError, ValueError:
            pass
        return None, None

    def _on_request(self, request: Request) -> None:
        if not self._active:
            return
        try:
            if (
                request.resource_type != "document"
                or not request.is_navigation_request()
                or request.frame != self._page.main_frame
            ):
                return
        except BrowserError:
            return
        # A new navigation must not inherit an earlier response's Ray ID,
        # even if it reloads the same URL and fails before receiving headers.
        self._request = request
        self._status = None
        self._ray = None

    def _on_response(self, response: Response) -> None:
        if not self._active or response.request != self._request:
            return
        try:
            status = response.status
            ray = response.headers.get("cf-ray", "")
            self._status = status if 100 <= status <= 599 else None
            self._ray = ray if _RAY_ID.fullmatch(ray) else None
        except BrowserError:
            self._status = None
            self._ray = None
