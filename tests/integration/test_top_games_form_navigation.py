"""A loopback server exercises document POST redirects without live traffic."""

from contextlib import asynccontextmanager
from dataclasses import dataclass, field, replace
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from threading import Thread
from urllib.parse import parse_qs, urlsplit

import httpx
import pytest
from playwright.async_api import async_playwright

from avr.adapters.sites import priority
from avr.adapters.sites.priority import PRIORITY_ADAPTERS, PriorityAdapter
from avr.adapters.sites.top_games_navigation import VoteNavigation
from avr.browser.playwright_client import _PlaywrightSession
from avr.domain.enums import VoteStatus
from avr.domain.models import ParsedProject
from avr.engine.transport_health import (
    ObservedBrowserTransport,
    TransportHealth,
)
from tests.adapters.test_priority import context_for
from tests.adapters.test_top_games_navigation import SUBMIT
from tests.helpers import site_fixture


@dataclass(frozen=True)
class _FormSite:
    source_url: str
    navigation: VoteNavigation
    confirmed: bool
    requests: list[tuple[str, str]] = field(default_factory=list)
    posts: list[tuple[str, dict[str, list[str]]]] = field(default_factory=list)


@pytest.fixture(params=[True, False], ids=["confirmed", "unconfirmed"])
def form_site(request):
    class Handler(BaseHTTPRequestHandler):
        def respond(self, status, body, *, location=None):
            data = body.encode("utf-8")
            self.send_response(status)
            self.send_header("Content-Type", "text/html; charset=utf-8")
            self.send_header("Content-Length", str(len(data)))
            if location is not None:
                self.send_header("Location", location)
            self.end_headers()
            self.wfile.write(data)

        def do_GET(self):
            site.requests.append(("GET", self.path))
            if self.path == urlsplit(site.source_url).path:
                self.respond(
                    200,
                    site_fixture(
                        "top-games-net", "document-form.html"
                    ).replace(SUBMIT, site.navigation.submit_url),
                )
            elif self.path == urlsplit(site.navigation.success_url).path:
                self.respond(
                    200,
                    site_fixture(
                        "top-games-net",
                        "success.html" if site.confirmed else "loading.html",
                    ),
                )
            else:
                self.respond(404, "Unknown fixture route")

        def do_POST(self):
            site.requests.append(("POST", self.path))
            if self.path != urlsplit(site.navigation.submit_url).path:
                self.respond(404, "Unknown fixture route")
                return
            body = self.rfile.read(int(self.headers["Content-Length"]))
            site.posts.append(
                (self.headers["Content-Type"], parse_qs(body.decode("utf-8")))
            )
            self.respond(302, "", location=site.navigation.success_url)

        def log_message(self, format, *args):
            pass

    server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
    port = server.server_port
    site = _FormSite(
        f"http://localhost:{port}/minecraft/vote/example",
        VoteNavigation(
            f"http://127.0.0.1:{port}/vote/minecraft/example",
            f"http://127.0.0.1:{port}/minecraft/vote/example/success",
        ),
        request.param,
    )
    thread = Thread(target=server.serve_forever, daemon=True)
    thread.start()
    try:
        yield site
    finally:
        server.shutdown()
        server.server_close()
        thread.join(timeout=5)


def test_loopback_server_serves_the_redirect_contract(form_site):
    """Check fixture networking separately from Chromium and adapter logic."""
    site = form_site
    with httpx.Client(trust_env=False, timeout=5) as client:
        form = client.get(site.source_url)
        assert form.status_code == 200
        assert f'action="{site.navigation.submit_url}"' in form.text
        response = client.post(
            site.navigation.submit_url, data={"playername": "Player"}
        )
        assert response.status_code == 302
        assert response.headers["location"] == site.navigation.success_url
        destination = client.get(response.headers["location"])
    assert destination.status_code == 200
    assert ("vote-success-header" in destination.text) is site.confirmed
    assert site.posts == [
        ("application/x-www-form-urlencoded", {"playername": ["Player"]})
    ]


async def test_form_post_redirect_requires_success_dom(form_site, monkeypatch):
    site = form_site

    # Use distinct loopback hosts so transport diagnostics still cross an
    # origin boundary. Only the test's URL configuration changes; real-site
    # URL derivation and rejection cases have separate adapter tests.
    class LocalAdapter(PriorityAdapter):
        def parse_url(self, url):
            assert url == site.source_url
            return ParsedProject("minecraft/example", url)

    adapter = LocalAdapter(
        replace(PRIORITY_ADAPTERS[0].recipe, domains=("localhost",)),
        result_timeout=2,
    )
    monkeypatch.setattr(
        priority, "top_vote_navigation", lambda project: site.navigation
    )
    failures = []

    class FormBrowser:
        @asynccontextmanager
        async def session(self, *, proxy_url=None):
            async with async_playwright() as api:
                browser = await api.chromium.launch(headless=True)
                try:
                    context = await browser.new_context(
                        service_workers="block"
                    )

                    async def handle(route):
                        if route.request.url in (
                            site.source_url,
                            site.navigation.submit_url,
                            site.navigation.success_url,
                        ):
                            await route.continue_()
                        else:
                            await route.abort()

                    # Playwright does not re-route every redirect hop. The
                    # server's only redirect is to its own loopback address.
                    await context.route("**/*", handle)
                    page = await context.new_page()
                    page.on(
                        "requestfailed",
                        lambda request: failures.append(
                            (request.url, request.failure)
                        ),
                    )
                    page.set_default_timeout(2000)
                    session = _PlaywrightSession(page, text_limit=20000)
                    try:
                        yield session
                    finally:
                        session.stop_diagnostics()
                finally:
                    await browser.close()

    transport = ObservedBrowserTransport(FormBrowser(), TransportHealth())
    context = context_for(PRIORITY_ADAPTERS[0], 0, transport)
    context = replace(
        context, project=replace(context.project, source_url=site.source_url)
    )
    result = await adapter.vote(context)
    assert result.status is (
        VoteStatus.SUCCESS if site.confirmed else VoteStatus.SITE_ERROR
    ), (result, site.requests, failures)
    assert result.error_code == (
        None if site.confirmed else "unconfirmed_submission"
    )
    assert not result.retryable
    assert site.posts == [
        (
            "application/x-www-form-urlencoded",
            {
                "_token": ["synthetic-csrf"],
                "playername": ["Player"],
                "cf-turnstile-response": ["synthetic-solution"],
                "cloudflare-token-captcha": ["synthetic-solution"],
            },
        )
    ]
    assert site.requests == [
        ("GET", urlsplit(site.source_url).path),
        ("POST", urlsplit(site.navigation.submit_url).path),
        ("GET", urlsplit(site.navigation.success_url).path),
    ]
    assert result.metadata["page_host"] == "127.0.0.1"
    assert result.metadata["post_submit_requests"] == [
        {
            "method": "POST",
            "resource_type": "document",
            "status_code": 302,
            "response_format": "html",
            "cloudflare_challenge": False,
            "failed": False,
        }
    ]
    assert "synthetic-" not in repr(result)
    assert "Player" not in repr(result)
