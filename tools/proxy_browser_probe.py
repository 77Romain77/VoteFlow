"""Check one saved HTTP proxy without votes, paid tasks, or state changes."""

import argparse
import asyncio
import json
import sys
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from ipaddress import ip_address
from pathlib import Path
from urllib.parse import urlsplit

from playwright.async_api import Browser, Page, async_playwright
from sqlalchemy.exc import SQLAlchemyError

from avr.adapters.sites.priority import visible_dom
from avr.browser.errors import BrowserError, browser_error_kind
from avr.browser.identity import headless_user_agent, valid_user_agent
from avr.browser.playwright_client import _PlaywrightSession, browser_proxy
from avr.browser.selection import BrowserSelection, resolve_browser
from avr.config.loader import load_settings
from avr.domain.enums import ProxyProtocol
from avr.domain.errors import AvrError, TransportError
from avr.http.httpx_client import HttpxTransport
from avr.persistence.database import (
    create_database,
    ensure_database_current,
    session_factory,
)
from avr.proxies.service import ProxyService
from tools.headless_identity_probe import ADAPTER, ReadOnlyGate

ECHO_URL = "https://api.ipify.org/"


def load_proxy(name: str, database: Path) -> str:
    """Read one enabled HTTP profile and its keyring secret without writes."""
    if not database.is_file():
        raise ValueError("Existing database required")
    engine = create_database(database)
    try:
        ensure_database_current(engine)
        with session_factory(engine)() as session:
            service = ProxyService(session)
            profile = service.get(name)
            if not profile.enabled or profile.protocol != ProxyProtocol.HTTP:
                raise ValueError("An enabled HTTP proxy is required")
            return service.url(profile.id)
    finally:
        engine.dispose()


def parse_ip(value: object) -> str:
    """Validate a bounded echo response; keep the address private."""
    if not isinstance(value, str) or not 0 < len(value) <= 128:
        raise ValueError("Invalid IP response")
    try:
        return str(ip_address(value.strip()))
    except ValueError:
        raise ValueError("Invalid IP response") from None


def compare_ips(http: list[str], browser: list[str]) -> dict[str, object]:
    """Return comparisons only, requiring two samples from each client."""
    if len(http) != 2 or len(browser) != 2:
        raise ValueError("Incomplete samples")
    return {
        "http_samples": len(http),
        "browser_samples": len(browser),
        "http_ip_stable": http[0] == http[1],
        "browser_ip_stable": browser[0] == browser[1],
        "all_samples_match": len(set(http + browser)) == 1,
    }


async def http_ip(proxy_url: str, timeout: int) -> str:
    """Sample through a new proxied HTTP connection without redirects."""
    transport = HttpxTransport(timeout / 1000, max_response_bytes=128)
    async with transport.session(proxy_url=proxy_url) as session:
        response = await session.request(
            "GET",
            ECHO_URL,
            headers={"Cache-Control": "no-cache"},
            follow_redirects=False,
        )
    if response.status_code != 200:
        raise ValueError("IP echo unavailable")
    return parse_ip(response.text)


@asynccontextmanager
async def proxy_page(
    browser: Browser, proxy_url: str, agent: str | None, timeout: int, url: str
) -> AsyncIterator[Page]:
    """Create an isolated proxied context with its read-only gate installed."""
    if urlsplit(proxy_url).scheme != "http":
        raise ValueError("HTTP proxy required")
    context = await browser.new_context(
        proxy=browser_proxy(proxy_url),
        user_agent=agent,
        service_workers="block",
        accept_downloads=False,
    )
    try:
        page = await context.new_page()
        page.set_default_timeout(timeout)
        # Routing also disables the browser HTTP cache for fresh IP samples.
        await context.route("**/*", ReadOnlyGate(page, url).handle)
        actual = await page.evaluate("() => navigator.userAgent")
        if not valid_user_agent(actual) or (agent and actual != agent):
            raise ValueError("Browser identity unavailable")
        yield page
    finally:
        await context.close()


