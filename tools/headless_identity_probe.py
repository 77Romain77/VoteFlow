"""Compare isolated, read-only headless sessions without provider tasks."""

import argparse
import asyncio
import json
from urllib.parse import urldefrag

from playwright.async_api import (
    Browser,
    Page,
    Playwright,
    Route,
    async_playwright,
)

from avr.adapters.sites.priority import PRIORITY_ADAPTERS, visible_dom
from avr.browser.captcha import challenge_request
from avr.browser.errors import BrowserError, browser_error_kind
from avr.browser.identity import valid_user_agent
from avr.browser.playwright_client import _PlaywrightSession
from avr.browser.selection import BrowserSelection, resolve_browser
from avr.config.loader import load_settings

ADAPTER = next(
    item
    for item in PRIORITY_ADAPTERS
    if item.metadata.identifier == "serveur-minecraft-com"
)


class ReadOnlyGate:
    """Allow page resources and verification traffic, never a form POST."""

    def __init__(self, page: Page, source: str) -> None:
        self.page = page
        self.source = source
        self.request_user_agent: str | None = None

    async def handle(self, route: Route) -> None:
        """Keep main-frame navigation on the selected numeric page."""
        request = route.request
        if (
            request.is_navigation_request()
            and request.frame == self.page.main_frame
        ):
            if (
                request.method != "GET"
                or urldefrag(request.url)[0] != self.source
            ):
                await route.abort()
                return
            self.request_user_agent = request.headers.get("user-agent")
        if request.method in ("GET", "HEAD", "OPTIONS") or challenge_request(
            request.url, self.source, recaptcha=True
        ):
            await route.continue_()
        else:
            await route.abort()


async def visible_identity(
    api: Playwright, selection: BrowserSelection, timeout: int
) -> tuple[str, str]:
    """Read the visible browser's UA on an offline about:blank page."""
    browser = await api.chromium.launch(
        **selection.launch_options(headless=False, timeout_ms=timeout)
    )
    try:
        context = await browser.new_context(service_workers="block")
        try:
            await context.route("**/*", lambda route: route.abort())
            page = await context.new_page()
            agent = await page.evaluate("() => navigator.userAgent")
            if not valid_user_agent(agent) or "HeadlessChrome" in agent:
                raise ValueError("Could not sample a visible browser identity")
            return agent, browser.version
        finally:
            await context.close()
    finally:
        await browser.close()


async def inspect_case(
    browser: Browser, url: str, user_agent: str | None, timeout: int
) -> dict[str, object]:
    """Navigate once in a new context without fills, clicks or stored state."""
    context = await browser.new_context(
        service_workers="block", user_agent=user_agent, accept_downloads=False
    )
    try:
        page = await context.new_page()
        page.set_default_timeout(timeout)
        actual_agent = await page.evaluate("() => navigator.userAgent")
        if not valid_user_agent(actual_agent) or (
            user_agent is not None and actual_agent != user_agent
        ):
            raise ValueError("Could not verify the requested browser identity")
        gate = ReadOnlyGate(page, url)
        await context.route("**/*", gate.handle)
        session = _PlaywrightSession(page, text_limit=20000)
        try:
            evidence = await session.navigate(url)
            assessment = ADAPTER.assess(evidence.html, submitted=False)
            soup = visible_dom(evidence.html)
            return {
                "headless": True,
                "page_status_code": evidence.page_status_code,
                "assessment": assessment.state,
                "verification_kind": assessment.verification_kind,
                "nickname_found": soup.select_one(ADAPTER.recipe.nickname)
                is not None,
                "submit_found": soup.select_one(ADAPTER.recipe.submit)
                is not None,
                "user_agent_has_headless": "HeadlessChrome" in actual_agent,
                "request_user_agent_matches_browser": (
                    gate.request_user_agent == actual_agent
                    if gate.request_user_agent is not None
                    else None
                ),
            }
        finally:
            session.stop_diagnostics()
    finally:
        await context.close()


async def compare(
    url: str, selection: BrowserSelection, timeout: int
) -> dict[str, object]:
    """Run an A/B/A comparison using one binary and fresh headless contexts."""
    url = ADAPTER.parse_url(url).canonical_url
    async with async_playwright() as api:
        agent, version = await visible_identity(api, selection, timeout)
        browser = await api.chromium.launch(
            **selection.launch_options(headless=True, timeout_ms=timeout)
        )
        try:
            if browser.version != version:
                raise ValueError("Browser changed during comparison")
            cases = []
            for label, override in (
                ("headless_default", None),
                ("headless_visible_user_agent", agent),
                ("headless_default_repeat", None),
            ):
                try:
                    result = await inspect_case(
                        browser, url, override, timeout
                    )
                except BrowserError as exc:
                    result = {"error_code": browser_error_kind(exc)}
                cases.append({"case": label, **result})
            return {
                "browser": selection.label,
                "browser_version": version,
                "direct": True,
                "comparisons": cases,
            }
        finally:
            await browser.close()


def main() -> int:
    """Run only with an explicit direct route and supported project URL."""
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "url", help="The serveur-minecraft.com numeric page URL"
    )
    parser.add_argument("--channel", help="Browser channel, e.g. brave")
    parser.add_argument(
        "--direct",
        action="store_true",
        required=True,
        help="Use a direct route without reading project routes",
    )
    args = parser.parse_args()
    try:
        # Validate before opening a browser.
        # No database, session or keyring is read.
        url = ADAPTER.parse_url(args.url).canonical_url
        settings = load_settings()
        selection = resolve_browser(
            args.channel
            if args.channel is not None
            else settings.browser_channel,
            settings.browser_executable_path,
        )
        result = asyncio.run(
            compare(
                url,
                selection,
                max(1, int(settings.browser_timeout_seconds * 1000)),
            )
        )
    except BrowserError as exc:
        print(json.dumps({"error_code": browser_error_kind(exc)}))
        return 1
    except ValueError, OSError:
        print(json.dumps({"error_code": "probe_configuration"}))
        return 1
    print(json.dumps(result))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
