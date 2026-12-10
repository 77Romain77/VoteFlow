"""Synthetic loopback pages exercise real Chromium capture and callbacks."""

import json
from contextlib import asynccontextmanager
from dataclasses import dataclass, field, replace
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from threading import Thread
from urllib.parse import parse_qs, urlsplit

import pytest
from playwright.async_api import async_playwright

from avr.adapters.sites import priority
from avr.adapters.sites.priority import PRIORITY_ADAPTERS, PriorityAdapter
from avr.adapters.sites.top_games_navigation import VoteNavigation
from avr.browser.captcha import BrowserCaptchaBridge, CaptchaTarget
from avr.browser.playwright_client import (
    PlaywrightTransport,
    _PlaywrightSession,
)
from avr.browser.state import IDENTITY_KEY
from avr.captcha.base import CaptchaError, CaptchaSolution
from avr.domain.models import ParsedProject
from avr.engine.transport_health import (
    ObservedBrowserTransport,
    TransportHealth,
)
from tests.adapters.test_priority import context_for
from tests.helpers import site_fixture


@dataclass
class Site:
    source: str
    navigation: VoteNavigation
    challenge: bool = True
    autopost: bool = False
    posts: list[dict[str, list[str]]] = field(default_factory=list)
    expected_user_agent: str | None = None
    requests: list[tuple[str, str]] = field(default_factory=list)

    @property
    def target(self):
        return CaptchaTarget(
            self.source,
            self.navigation.submit_url,
            "form#voteForm",
            ("cf-turnstile-response", "cloudflare-token-captcha"),
        )


@pytest.fixture
def site():
    class Handler(BaseHTTPRequestHandler):
        def respond(
            self,
            body,
            *,
            redirect=None,
            content_type="text/html; charset=utf-8",
        ):
            data = body.encode()
            self.send_response(302 if redirect else 200)
            self.send_header("Content-Type", content_type)
            self.send_header("Content-Length", str(len(data)))
            if redirect:
                self.send_header("Location", redirect)
            self.end_headers()
            self.wfile.write(data)

        def do_GET(self):
            agent = self.headers.get("User-Agent", "")
            value.requests.append((self.path, agent))
            if self.path == "/provider-api.js":
                self.respond(
                    site_fixture("top-games-net", "provider-api.js"),
                    content_type="application/javascript; charset=utf-8",
                )
                return
            if self.path == urlsplit(value.navigation.success_url).path:
                self.respond(site_fixture("top-games-net", "success.html"))
                return
            challenge = value.challenge and (
                "fixture_clearance=yes" not in self.headers.get("Cookie", "")
                or (
                    value.expected_user_agent
                    and agent != value.expected_user_agent
                )
            )
            name = (
                "provider-challenge.html"
                if challenge
                else "provider-form.html"
            )
            body = site_fixture("top-games-net", name).replace(
                "https://vote.top-serveurs.net/vote/minecraft/example",
                value.navigation.submit_url,
            )
            if value.autopost:
                body = body.replace(
                    "document.querySelector('#btnSubmitVote')"
                    ".disabled = false;",
                    "document.querySelector('#btnSubmitVote')"
                    ".disabled = false;"
                    f"fetch('{value.navigation.submit_url}', "
                    "{method:'POST'}).catch(() => {});",
                )
            self.respond(body)

        def do_POST(self):
            value.requests.append(
                (self.path, self.headers.get("User-Agent", ""))
            )
            body = self.rfile.read(
                int(self.headers.get("Content-Length", "0"))
            )
            value.posts.append(parse_qs(body.decode()))
            self.respond("", redirect=value.navigation.success_url)

        def log_message(self, format, *args):
            pass

    server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
    origin = f"http://127.0.0.1:{server.server_port}"
    value = Site(
        origin + "/minecraft/vote/example",
        VoteNavigation(
            origin + "/vote/minecraft/example", origin + "/success"
        ),
    )
    thread = Thread(target=server.serve_forever, daemon=True)
    thread.start()
    try:
        yield value
    finally:
        server.shutdown()
        server.server_close()
        thread.join(timeout=5)


class Solver:
    def __init__(self, form_user_agent=None, page_user_agent=None):
        self.calls = []
        self.form_user_agent = form_user_agent
        self.page_user_agent = page_user_agent

    async def solve(self, challenge, *, proxy_url):
        assert proxy_url is None
        self.calls.append(challenge)
        identity = (
            self.page_user_agent or challenge.user_agent
            if challenge.pagedata
            else self.form_user_agent
        )
        return CaptchaSolution("synthetic-token", identity)


@asynccontextmanager
async def browser_page(site):
    async with async_playwright() as api:
        browser = await api.chromium.launch(headless=True)
        try:
            context = await browser.new_context(service_workers="block")

            async def loopback_only(route):
                if route.request.url.startswith(
                    site.source.rsplit("/minecraft", 1)[0] + "/"
                ):
                    await route.continue_()
                else:
                    await route.abort()

            # Page routes take priority; fallback reaches the bridge's context
            # gate; this handler prevents non-loopback network traffic.
            async def page_route(route):
                if urlsplit(route.request.url).hostname == "127.0.0.1":
                    await route.fallback()
                else:
                    await route.abort()

            await context.route("**/*", loopback_only)
            page = await context.new_page()
            await page.route("**/*", page_route)
            page.set_default_timeout(3000)
            yield page
        finally:
            await browser.close()


