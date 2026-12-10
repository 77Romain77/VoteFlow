"""Real Chromium tests for standard v2 and the native same-page POST."""

from contextlib import asynccontextmanager
from dataclasses import dataclass, field, replace
from http.cookies import SimpleCookie
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from threading import Thread
from time import sleep
from urllib.parse import parse_qs, urlsplit

import pytest

from avr.adapters.sites.priority import PRIORITY_ADAPTERS, PriorityAdapter
from avr.browser.captcha import BrowserCaptchaBridge, CaptchaTarget
from avr.browser.playwright_client import _PlaywrightSession
from avr.captcha.base import (
    CaptchaError,
    CaptchaSolution,
    RecaptchaV2Challenge,
)
from avr.domain.models import ParsedProject
from tests.adapters.test_priority import context_for
from tests.helpers import site_fixture
from tests.integration.test_captcha_browser import browser_page
from tools import csrf_session_probe


@dataclass
class Site:
    source: str
    confirmed: bool = True
    posts: list[dict[str, list[str]]] = field(default_factory=list)
    csrf_by_session: dict[str, str] = field(default_factory=dict)
    accepted: bool = False
    csrf_rejections: int = 0
    recovery_delay: float = 0

    @property
    def target(self):
        return CaptchaTarget(
            self.source,
            self.source,
            'form[name="form"]',
            ("g-recaptcha-response",),
            "recaptcha_v2",
        )


@pytest.fixture
def site():
    class Handler(BaseHTTPRequestHandler):
        def respond(self, body, *, redirect=False, session_id=None):
            data = body.encode()
            self.send_response(302 if redirect else 200)
            self.send_header("Content-Type", "text/html; charset=utf-8")
            self.send_header("Content-Length", str(len(data)))
            if redirect:
                self.send_header("Location", "/minecraft/123")
            if session_id:
                self.send_header(
                    "Set-Cookie",
                    f"PHPSESSID={session_id}; Path=/; HttpOnly; SameSite=Lax",
                )
            self.end_headers()
            self.wfile.write(data)

        def do_GET(self):
            if value.accepted:
                self.respond(
                    site_fixture("serveur-minecraft-com", "success.html")
                    if value.confirmed
                    else "<p>No result evidence</p>"
                )
            else:
                cookies = SimpleCookie(self.headers.get("Cookie", ""))
                session = cookies.get("PHPSESSID")
                session_id = session.value if session else ""
                if session_id not in value.csrf_by_session:
                    session_id = str(len(value.csrf_by_session) + 1)
                    value.csrf_by_session[session_id] = (
                        f"synthetic-csrf-{session_id}"
                    )
                self.respond(
                    site_fixture(
                        "serveur-minecraft-com", "provider-form.html"
                    ).replace(
                        "synthetic-csrf", value.csrf_by_session[session_id]
                    ),
                    session_id=session_id,
                )

        def do_POST(self):
            assert self.path == "/minecraft/123"
            assert (
                self.headers["Content-Type"]
                == "application/x-www-form-urlencoded"
            )
            data = self.rfile.read(int(self.headers["Content-Length"]))
            posted = parse_qs(data.decode(), keep_blank_values=True)
            value.posts.append(posted)
            if len(value.posts) == 2:
                sleep(value.recovery_delay)
            cookies = SimpleCookie(self.headers.get("Cookie", ""))
            session = cookies.get("PHPSESSID")
            csrf = (
                value.csrf_by_session.get(session.value) if session else None
            )
            if csrf is None or posted.get("form[_token]") != [csrf]:
                self.respond(
                    site_fixture("serveur-minecraft-com", "csrf-error.html")
                )
                return
            if len(value.posts) <= value.csrf_rejections:
                fresh = f"fresh-csrf-{len(value.posts)}"
                value.csrf_by_session[session.value] = fresh
                self.respond(
                    site_fixture("serveur-minecraft-com", "csrf-error.html")
                    + site_fixture(
                        "serveur-minecraft-com", "provider-form.html"
                    ).replace("synthetic-csrf", fresh)
                )
                return
            value.accepted = True
            self.respond("", redirect=True)

        def log_message(self, format, *args):
            pass

    server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
    value = Site(f"http://127.0.0.1:{server.server_port}/minecraft/123")
    thread = Thread(target=server.serve_forever, daemon=True)
    thread.start()
    try:
        yield value
    finally:
        server.shutdown()
        server.server_close()
        thread.join(timeout=5)


