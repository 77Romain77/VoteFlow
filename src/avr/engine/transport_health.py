"""Observe explicit proxy failures even when adapters handle exceptions."""

from collections.abc import AsyncIterator, Awaitable, Mapping
from contextlib import asynccontextmanager
from dataclasses import dataclass

from avr.browser.captcha import (
    CaptchaBrowserSession,
    CaptchaTarget,
    RejectedFormRecovery,
)
from avr.browser.client import (
    BrowserEvidence,
    BrowserSession,
    BrowserTransport,
)
from avr.browser.errors import BrowserError
from avr.captcha.base import CaptchaError, CaptchaSolver
from avr.domain.errors import ProxyTransportError
from avr.http.client import HttpResponse, HttpSession, HttpTransport


@dataclass(slots=True)
class TransportHealth:
    """Per-execution facts; generic timeouts do not incriminate a proxy."""

    proxy_failed: bool = False

    def observe(self, error: Exception) -> None:
        """Recognize only explicit proxy errors without retaining secrets."""
        if isinstance(error, ProxyTransportError) or (
            isinstance(error, BrowserError)
            and any(
                code in str(error)
                for code in (
                    "net::ERR_PROXY_CONNECTION_FAILED",
                    "net::ERR_PROXY_AUTH_UNSUPPORTED",
                    "net::ERR_NO_SUPPORTED_PROXIES",
                    "net::ERR_SOCKS_CONNECTION_FAILED",
                    "net::ERR_PROXY_CERTIFICATE_INVALID",
                )
            )
        ):
            self.proxy_failed = True

    async def call[T](self, operation: Awaitable[T]) -> T:
        """Observe an exception and preserve it for the adapter to handle."""
        try:
            return await operation
        except Exception as exc:
            self.observe(exc)
            raise


class ObservedHttpSession:
    """Delegate requests while preserving transport failure evidence."""

    def __init__(self, session: HttpSession, health: TransportHealth) -> None:
        self.session, self.health = session, health

    async def request(
        self,
        method: str,
        url: str,
        *,
        data: Mapping[str, str] | None = None,
        headers: Mapping[str, str] | None = None,
        follow_redirects: bool | None = None,
    ) -> HttpResponse:
        """Issue one request without retrying it."""
        if headers is None and follow_redirects is None:
            return await self.health.call(
                self.session.request(method, url, data=data)
            )
        return await self.health.call(
            self.session.request(
                method,
                url,
                data=data,
                headers=headers,
                follow_redirects=follow_redirects,
            )
        )


class ObservedHttpTransport:
    """Retain diagnostics independently of an adapter's result wording."""

    def __init__(
        self, transport: HttpTransport, health: TransportHealth
    ) -> None:
        self.transport, self.health = transport, health

    async def request(
        self,
        method: str,
        url: str,
        *,
        data: Mapping[str, str] | None = None,
        proxy_url: str | None = None,
    ) -> HttpResponse:
        """Preserve the explicitly selected route and original exception."""
        return await self.health.call(
            self.transport.request(method, url, data=data, proxy_url=proxy_url)
        )

    @asynccontextmanager
    async def session(
        self, *, proxy_url: str | None = None
    ) -> AsyncIterator[HttpSession]:
        """Wrap one execution's session without changing its lifetime."""
        try:
            async with self.transport.session(proxy_url=proxy_url) as session:
                yield ObservedHttpSession(session, self.health)
        except Exception as exc:
            self.health.observe(exc)
            raise


class ObservedBrowserSession:
    """Record transport facts before an adapter catches a browser error."""

    def __init__(
        self, session: BrowserSession, health: TransportHealth
    ) -> None:
        self.session, self.health = session, health
        self.manual_timeout_seconds = session.manual_timeout_seconds

    async def enable_captcha(
        self, target: CaptchaTarget, *, inspection: bool
    ) -> None:
        """Forward capture; keep provider errors separate from proxy health."""
        if not isinstance(self.session, CaptchaBrowserSession):
            raise CaptchaError(
                "captcha_configuration",
                "Browser does not support CAPTCHA capture",
            )
        await self.session.enable_captcha(target, inspection=inspection)

    async def solve_captcha(
        self,
        solver: CaptchaSolver,
        *,
        proxy_url: str | None,
        page_challenge: bool,
    ) -> None:
        """Keep provider control traffic separate from transport health."""
        if not isinstance(self.session, CaptchaBrowserSession):
            raise CaptchaError(
                "captcha_configuration",
                "Browser does not support CAPTCHA capture",
            )
        await self.session.solve_captcha(
            solver, proxy_url=proxy_url, page_challenge=page_challenge
        )

    async def navigate(self, url: str) -> BrowserEvidence:
        """Navigate once through the original session."""
        return await self.health.call(self.session.navigate(url))

    async def renew_rejected_form(self) -> bool:
        """Retain the same route and forward optional rejection recovery."""
        if not isinstance(self.session, RejectedFormRecovery):
            return False
        return await self.health.call(self.session.renew_rejected_form())

    async def snapshot(
        self, selectors: tuple[str, ...] = ()
    ) -> BrowserEvidence:
        """Read the original browser evidence."""
        return await self.health.call(self.session.snapshot(selectors))

    async def wait_for_any(
        self, selectors: tuple[str, ...]
    ) -> BrowserEvidence:
        """Wait using the original session's timeout."""
        return await self.health.call(self.session.wait_for_any(selectors))

    async def fill(self, selector: str, value: str) -> None:
        """Fill a control without changing the original error behavior."""
        await self.health.call(self.session.fill(selector, value))

    async def click(
        self, selector: str, *, document_post_urls: tuple[str, ...] = ()
    ) -> None:
        """Preserve the original session's explicit action guard."""
        await self.health.call(
            self.session.click(selector, document_post_urls=document_post_urls)
            if document_post_urls
            else self.session.click(selector)
        )


class ObservedBrowserTransport:
    """Observe one browser context and keep its assigned route unchanged."""

    def __init__(
        self, transport: BrowserTransport, health: TransportHealth
    ) -> None:
        self.transport, self.health = transport, health

    @asynccontextmanager
    async def session(
        self, *, proxy_url: str | None = None
    ) -> AsyncIterator[BrowserSession]:
        """Preserve session lifetime, state persistence, and errors."""
        try:
            async with self.transport.session(proxy_url=proxy_url) as session:
                yield ObservedBrowserSession(session, self.health)
        except Exception as exc:
            self.health.observe(exc)
            raise
