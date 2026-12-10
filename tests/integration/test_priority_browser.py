"""Real Chromium exercises all priority workflows without external traffic."""

import json
from contextlib import asynccontextmanager

import pytest
from playwright.async_api import async_playwright

from avr.adapters.sites.priority import PRIORITY_ADAPTERS
from avr.browser.playwright_client import _PlaywrightSession
from avr.domain.enums import VoteStatus
from tests.adapters.test_priority import URLS, context_for
from tests.helpers import site_fixture


class RoutedBrowser:
    """Serve every browser request from fixtures, never the live internet."""

    def __init__(self, adapter):
        self.adapter = adapter

    @asynccontextmanager
    async def session(self, *, proxy_url=None):
        async with async_playwright() as api:
            browser = await api.chromium.launch(headless=True)
            try:
                context = await browser.new_context()
                initial = site_fixture(
                    self.adapter.metadata.identifier, "form.html"
                )
                success = site_fixture(
                    self.adapter.metadata.identifier, "success.html"
                )
                selector = json.dumps(self.adapter.recipe.submit)
                body = (
                    initial
                    + f"""<script>
                document.querySelector({selector}).onclick = event => {{
                    event.preventDefault();
                    setTimeout(() => {{
                        document.body.innerHTML = {json.dumps(success)};
                    }}, 100);
                }};
                </script>"""
                )

                async def handle(route):
                    await route.fulfill(
                        status=200, content_type="text/html", body=body
                    )

                await context.route("**/*", handle)
                page = await context.new_page()
                page.set_default_timeout(2000)
                yield _PlaywrightSession(page, text_limit=20000)
            finally:
                await browser.close()


@pytest.mark.parametrize("index,adapter", list(enumerate(PRIORITY_ADAPTERS)))
async def test_priority_ajax_submission(index, adapter):
    result = await adapter.vote(
        context_for(adapter, index, RoutedBrowser(adapter))
    )
    assert result.status is VoteStatus.SUCCESS, result.message
    assert URLS[index].startswith("https://")


async def test_real_snapshot_preserves_challenge_title_for_assessment():
    html = site_fixture("serveur-prive-net", "challenge.html")
    async with async_playwright() as api:
        browser = await api.chromium.launch(headless=True)
        try:
            page = await browser.new_page()
            await page.route("**/*", lambda route: route.abort())
            await page.set_content(html)
            evidence = await _PlaywrightSession(
                page, text_limit=20000
            ).snapshot()
            assert not evidence.action_performed
            for adapter in PRIORITY_ADAPTERS:
                assert (
                    adapter.assess(evidence.html, submitted=False).state
                    == "manual"
                )
        finally:
            await browser.close()


async def test_real_snapshot_preserves_access_block_evidence():
    html = site_fixture("serveur-minecraft-com", "access-blocked.html")
    async with async_playwright() as api:
        browser = await api.chromium.launch(headless=True)
        try:
            page = await browser.new_page()
            await page.route(
                "**/*",
                lambda route: route.fulfill(
                    status=403,
                    content_type="text/html",
                    headers={"cf-ray": "0123456789abcdef-CDG"},
                    body=html,
                ),
            )
            session = _PlaywrightSession(page, text_limit=20000)
            try:
                evidence = await session.navigate(URLS[2])
            finally:
                session.stop_diagnostics()
            assert not evidence.action_performed
            assert evidence.page_status_code == 403
            assert evidence.cloudflare_ray_id == "0123456789abcdef-CDG"
            for adapter in PRIORITY_ADAPTERS:
                assessment = adapter.assess(evidence.html, submitted=False)
                assert assessment.state == "blocked"
                assert assessment.error_kind == "access_blocked"
        finally:
            await browser.close()