class Solver:
    def __init__(self, page, effect=None):
        self.page = page
        self.effect = effect
        self.calls = []

    async def solve(self, challenge, *, proxy_url):
        assert isinstance(challenge, RecaptchaV2Challenge)
        assert challenge.sitekey == "synthetic-v2-key" and proxy_url is None
        assert (
            await self.page.locator("#form_username").input_value() == "Player"
        )
        self.calls.append(challenge)
        if self.effect:
            await self.page.evaluate(self.effect)
        return CaptchaSolution("synthetic-v2-token")


@pytest.mark.parametrize(
    "enabled,rejections,posts", [(False, 1, 1), (True, 1, 2), (True, 2, 2)]
)
async def test_csrf_retry_keeps_session_and_stops_after_one_recovery(
    site, enabled, rejections, posts
):
    site.csrf_rejections = rejections
    site.recovery_delay = 1

    class LocalAdapter(PriorityAdapter):
        def parse_url(self, url):
            return ParsedProject("123", site.source)

    adapter = LocalAdapter(
        replace(PRIORITY_ADAPTERS[2].recipe, domains=("127.0.0.1",)),
        result_timeout=2,
    )
    async with browser_page(site) as page:
        session = _PlaywrightSession(
            page, text_limit=20000, captcha_enabled=True
        )

        class Browser:
            @asynccontextmanager
            async def session(self, *, proxy_url=None):
                yield session

        solver = Solver(page)
        context = replace(
            context_for(adapter, 2, Browser()),
            captcha=solver,
            retry_csrf=enabled,
        )
        context = replace(
            context, project=replace(context.project, source_url=site.source)
        )
        try:
            result = await adapter.vote(context)
        finally:
            session.stop_diagnostics()
        assert len(site.posts) == len(solver.calls) == posts
        assert len(site.csrf_by_session) == 1
        assert result.metadata["submission_attempts"] == posts
        assert result.status.value == (
            "success" if enabled and rejections == 1 else "site_error"
        )
        assert site.accepted is (enabled and rejections == 1)
        if enabled:
            assert site.posts[1]["form[_token]"] == ["fresh-csrf-1"]
        assert not await session.renew_rejected_form()


@pytest.mark.parametrize(
    "operation,confirmed,stale_csrf",
    [
        ("inspect", True, False),
        ("vote", True, False),
        ("vote", False, False),
        ("vote", True, True),
    ],
)
async def test_native_form_preserves_csrf_and_requires_confirmation(
    site, operation, confirmed, stale_csrf
):
    site.confirmed = confirmed

    class LocalAdapter(PriorityAdapter):
        def parse_url(self, url):
            return ParsedProject("123", site.source)

    adapter = LocalAdapter(
        replace(PRIORITY_ADAPTERS[2].recipe, domains=("127.0.0.1",)),
        result_timeout=1,
    )
    async with browser_page(site) as page:
        session = _PlaywrightSession(
            page, text_limit=20000, captcha_enabled=True
        )

        class Browser:
            @asynccontextmanager
            async def session(self, *, proxy_url=None):
                yield session

        solver = Solver(
            page,
            "document.querySelector('[name=\"form[_token]\"]').value "
            "= 'stale-csrf'"
            if stale_csrf
            else None,
        )
        context = replace(context_for(adapter, 2, Browser()), captcha=solver)
        context = replace(
            context, project=replace(context.project, source_url=site.source)
        )
        try:
            result = await getattr(adapter, operation)(context)
        finally:
            session.stop_diagnostics()
        if operation == "inspect":
            assert result.status.value == "completed"
            assert not site.posts and not solver.calls
            assert await page.locator("#form_username").input_value() == ""
        else:
            assert len(solver.calls) == 1
            assert site.posts == [
                {
                    "form[username]": ["Player"],
                    "form[_token]": [
                        "stale-csrf" if stale_csrf else "synthetic-csrf-1"
                    ],
                    "g-recaptcha-response": ["synthetic-v2-token"],
                }
            ]
            if stale_csrf:
                assert result.status.value == "site_error"
                assert "CSRF" in result.message
                assert not result.retryable and not site.accepted
            elif confirmed:
                assert result.status.value == "success"
                assert (
                    result.metadata["post_submit_requests"][0]["status_code"]
                    == 302
                )
            else:
                assert result.error_code == "unconfirmed_submission"