@pytest.mark.parametrize(
    "operation,form_user_agent,page_user_agent",
    [
        ("inspect", None, None),
        ("vote", None, None),
        ("vote", "Different Browser/2", None),
        ("inspect", None, "Provider Browser/2"),
        ("vote", "Different Browser/3", "Provider Browser/2"),
    ],
)
async def test_hybrid_workflow_with_real_page_callbacks(
    site, monkeypatch, operation, form_user_agent, page_user_agent
):
    class LocalAdapter(PriorityAdapter):
        def parse_url(self, url):
            return ParsedProject("minecraft/example", site.source)

    adapter = LocalAdapter(
        replace(PRIORITY_ADAPTERS[0].recipe, domains=("127.0.0.1",)),
        result_timeout=3,
    )
    monkeypatch.setattr(
        priority, "top_vote_navigation", lambda _: site.navigation
    )

    class Browser:
        @asynccontextmanager
        async def session(self, *, proxy_url=None):
            async with browser_page(site) as page:
                session = _PlaywrightSession(
                    page, text_limit=20000, captcha_enabled=True
                )
                try:
                    yield session
                finally:
                    session.stop_diagnostics()

    site.expected_user_agent = page_user_agent
    solver = Solver(form_user_agent, page_user_agent)
    context = replace(context_for(adapter, 0, Browser()), captcha=solver)
    context = replace(
        context, project=replace(context.project, source_url=site.source)
    )
    health = TransportHealth()
    if operation == "vote":
        context = replace(
            context, browser=ObservedBrowserTransport(context.browser, health)
        )
    result = await getattr(adapter, operation)(context)
    assert result.status.value == (
        "completed" if operation == "inspect" else "success"
    ), result
    assert len(solver.calls) == (1 if operation == "inspect" else 2)
    assert not health.proxy_failed
    if page_user_agent:
        assert site.requests[-1][1] == page_user_agent
        if operation == "vote":
            assert solver.calls[1].user_agent == page_user_agent
    if operation == "inspect":
        assert not site.posts
    else:
        assert site.posts == [
            {
                "playername": ["Player"],
                "cf-turnstile-response": ["synthetic-token"],
                "cloudflare-token-captcha": ["synthetic-token"],
            }
        ]


async def test_page_identity_and_clearance_survive_a_new_transport_session(
    site, tmp_path
):
    site.expected_user_agent = "Provider Browser/2"
    transport = PlaywrightTransport(captcha_enabled=True).for_project(
        tmp_path, "project", None
    )
    async with transport.session() as session:
        await session.enable_captcha(site.target, inspection=True)
        await session.navigate(site.source)
        await session.solve_captcha(
            Solver(page_user_agent=site.expected_user_agent),
            proxy_url=None,
            page_challenge=True,
        )
        await session._page.locator("form#voteForm").wait_for()
        assert (
            await session._page.evaluate("navigator.userAgent")
            == site.expected_user_agent
        )

    saved = json.loads(transport.state_path.read_text())
    assert saved[IDENTITY_KEY] == site.expected_user_agent
    assert any(
        cookie["name"] == "fixture_clearance" for cookie in saved["cookies"]
    )
    # Restore identity before the new context's first request, without solving.
    async with transport.session() as session:
        await session.navigate(site.source)
        await session._page.locator("form#voteForm").wait_for()
        assert (
            await session._page.evaluate("navigator.userAgent")
            == site.expected_user_agent
        )
    assert site.requests[-1][1] == site.expected_user_agent
    assert not site.posts


async def test_document_reload_discards_paid_solution(site):
    async with browser_page(site) as page:
        bridge = BrowserCaptchaBridge(page, site.target, inspection=True)
        await bridge.install()
        await page.goto(site.source)

        class ReloadingSolver(Solver):
            async def solve(self, challenge, *, proxy_url):
                result = await super().solve(challenge, proxy_url=proxy_url)
                await page.reload()
                return result

        solver = ReloadingSolver()
        with pytest.raises(CaptchaError) as error:
            await bridge.solve(solver, proxy_url=None, page_challenge=True)
        assert error.value.code == "captcha_stale"
        assert len(solver.calls) == 1
        assert await page.title() == "Just a moment..."
        assert not site.posts


async def test_widget_callback_cannot_submit_before_click(site):
    site.challenge = False
    site.autopost = True
    async with browser_page(site) as page:
        bridge = BrowserCaptchaBridge(page, site.target, inspection=False)
        await bridge.install()
        await page.goto(site.source)
        await page.locator("#playername").fill("Player")
        assert await page.evaluate("turnstile.getResponse(widgetId)") == ""
        solver = Solver()
        async with page.expect_event("requestfailed") as blocked:
            await bridge.solve(solver, proxy_url=None, page_challenge=False)
        assert (await blocked.value).url == site.navigation.submit_url
        assert not site.posts
        assert (
            await page.evaluate("turnstile.getResponse(widgetId)")
            == "synthetic-token"
        )
        assert (
            await page.evaluate("turnstile.getResponse('uncaptured-widget')")
            == ""
        )
        bridge.allow_submit()
        await page.locator("#btnSubmitVote").click()
        await page.wait_for_url(site.navigation.success_url)
        assert len(site.posts) == 1
        bridge.stop()


@pytest.mark.parametrize("page_challenge", [False, True])
async def test_capture_does_not_predeclare_api_before_script_load(
    site, page_challenge
):
    site.challenge = page_challenge
    async with browser_page(site) as page:
        bridge = BrowserCaptchaBridge(
            page, site.target, inspection=page_challenge
        )
        await bridge.install()
        await page.goto(site.source)
        capture = await bridge.read()
        assert await page.evaluate("fixtureApiPreexisting") is False
        assert await page.evaluate("typeof turnstile.render") == "function"
        assert capture is not None
        assert capture["page"] is page_challenge
        # Additional reads and load events must not wrap the proxy again.
        await page.evaluate(
            "window.dispatchEvent(new Event('DOMContentLoaded'))"
        )
        assert await bridge.read() == capture
        assert not site.posts