async def test_ajax_challenge_response_retains_internal_error_uncertainty():
    """Exercise real request/response events using intercepted traffic only."""
    adapter = PRIORITY_ADAPTERS[1]
    error = site_fixture("serveur-prive-net", "internal-error.html")

    class ChallengeBrowser:
        @asynccontextmanager
        async def session(self, *, proxy_url=None):
            async with async_playwright() as api:
                browser = await api.chromium.launch(headless=True)
                try:
                    context = await browser.new_context()

                    async def handle(route):
                        if route.request.method == "POST":
                            await route.fulfill(
                                status=403,
                                headers={"cf-mitigated": "challenge"},
                                content_type="text/html",
                                body="<title>Just a moment...</title>",
                            )
                        else:
                            await route.fulfill(
                                content_type="text/html",
                                body=site_fixture(
                                    "serveur-prive-net", "form.html"
                                )
                                + f"""<script>
                document.querySelector('#voteBtn').onclick = async e => {{
                    e.preventDefault();
                    await fetch('/vote?token=private', {{
                        method: 'POST', body: 'private'
                    }});
                    document.body.innerHTML = {json.dumps(error)};
                }};
                </script>""",
                            )

                    await context.route("**/*", handle)
                    page = await context.new_page()
                    yield _PlaywrightSession(page, text_limit=20000)
                finally:
                    await browser.close()

    result = await adapter.vote(context_for(adapter, 1, ChallengeBrowser()))
    assert result.error_code == "unconfirmed_submission"
    assert result.metadata["post_submit_requests"] == [
        {
            "method": "POST",
            "resource_type": "fetch",
            "status_code": 403,
            "response_format": "html",
            "cloudflare_challenge": True,
            "failed": False,
        }
    ]
    assert "private" not in repr(result)


@pytest.mark.parametrize("cross_origin", [False, True])
async def test_turnstile_codes_are_captured_before_any_submission(
    cross_origin,
):
    """Use synthetic scripts and intercepted requests, never real widgets."""
    adapter = PRIORITY_ADAPTERS[0]
    script_url = (
        "https://challenges.cloudflare.com/turnstile/v0/api.js?private=secret"
        if cross_origin
        else "/turnstile-errors.js?private=secret"
    )
    page_errors = []

    class VerificationBrowser:
        @asynccontextmanager
        async def session(self, *, proxy_url=None):
            async with async_playwright() as api:
                browser = await api.chromium.launch(headless=True)
                try:
                    context = await browser.new_context()

                    async def handle(route):
                        if route.request.resource_type == "script":
                            await route.fulfill(
                                content_type="application/javascript",
                                headers={"Access-Control-Allow-Origin": "*"},
                                body="""
                                console.warn(
                                    '[Cloudflare Turnstile] Error: 600010.'
                                );
                                const error = new Error(
                                    '[Cloudflare Turnstile] Error: 110600.'
                                );
                                error.name = 'TurnstileError';
                                throw error;
                                """,
                            )
                        else:
                            await route.fulfill(
                                content_type="text/html",
                                body=site_fixture(
                                    "top-games-net", "manual.html"
                                )
                                # Cross-origin classic scripts need CORS to
                                # expose complete exception details.
                                + '<script crossorigin="anonymous" '
                                + f'src="{script_url}"></script>',
                            )

                    await context.route("**/*", handle)
                    page = await context.new_page()
                    page.on(
                        "pageerror",
                        lambda error: page_errors.append(
                            (error.name, error.message)
                        ),
                    )
                    session = _PlaywrightSession(page, text_limit=20000)
                    try:
                        yield session
                    finally:
                        session.stop_diagnostics()
                finally:
                    await browser.close()

    result = await adapter.vote(context_for(adapter, 0, VerificationBrowser()))
    assert result.status is VoteStatus.MANUAL_ACTION_REQUIRED, result.message
    assert page_errors == [
        ("TurnstileError", "[Cloudflare Turnstile] Error: 110600.")
    ]
    # Only the Cloudflare origin qualifies for console warning capture;
    # named exceptions use their narrowly matched name and message.
    assert result.metadata["turnstile_error_codes"] == (
        ["600010", "110600"] if cross_origin else ["110600"]
    )
    assert not result.metadata["turnstile_errors_truncated"]
    assert not result.metadata["submission_attempted"]
    assert result.metadata["post_submit_requests"] == []
    assert "secret" not in repr(result)
