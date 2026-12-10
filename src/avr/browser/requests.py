"""Bounded passive diagnostics for requests after explicit submit clicks."""

from dataclasses import replace
from urllib.parse import urlsplit

from playwright.async_api import Page, Request, Response

from avr.browser.client import BrowserRequestEvidence
from avr.browser.errors import BrowserError


def _origin(url: str) -> tuple[str, str | None, int | None]:
    parsed = urlsplit(url)
    port = parsed.port or {"http": 80, "https": 443}.get(parsed.scheme)
    return parsed.scheme, parsed.hostname, port


class SubmissionObserver:
    """Observe up to eight top-frame mutating request candidates.

    Include same-origin traffic and exact adapter-owned document POST URLs.
    This does not intercept, replay or send traffic. Exclude pre-click
    requests, other cross-origin/iframe traffic, GETs and subresources.
    """

    def __init__(self, page: Page) -> None:
        self._page = page
        self._origin: tuple[str, str | None, int | None] | None = None
        self._document_post_urls: tuple[str, ...] = ()
        self._requests: dict[Request, BrowserRequestEvidence] = {}
        self.truncated = False
        self._active = False

    def start(self, *, document_post_urls: tuple[str, ...] = ()) -> None:
        """Start once and retain evidence across explicit recovery."""
        if self._active:
            return
        self._origin = _origin(self._page.url)
        self._document_post_urls = document_post_urls
        self._active = True
        self._page.on("request", self._on_request)
        self._page.on("response", self._on_response)
        self._page.on("requestfailed", self._on_failed)

    def stop(self) -> None:
        """Detach listeners before saving state or entering observation."""
        if self._active:
            self._active = False
            self._page.remove_listener("request", self._on_request)
            self._page.remove_listener("response", self._on_response)
            self._page.remove_listener("requestfailed", self._on_failed)

    def snapshot(self) -> tuple[BrowserRequestEvidence, ...]:
        """Return immutable summaries without exposing request objects."""
        return tuple(self._requests.values())

    def _on_request(self, request: Request) -> None:
        if not self._active:
            return
        try:
            if (
                request.method not in ("POST", "PUT", "PATCH", "DELETE")
                or request.resource_type not in ("fetch", "xhr", "document")
                or request.frame != self._page.main_frame
            ):
                return
            if _origin(request.url) != self._origin and not (
                request.method == "POST"
                and request.resource_type == "document"
                and request.url in self._document_post_urls
            ):
                return
        except BrowserError, ValueError:
            # Service-worker requests may not have a frame. Do not infer one.
            return
        if len(self._requests) >= 8:
            self.truncated = True
            return
        self._requests[request] = BrowserRequestEvidence(
            request.method, request.resource_type
        )

    def _on_response(self, response: Response) -> None:
        previous = self._requests.get(response.request)
        if not self._active or previous is None:
            return
        headers = response.headers
        media_type = headers.get("content-type", "").split(";", 1)[0].lower()
        response_format = (
            "json"
            if media_type == "application/json" or media_type.endswith("+json")
            else "html"
            if media_type in ("text/html", "application/xhtml+xml")
            else "other"
        )
        self._requests[response.request] = replace(
            previous,
            status_code=response.status,
            response_format=response_format,
            cloudflare_challenge=headers.get("cf-mitigated", "").lower()
            == "challenge",
        )

    def _on_failed(self, request: Request) -> None:
        previous = self._requests.get(request)
        if self._active and previous is not None:
            self._requests[request] = replace(previous, failed=True)
