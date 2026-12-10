"""Playwright browser sessions with isolated persistent project state."""

import asyncio
import json
import os
from collections.abc import AsyncIterator
from contextlib import AsyncExitStack, asynccontextmanager
from pathlib import Path
from urllib.parse import unquote, urlsplit

from playwright.async_api import Page, ProxySettings, async_playwright

from avr.browser.captcha import BrowserCaptchaBridge, CaptchaTarget
from avr.browser.client import BrowserEvidence, BrowserSession
from avr.browser.debug import BrowserDebugController
from avr.browser.document import DocumentObserver
from avr.browser.errors import BrowserError, browser_error_kind
from avr.browser.identity import BrowserIdentity, headless_user_agent
from avr.browser.requests import SubmissionObserver
from avr.browser.selection import resolve_browser
from avr.browser.state import (
    load_browser_state,
    session_state_path,
    state_with_identity,
)
from avr.browser.turnstile import TurnstileObserver
from avr.captcha.base import CaptchaError, CaptchaSolver


def browser_proxy(url: str | None) -> ProxySettings | None:
    """Separate credentials from a proxy URL as required by Playwright."""
    if url is None:
        return None
    parsed = urlsplit(url)
    host = parsed.hostname or ""
    if ":" in host:
        host = f"[{host}]"
    result: ProxySettings = {
        "server": f"{parsed.scheme}://{host}:{parsed.port}"
    }
    if parsed.username is not None:
        if parsed.scheme == "socks5":
            raise ValueError(
                "Chromium does not support authenticated "
                "SOCKS5; use HTTP proxy authentication"
            )
        result["username"] = unquote(parsed.username)
    if parsed.password is not None:
        result["password"] = unquote(parsed.password)
    return result