@pytest.mark.parametrize("simulate", [False, True])
async def test_csrf_probe_intercepts_native_post_without_sending(
    site, monkeypatch, simulate
):
    class LocalAdapter(PriorityAdapter):
        def parse_url(self, url):
            return ParsedProject("123", site.source)

    monkeypatch.setattr(
        csrf_session_probe,
        "ADAPTER",
        LocalAdapter(PRIORITY_ADAPTERS[2].recipe),
    )
    original = csrf_session_probe.BlockedSubmissionGate.handle

    async def loopback_only(self, route):
        if urlsplit(route.request.url).hostname == "127.0.0.1":
            await original(self, route)
        else:
            await route.abort()

    monkeypatch.setattr(
        csrf_session_probe.BlockedSubmissionGate, "handle", loopback_only
    )
    async with browser_page(site) as page:
        result = await csrf_session_probe.inspect_session(
            page.context.browser,
            site.source,
            None,
            None,
            3000,
            0,
            simulate_form_captcha=simulate,
        )
    assert not site.posts and not site.accepted
    assert result["submission_intercepted"]
    assert result["posted_csrf_matches_form"]
    assert result["request_session_matches_context"]
    assert result["origin_matches_site"] and result["referer_matches_page"]
    assert result["repeat_status_code"] == 200
    assert result["csrf_present_after_reload"]
    assert result["session_cookie_count_after_reload"] == 1
    assert result["session_unchanged_after_reload"]
    assert result["csrf_unchanged_after_reload"]
    assert result["captcha_field_count"] == 1
    assert result["captcha_field_populated"] is simulate
    if simulate:
        assert result["simulated_captcha_applied"]
        assert result["csrf_unchanged_during_wait"]
        assert result["session_unchanged_during_wait"]


@pytest.mark.parametrize(
    "effect",
    [
        "grecaptcha.reset()",
        "document.querySelector('.g-recaptcha').replaceWith(document.querySelector('.g-recaptcha').cloneNode(true))",
        "document.querySelector('form').action = '/other'",
        "document.querySelector('.g-recaptcha').dataset.sitekey = 'different'",
        "document.querySelector('textarea').value = 'natural-token'",
        "document.querySelector('iframe').src += '&fresh=1'",
        "document.querySelector('textarea').disabled = true",
    ],
)
async def test_pending_solution_cannot_overwrite_changed_widget(site, effect):
    async with browser_page(site) as page:
        bridge = BrowserCaptchaBridge(page, site.target, inspection=False)
        await bridge.install()
        await page.goto(site.source)
        await page.locator("#form_username").fill("Player")
        solver = Solver(page, effect)
        with pytest.raises(CaptchaError):
            await bridge.solve(solver, proxy_url=None, page_challenge=False)
        assert len(solver.calls) == 1 and not site.posts
        assert (
            await page.locator(
                'textarea[name="g-recaptcha-response"]'
            ).input_value()
            != "synthetic-v2-token"
        )


@pytest.mark.parametrize(
    "effect",
    [
        "document.querySelector('form').append(document.querySelector('.g-recaptcha').cloneNode(true))",
        "document.querySelector('.g-recaptcha').dataset.callback = 'finished'",
        "document.querySelector('.g-recaptcha').dataset.size = 'invisible'",
        "document.querySelector('.g-recaptcha').dataset.s = 'context'",
        "grecaptcha.enterprise = {}",
        "Object.freeze(grecaptcha)",
        "document.querySelector('iframe').src = 'https://unrelated.example/recaptcha/api2/anchor?k=synthetic-v2-key'",
        "document.querySelector('script[src]').src += '&render=explicit'",
        "document.querySelector('form').method = 'get'",
    ],
)
async def test_unsupported_contract_is_rejected_before_provider_call(
    site, effect
):
    async with browser_page(site) as page:
        bridge = BrowserCaptchaBridge(page, site.target, inspection=False)
        await bridge.install()
        await page.goto(site.source)
        await page.evaluate(effect)
        solver = Solver(page)
        with pytest.raises(CaptchaError):
            await bridge.solve(
                solver, proxy_url=None, page_challenge=False, capture_timeout=0
            )
        assert not solver.calls and not site.posts