async def browser_ip(
    browser: Browser, proxy_url: str, agent: str | None, timeout: int
) -> str:
    """Sample via a fresh browser context using the same proxy credentials."""
    async with proxy_page(
        browser, proxy_url, agent, timeout, ECHO_URL
    ) as page:
        response = await page.goto(ECHO_URL, wait_until="domcontentloaded")
        if response is None or response.status != 200:
            raise ValueError("IP echo unavailable")
        return parse_ip(
            await page.evaluate("() => document.body.innerText.slice(0, 129)")
        )


async def inspect_site(
    browser: Browser, proxy_url: str, agent: str | None, timeout: int, url: str
) -> dict[str, object]:
    """Read one site page without fills, clicks, providers or session saves."""
    async with proxy_page(browser, proxy_url, agent, timeout, url) as page:
        session = _PlaywrightSession(page, text_limit=20000)
        try:
            evidence = await session.navigate(url)
            assessment = ADAPTER.assess(evidence.html, submitted=False)
            soup = visible_dom(evidence.html)
            return {
                "page_status_code": evidence.page_status_code,
                "assessment": assessment.state,
                "verification_kind": assessment.verification_kind,
                "nickname_found": soup.select_one(ADAPTER.recipe.nickname)
                is not None,
                "submit_found": soup.select_one(ADAPTER.recipe.submit)
                is not None,
            }
        finally:
            session.stop_diagnostics()


async def probe(
    url: str,
    proxy_url: str,
    selection: BrowserSelection,
    timeout: int,
    delay: int,
) -> dict[str, object]:
    """Compare clients before/after a bounded wait, then inspect one page."""
    result: dict[str, object] = {
        "browser": selection.label,
        "headless": True,
        "proxy_selected": True,
        "wait_seconds": delay,
    }
    stage = "browser_launch"
    try:
        async with async_playwright() as api:
            browser = await api.chromium.launch(
                **selection.launch_options(headless=True, timeout_ms=timeout)
            )
            try:
                agent = await headless_user_agent(browser)
                http, chromium = [], []
                for index in range(2):
                    if index:
                        await asyncio.sleep(delay)
                    stage = f"http_ip_{index + 1}"
                    http.append(await http_ip(proxy_url, timeout))
                    stage = f"browser_ip_{index + 1}"
                    chromium.append(
                        await browser_ip(browser, proxy_url, agent, timeout)
                    )
                result.update(compare_ips(http, chromium))
                stage = "site_inspection"
                result["site"] = await inspect_site(
                    browser, proxy_url, agent, timeout, url
                )
            finally:
                await browser.close()
    except BrowserError as exc:
        result.update(stage=stage, error_code=browser_error_kind(exc))
    except TransportError:
        result.update(stage=stage, error_code="proxy_http_failed")
    except ValueError:
        result.update(stage=stage, error_code="probe_invalid_response")
    return result


def main() -> int:
    """Use a saved named proxy; leave route assignments and history intact."""
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("proxy", help="Existing HTTP proxy name or UUID")
    parser.add_argument("url", help="The serveur-minecraft.com numeric page")
    parser.add_argument("--channel", help="Browser channel, e.g. brave")
    parser.add_argument("--wait-seconds", type=int, default=50)
    args = parser.parse_args()
    if not 0 <= args.wait_seconds <= 60:
        parser.error("--wait-seconds must be between 0 and 60")
    try:
        url = ADAPTER.parse_url(args.url).canonical_url
        settings = load_settings()
        selection = resolve_browser(
            args.channel
            if args.channel is not None
            else settings.browser_channel,
            settings.browser_executable_path,
        )
        proxy_url = load_proxy(args.proxy, settings.database_path)
        print(
            "Comparing proxy egress across HTTPX and Chromium; "
            "IP values stay private. Read-only site inspection follows.",
            file=sys.stderr,
        )
        result = asyncio.run(
            probe(
                url,
                proxy_url,
                selection,
                max(1, int(settings.browser_timeout_seconds * 1000)),
                args.wait_seconds,
            )
        )
    except AvrError, ValueError, OSError, SQLAlchemyError, RuntimeError:
        result = {"error_code": "probe_configuration"}
    print(json.dumps(result))
    return int("error_code" in result)


if __name__ == "__main__":
    raise SystemExit(main())
