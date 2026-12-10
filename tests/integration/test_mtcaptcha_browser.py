"""Real Chromium with synthetic MTCaptcha and the site's FormData contract."""

import json
from contextlib import asynccontextmanager
from dataclasses import dataclass, field, replace
from email import policy
from email.parser import BytesParser
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from threading import Thread

import pytest

from avr.adapters.sites.priority import PRIORITY_ADAPTERS, PriorityAdapter
from avr.browser.captcha import BrowserCaptchaBridge, CaptchaTarget
from avr.browser.playwright_client import _PlaywrightSession
from avr.captcha.base import CaptchaError, CaptchaSolution, MtCaptchaChallenge
from avr.domain.models import ParsedProject
from tests.adapters.test_priority import context_for
from tests.helpers import site_fixture
from tests.integration.test_captcha_browser import browser_page


@dataclass
class Site:
    source: str
    success: bool = True
    posts: list[dict[str, str]] = field(default_factory=list)

    @property
    def target(self):
        return CaptchaTarget(
            self.source,
            self.source + "/form/ajax",
            "form#voteForm",
            ("mtcaptcha-verifiedtoken",),
            "mtcaptcha",
        )


@pytest.fixture
def site():
    class Handler(BaseHTTPRequestHandler):
        def respond(self, body, content_type):
            data = body.encode()
            self.send_response(200)
            self.send_header("Content-Type", content_type)
            self.send_header("Content-Length", str(len(data)))
            self.end_headers()
            self.wfile.write(data)

        def do_GET(self):
            self.respond(
                site_fixture("serveur-prive-net", "provider-form.html"),
                "text/html; charset=utf-8",
            )

        def do_POST(self):
            assert self.path == "/minecraft/example/vote/form/ajax"
            data = self.rfile.read(int(self.headers["Content-Length"]))
            message = BytesParser(policy=policy.default).parsebytes(
                (
                    "Content-Type: "
                    + self.headers["Content-Type"]
                    + "\r\nMIME-Version: 1.0\r\n\r\n"
                ).encode()
                + data
            )
            value.posts.append(
                {
                    part.get_param(
                        "name", header="content-disposition"
                    ): part.get_payload(decode=True).decode()
                    for part in message.iter_parts()
                }
            )
            self.respond(
                json.dumps(
                    {
                        "success": value.success,
                        "data": "Merci pour votre vote"
                        if value.success
                        else "Une erreur interne est survenue",
                    }
                ),
                "application/json",
            )

        def log_message(self, format, *args):
            pass

    server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
    value = Site(
        f"http://127.0.0.1:{server.server_port}/minecraft/example/vote"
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
    def __init__(self, page, effect=None):
        self.page = page
        self.effect = effect
        self.calls = []

    async def solve(self, challenge, *, proxy_url):
        assert isinstance(challenge, MtCaptchaChallenge)
        assert proxy_url is None
        assert await self.page.locator("#username").input_value() == "Player"
        self.calls.append(challenge)
        if self.effect:
            await self.page.evaluate(self.effect)
        return CaptchaSolution("synthetic-mt-token")


@pytest.mark.parametrize(
    "operation,success",
    [
        ("inspect", True),
        ("vote", True),
        ("vote", False),
    ],
)
async def test_formdata_workflow_keeps_csrf_and_requires_confirmation(
    site, operation, success
):
    site.success = success

    class LocalAdapter(PriorityAdapter):
        def parse_url(self, url):
            return ParsedProject("minecraft/example", site.source)

    adapter = LocalAdapter(
        replace(PRIORITY_ADAPTERS[1].recipe, domains=("127.0.0.1",)),
        result_timeout=3,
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
        context = replace(context_for(adapter, 1, Browser()), captcha=solver)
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
            assert await page.locator("#username").input_value() == ""
        else:
            # The effective vendor config has a default callback even when
            # the site's declaration has no callback of its own.
            assert (
                await page.evaluate(
                    "typeof mtcaptcha.getConfiguration()['verified-callback']"
                )
                == "function"
            )
            assert await page.evaluate(
                "mtcaptchaConfig['verified-callback'] === undefined"
            )
            assert len(solver.calls) == 1
            assert site.posts == [
                {
                    "_token": "synthetic-csrf",
                    "username": "Player",
                    "mtcaptcha-verifiedtoken": "synthetic-mt-token",
                }
            ]
            if success:
                assert result.status.value == "success"
                assert (
                    result.metadata["post_submit_requests"][0]["status_code"]
                    == 200
                )
            else:
                assert result.error_code == "unconfirmed_submission"


@pytest.mark.parametrize(
    "effect",
    [
        "mtcaptcha.resetUI()",
        "document.querySelector('.mtcaptcha').replaceWith(document.createElement('div'))",
        "document.querySelector('#voteForm').action = '/other'",
        "mtcaptchaConfig.sitekey = 'changed-sitekey'",
        "mtcaptchaConfig['verified-callback'] = () => {}",
        "delete window.mtcaptchaConfig",
        "document.querySelector('[name=mtcaptcha-verifiedtoken]')"
        ".value = 'natural-token'",
    ],
)
async def test_pending_solution_is_discarded_when_widget_changes(site, effect):
    async with browser_page(site) as page:
        bridge = BrowserCaptchaBridge(page, site.target, inspection=False)
        await bridge.install()
        await page.goto(site.source)
        await page.locator("#username").fill("Player")
        solver = Solver(page, effect)
        with pytest.raises(CaptchaError):
            await bridge.solve(solver, proxy_url=None, page_challenge=False)
        assert len(solver.calls) == 1 and not site.posts
        token_field = page.locator('[name="mtcaptcha-verifiedtoken"]')
        assert not await token_field.count() or (
            await token_field.input_value() != "synthetic-mt-token"
        )


@pytest.mark.parametrize(
    "effect",
    [
        "document.querySelector('#voteForm').append(document.querySelector('.mtcaptcha').cloneNode())",
        "mtcaptchaConfig['verified-callback'] = () => {}",
        "mtcaptchaConfig['verified-callback'] = 'onVerified'",
        "delete window.mtcaptchaConfig",
        "window.mtcaptchaConfig = []",
        "mtcaptcha.getConfiguration = () => ({sitekey: 'different-key'})",
        "Object.freeze(mtcaptcha)",
    ],
)
async def test_unrecognized_widget_contract_stops_before_billing(site, effect):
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
