"""Narrow, execution-scoped browser transport contracts."""

from contextlib import AbstractAsyncContextManager
from dataclasses import dataclass
from typing import Protocol


@dataclass(frozen=True, slots=True)
class BrowserRequestEvidence:
    """Allowlisted facts about a candidate request after the submit click.

    No URL, body, cookie, token, header value or driver error is retained.
    These requests are candidates, not proof that the site recorded a vote.
    """

    method: str
    resource_type: str
    status_code: int | None = None
    response_format: str | None = None
    cloudflare_challenge: bool | None = None
    failed: bool = False


@dataclass(frozen=True, slots=True)
class BrowserEvidence:
    """Transport facts collected from a page without domain interpretation."""

    final_url: str
    visible_text: str
    matched_selectors: tuple[str, ...]
    action_performed: bool
    html: str = ""
    post_submit_requests: tuple[BrowserRequestEvidence, ...] = ()
    requests_truncated: bool = False
    turnstile_error_codes: tuple[str, ...] = ()
    turnstile_errors_truncated: bool = False
    page_status_code: int | None = None
    cloudflare_ray_id: str | None = None


class BrowserSession(Protocol):
    """One page inside one isolated context and fixed network route."""

    manual_timeout_seconds: float

    async def navigate(self, url: str) -> BrowserEvidence:
        """Navigate to an adapter-selected URL and return page facts."""
        ...

    async def snapshot(
        self, selectors: tuple[str, ...] = ()
    ) -> BrowserEvidence:
        """Collect bounded text, URL, and selector-presence facts."""
        ...

    async def wait_for_any(
        self, selectors: tuple[str, ...]
    ) -> BrowserEvidence:
        """Wait within the configured bound for one adapter-owned result
        selector.
        """
        ...

    async def fill(self, selector: str, value: str) -> None:
        """Fill one adapter-owned form control."""
        ...

    async def click(
        self, selector: str, *, document_post_urls: tuple[str, ...] = ()
    ) -> None:
        """Perform one adapter-owned mutating click without implicit retry.

        An optional rejected-form recovery capability can explicitly rearm
        the session's guard after a proven rejection.

        Include exact adapter-owned cross-origin document POST URLs in
        passive diagnostics. This neither sends nor authorizes extra requests.
        """
        ...


class BrowserTransport(Protocol):
    """Factory for browser scopes isolated to one adapter execution."""

    def session(
        self, *, proxy_url: str | None = None
    ) -> AbstractAsyncContextManager[BrowserSession]:
        """Create a bounded context with one fixed optional proxy."""
        ...