class _PlaywrightSession:
    def __init__(
        self,
        page: Page,
        *,
        text_limit: int,
        manual_timeout_seconds: float = 0,
        captcha_enabled: bool = False,
        identity: BrowserIdentity | None = None,
    ) -> None:
        self._page = page
        self._captcha_enabled = captcha_enabled
        self._identity = (
            identity if identity is not None else BrowserIdentity()
        )
        self._captcha: BrowserCaptchaBridge | None = None
        self._text_limit = text_limit
        self._action_performed = False
        self._recovery_navigation = False
        self._document = DocumentObserver(page)
        self._document.start()
        self._submission = SubmissionObserver(page)
        self._turnstile = TurnstileObserver(page)
        self._turnstile.start()
        self.manual_timeout_seconds = manual_timeout_seconds

    async def enable_captcha(
        self, target: CaptchaTarget, *, inspection: bool
    ) -> None:
        """Prepare opt-in capture before the first page navigation."""
        if not self._captcha_enabled or self._captcha is not None:
            raise CaptchaError(
                "captcha_configuration", "Browser CAPTCHA mode is unavailable"
            )
        self._captcha = BrowserCaptchaBridge(
            self._page, target, inspection=inspection, identity=self._identity
        )
        await self._captcha.install()

    async def solve_captcha(
        self,
        solver: CaptchaSolver,
        *,
        proxy_url: str | None,
        page_challenge: bool,
    ) -> None:
        """Delegate one explicit task using the session's guarded callback."""
        if self._captcha is None:
            raise CaptchaError(
                "captcha_configuration", "Browser CAPTCHA mode is unavailable"
            )
        await self._captcha.solve(
            solver, proxy_url=proxy_url, page_challenge=page_challenge
        )

    async def navigate(self, url: str) -> BrowserEvidence:
        """Navigate once without transport-level retry."""
        await self._page.goto(url, wait_until="domcontentloaded")
        return await self.snapshot()

    async def snapshot(
        self, selectors: tuple[str, ...] = ()
    ) -> BrowserEvidence:
        """Retry only a read interrupted by navigation, at most twice."""
        for attempt in range(3):
            try:
                return await self._snapshot_once(selectors)
            except BrowserError as exc:
                if (
                    browser_error_kind(exc) != "navigation_interrupted"
                    or attempt == 2
                ):
                    raise
                await asyncio.sleep(0.1)
        raise AssertionError("snapshot retry loop exhausted")

    async def _snapshot_once(
        self, selectors: tuple[str, ...]
    ) -> BrowserEvidence:
        matched = []
        for selector in selectors:
            if await self._page.locator(selector).first.is_visible():
                matched.append(selector)
        # Clone the DOM to include live form values without mutating the page.
        # Read URL, text and HTML from the same document in one evaluation.
        snapshot = await self._page.evaluate("""() => {
            if (!document.documentElement || !document.body) return null;
            const clone = document.documentElement.cloneNode(true);
            const original = document.querySelectorAll('input,textarea');
            clone.querySelectorAll('input,textarea').forEach((el, i) => {
                el.setAttribute('value', original[i].value);
            });
            const originals = document.querySelectorAll('*');
            clone.querySelectorAll('*').forEach((el, i) => {
                const original = originals[i + 1];
                if (original && getComputedStyle(original).display === 'none'
                    && !original.matches('input,textarea')) {
                    el.setAttribute('hidden', '');
                }
            });
            return {
                url: location.href,
                text: document.body.innerText,
                html: clone.outerHTML.slice(0, 1000000),
            };
        }""")
        if snapshot is None:
            raise BrowserError("Document is not ready for a snapshot")
        status, ray = self._document.snapshot(snapshot["url"])
        return BrowserEvidence(
            snapshot["url"],
            snapshot["text"][: self._text_limit],
            tuple(matched),
            self._action_performed,
            snapshot["html"],
            self._submission.snapshot(),
            self._submission.truncated,
            self._turnstile.snapshot(),
            self._turnstile.truncated,
            status,
            ray,
        )

    async def wait_for_any(
        self, selectors: tuple[str, ...]
    ) -> BrowserEvidence:
        """Wait for visible result evidence within the configured timeout."""
        if not selectors:
            raise ValueError("at least one result selector is required")
        await self._page.locator(", ".join(selectors)).first.wait_for(
            state="visible"
        )
        return await self.snapshot(selectors)

    async def fill(self, selector: str, value: str) -> None:
        """Fill one adapter-owned control."""
        await self._page.locator(selector).first.fill(value)

    async def click(
        self, selector: str, *, document_post_urls: tuple[str, ...] = ()
    ) -> None:
        """Dispatch once per attempt unless explicitly rearmed."""
        if self._action_performed:
            raise RuntimeError(
                "a mutating browser action was already attempted"
            )
        if self._captcha is not None:
            self._captcha.allow_submit()
        self._action_performed = True
        self._submission.start(document_post_urls=document_post_urls)
        if self._recovery_navigation:
            self._recovery_navigation = False
            # The old rejection remains visible until the native POST loads.
            # A timeout leaves this attempt unresolved, never rejected by the
            # previous document's banner.
            async with self._page.expect_navigation(
                wait_until="domcontentloaded"
            ):
                await self._page.locator(selector).first.click(
                    no_wait_after=True
                )
        else:
            await self._page.locator(selector).first.click(no_wait_after=True)

    async def renew_rejected_form(self) -> bool:
        """Rearm one click only after the bridge validates a new document."""
        if not self._action_performed or self._captcha is None:
            return False
        if not await self._captcha.renew_rejected_form():
            return False
        self._action_performed = False
        self._recovery_navigation = True
        return True

    def stop_diagnostics(self) -> None:
        """Stop passive observation before the finalized browser hold."""
        if self._captcha is not None:
            self._captcha.stop()
        self._document.stop()
        self._submission.stop()
        self._turnstile.stop()


class PlaywrightTransport:
    """Create a browser context; optionally restore a project/route session."""

    def __init__(
        self,
        *,
        headless: bool = True,
        timeout_ms: int = 30_000,
        launch_timeout_ms: int = 30_000,
        channel: str | None = None,
        executable_path: Path | None = None,
        state_path: Path | None = None,
        manual_timeout_seconds: float = 180,
        debug: BrowserDebugController | None = None,
        captcha_enabled: bool = False,
    ) -> None:
        self.headless = headless
        self.timeout_ms = timeout_ms
        self.launch_timeout_ms = launch_timeout_ms
        self.channel = channel
        self.executable_path = executable_path
        self.state_path = state_path
        self.manual_timeout_seconds = manual_timeout_seconds
        self.debug = debug
        self.captcha_enabled = captcha_enabled

    def for_project(
        self, root: Path, project: str, route: str | None
    ) -> PlaywrightTransport:
        """Bind cookies to one project and one route, including direct
        routes.
        """
        return PlaywrightTransport(
            headless=self.headless,
            timeout_ms=self.timeout_ms,
            launch_timeout_ms=self.launch_timeout_ms,
            channel=self.channel,
            executable_path=self.executable_path,
            state_path=session_state_path(root, project, route),
            manual_timeout_seconds=self.manual_timeout_seconds,
            debug=self.debug,
            captcha_enabled=self.captcha_enabled,
        )

    @asynccontextmanager
    async def session(
        self, *, proxy_url: str | None = None
    ) -> AsyncIterator[BrowserSession]:
        """Keep one fixed proxy until the page closes; persist state
        atomically.
        """
        proxy = browser_proxy(proxy_url)
        selection = resolve_browser(self.channel, self.executable_path)
        storage, user_agent = load_browser_state(self.state_path)
        identity = BrowserIdentity(user_agent)
        async with AsyncExitStack() as resources:
            api = await resources.enter_async_context(async_playwright())
            browser = await api.chromium.launch(
                **selection.launch_options(
                    headless=self.headless, timeout_ms=self.launch_timeout_ms
                )
            )
            resources.push_async_callback(browser.close)
            if self.headless and user_agent is None:
                # Saved provider identities take precedence. Recompute the
                # default on each launch so browser updates stay reflected.
                user_agent = await headless_user_agent(browser)
            context = await browser.new_context(
                service_workers="block" if self.captcha_enabled else "allow",
                proxy=proxy,
                storage_state=storage,
                user_agent=user_agent,
            )
            resources.push_async_callback(context.close)
            page = await context.new_page()
            page.set_default_timeout(self.timeout_ms)
            if user_agent is not None:
                actual = await page.evaluate("() => navigator.userAgent")
                if actual != user_agent:
                    raise BrowserError("Could not apply browser identity")
            session = _PlaywrightSession(
                page,
                text_limit=20_000,
                captcha_enabled=self.captcha_enabled,
                identity=identity,
                manual_timeout_seconds=0
                if self.headless
                else self.manual_timeout_seconds,
            )
            try:
                yield session
            finally:
                session.stop_diagnostics()
                try:
                    if self.state_path is not None:
                        self.state_path.parent.mkdir(
                            parents=True, exist_ok=True
                        )
                        state = await context.storage_state(indexed_db=True)
                        temporary = self.state_path.with_suffix(".tmp")
                        descriptor = os.open(
                            temporary,
                            os.O_CREAT | os.O_TRUNC | os.O_WRONLY,
                            0o600,
                        )
                        with os.fdopen(
                            descriptor, "w", encoding="utf-8"
                        ) as stream:
                            json.dump(
                                state_with_identity(
                                    state, identity.user_agent
                                ),
                                stream,
                            )
                        os.replace(temporary, self.state_path)
                finally:
                    if self.debug is not None:
                        # Finalize state before the CLI decides whether to
                        # observe the page. Keep the driver alive with it.
                        self.debug.retain(page, resources.pop_all())
