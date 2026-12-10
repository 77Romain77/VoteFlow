"""Synthetic HTTP form, cookie, destination and billing boundaries."""

from contextlib import asynccontextmanager
from dataclasses import asdict, replace
from urllib.parse import parse_qs

import httpx
import pytest
from bs4 import BeautifulSoup

from avr.adapters.registry import AdapterRegistry
from avr.adapters.sites.top_games_form import FormUnavailable, parse_vote_form
from avr.adapters.sites.top_games_http import TopGamesHttpAdapter
from avr.adapters.sites.top_games_navigation import top_vote_navigation
from avr.captcha.base import CaptchaError, CaptchaSolution
from avr.domain.enums import (
    InspectionStatus,
    ProjectExecutionState,
    VoteStatus,
)
from avr.domain.errors import ProxyTransportError
from avr.engine.transport_health import ObservedHttpTransport, TransportHealth
from avr.engine.voting import VotingEngine
from avr.http.httpx_client import HttpxTransport
from avr.persistence.executions import ExecutionRepository
from avr.persistence.repositories import ProjectRepository
from tests.adapters.test_priority import context_for
from tests.helpers import site_fixture

PAGE = "https://top-serveurs.net/minecraft/vote/example"
POST = "https://vote.top-serveurs.net/vote/minecraft/example"
SUCCESS = "https://vote.top-serveurs.net/minecraft/vote/example/success"
ADAPTER = TopGamesHttpAdapter()
NAVIGATION = top_vote_navigation(ADAPTER.parse_url(PAGE))


def form_html():
    return site_fixture("top-games-net", "http-form.html")


class Solver:
    def __init__(self, error=None):
        self.calls = []
        self.error = error

    async def solve(self, challenge, *, proxy_url):
        self.calls.append((challenge, proxy_url))
        if self.error:
            raise self.error
        return CaptchaSolution("synthetic-solution")


class Site:
    def __init__(
        self, *, form=None, post_status=302, location=SUCCESS, result=None
    ):
        self.form = form if form is not None else form_html()
        self.post_status = post_status
        self.location = location
        self.result = (
            result
            if result is not None
            else site_fixture("top-games-net", "success.html")
        )
        self.calls = []
        self.routes = []
        self.sessions = 0
        self.transport = HttpxTransport(
            transport=httpx.MockTransport(self.handle)
        )

    def handle(self, request):
        self.calls.append(request)
        url = str(request.url)
        if request.method == "GET" and url == PAGE:
            assert "Cookie" not in request.headers
            return httpx.Response(
                200,
                text=self.form,
                headers={
                    "Set-Cookie": (
                        "session=synthetic-cookie; "
                        "Domain=top-serveurs.net; Path=/; Secure"
                    )
                },
            )
        if request.method == "POST" and url == POST:
            assert request.headers["Cookie"] == "session=synthetic-cookie"
            assert request.headers["Origin"] == "https://top-serveurs.net"
            assert request.headers["Referer"] == PAGE
            assert (
                request.headers["Content-Type"]
                == "application/x-www-form-urlencoded"
            )
            assert parse_qs(request.content.decode()) == {
                "_token": ["synthetic-csrf"],
                "playername": ["Player"],
                "cf-turnstile-response": ["synthetic-solution"],
                "cloudflare-token-captcha": ["synthetic-solution"],
            }
            return httpx.Response(
                self.post_status,
                text=self.result if self.post_status == 200 else "",
                headers={"Location": self.location},
            )
        if request.method == "GET" and url == SUCCESS:
            assert request.headers["Cookie"] == "session=synthetic-cookie"
            return httpx.Response(200, text=self.result)
        raise AssertionError("Unexpected external request")

    @asynccontextmanager
    async def session(self, *, proxy_url=None):
        self.routes.append(proxy_url)
        self.sessions += 1
        # The spy verifies the chosen route; MockTransport is always local.
        async with self.transport.session() as session:
            yield session


def context(site, solver=None, *, proxy=None):
    base = context_for(ADAPTER, 0, object())
    return replace(
        base,
        project=replace(
            base.project,
            source_url=PAGE,
            external_id="minecraft/example",
            nickname="Player",
        ),
        http=site,
        browser=None,
        captcha=solver,
        proxy_url=proxy,
    )


@pytest.mark.parametrize("status", [200, 302, 303])
async def test_cookie_preserving_single_submission_and_explicit_evidence(
    status,
):
    site, solver = Site(post_status=status), Solver()
    health = TransportHealth()
    result = await ADAPTER.vote(
        context(
            ObservedHttpTransport(site, health),
            solver,
            proxy="http://proxy.example:8080",
        )
    )
    assert result.status is VoteStatus.SUCCESS
    assert site.sessions == 1
    assert site.routes == ["http://proxy.example:8080"]
    assert len(solver.calls) == 1
    assert solver.calls[0][1] == site.routes[0]
    assert [r.method for r in site.calls] == (
        ["GET", "POST"] if status == 200 else ["GET", "POST", "GET"]
    )
    assert "synthetic" not in str(asdict(result))
    assert not health.proxy_failed


async def test_cookies_are_not_reused_across_executions():
    site, solver = Site(), Solver()
    for _ in range(2):
        assert (
            await ADAPTER.vote(context(site, solver))
        ).status is VoteStatus.SUCCESS
    assert site.sessions == 2
    assert len(solver.calls) == 2


async def test_inspection_never_calls_solver_or_submits():
    site, solver = Site(), Solver()
    result = await ADAPTER.inspect(context(site, solver))
    assert result.status is InspectionStatus.COMPLETED
    assert [r.method for r in site.calls] == ["GET"]
    assert solver.calls == []
    assert "synthetic" not in str(asdict(result))


@pytest.mark.parametrize(
    "status,location",
    [
        (302, "https://other.example/steal"),
        (302, SUCCESS + "?token=private"),
        (302, SUCCESS + "/"),
        (302, ""),
        (302, SUCCESS.replace("example", "other")),
        (307, SUCCESS),
        (308, SUCCESS),
        (500, SUCCESS),
    ],
)
async def test_unapproved_redirects_never_forward_tokens(status, location):
    site, solver = Site(post_status=status, location=location), Solver()
    result = await ADAPTER.vote(context(site, solver))
    assert result.error_code == "unconfirmed_submission"
    assert [r.method for r in site.calls] == ["GET", "POST"]
    assert not result.retryable
    assert "private" not in str(asdict(result))


@pytest.mark.parametrize(
    "result",
    [
        "<h1>Loaded</h1>",
        "<title>Just a moment...</title>",
        '<div class="alert-danger">private details</div>',
    ],
)
async def test_redirect_or_http_200_alone_is_not_success(result):
    site = Site(result=result)
    result = await ADAPTER.vote(context(site, Solver()))
    assert result.error_code == "unconfirmed_submission"
    assert "private" not in str(asdict(result))


@pytest.mark.parametrize(
    "html",
    [
        "<title>Just a moment...</title>",
        "<script>window._cf_chl_opt={};</script>",
        "<form></form>",
        '<div class="cf-turnstile" data-sitekey="key"></div>',
    ],
)
async def test_unrecognized_or_waf_page_never_spends(html):
    site, solver = Site(form=html), Solver()
    result = await ADAPTER.vote(context(site, solver))
    assert result.status is VoteStatus.MANUAL_ACTION_REQUIRED
    assert not solver.calls
    assert len(site.calls) == 1
    inspection = await ADAPTER.inspect(context(site, solver))
    assert inspection.status in (
        InspectionStatus.MANUAL_ACTION_REQUIRED,
        InspectionStatus.SITE_CHANGED,
    )


async def test_previous_success_is_cooldown_without_solver():
    site, solver = (
        Site(form=site_fixture("top-games-net", "success.html")),
        Solver(),
    )
    result = await ADAPTER.vote(context(site, solver))
    assert result.status is VoteStatus.NOT_DUE
    assert result.next_eligible_at is not None
    assert not solver.calls
    assert (
        await ADAPTER.inspect(context(site))
    ).status is InspectionStatus.NOT_DUE


async def test_provider_error_does_not_penalize_target_proxy_or_submit():
    site = Site()
    solver = Solver(CaptchaError("captcha_rejected", "Provider unavailable"))
    health = TransportHealth()
    result = await ADAPTER.vote(
        context(ObservedHttpTransport(site, health), solver)
    )
    assert result.error_code == "captcha_rejected"
    assert result.status is VoteStatus.MANUAL_ACTION_REQUIRED
    assert not result.retryable
    assert len(site.calls) == 1
    assert not health.proxy_failed


@pytest.mark.parametrize("stage", ["GET", "POST"])
async def test_transport_failure_before_or_after_post(stage):
    site = Site()

    def handler(request):
        if request.method == stage:
            raise ProxyTransportError("private diagnostic")
        return site.handle(request)

    site.transport = HttpxTransport(transport=httpx.MockTransport(handler))
    health = TransportHealth()
    result = await ADAPTER.vote(
        context(ObservedHttpTransport(site, health), Solver())
    )
    assert health.proxy_failed
    assert result.error_code == (
        "unconfirmed_submission" if stage == "POST" else None
    )
    assert not result.retryable
    assert "private diagnostic" not in str(asdict(result))


@pytest.mark.parametrize(
    "mutate",
    [
        lambda h: h.replace('method="POST"', 'method="GET"'),
        lambda h: h.replace(POST, "https://other.example/vote"),
        lambda h: h.replace('value="synthetic-csrf"', 'value=""'),
        lambda h: h.replace(
            '<input id="playername"',
            (
                '<input name="_token" type="hidden" value="duplicate">'
                '<input id="playername"'
            ),
        ),
        lambda h: h.replace("synthetic-sitekey", "invalid key"),
        lambda h: h.replace(
            '<div class="cf-turnstile"',
            (
                '<div class="cf-turnstile" data-sitekey="second"></div>'
                '<div class="cf-turnstile"'
            ),
        ),
        lambda h: h.replace(
            "<body>", '<body><base href="https://other.example">'
        ),
        lambda h: h.replace(
            '<form id="voteForm"',
            '<form id="voteForm" enctype="multipart/form-data"',
        ),
    ],
)
def test_ambiguous_or_changed_form_is_rejected(mutate):
    with pytest.raises(FormUnavailable):
        parse_vote_form(mutate(form_html()), PAGE, NAVIGATION)


def test_form_scoped_csrf_and_literal_javascript_config():
    soup = BeautifulSoup(form_html(), "html.parser")
    soup.select_one(".cf-turnstile").decompose()
    html = str(soup) + (
        "<script>turnstile.render('#widget', {sitekey: 'static-key', "
        "action: 'vote', cData: 'static-data'});</script>"
    )
    form = parse_vote_form(html, PAGE, NAVIGATION)
    assert form.csrf == "synthetic-csrf"
    assert form.challenge.sitekey == "static-key"
    assert form.challenge.data == "static-data"
    assert "synthetic-csrf" not in repr(form)
    for changed in [
        html.replace("'static-key'", "dynamicKey"),
        html.replace("'static-data'", "dynamicData"),
        html.replace("cData:", "chlPageData:"),
        html.replace("'static-key'", "'static-key' + suffix"),
        html.replace("action:", "sitekey: dynamicKey, action:"),
    ]:
        with pytest.raises(FormUnavailable):
            parse_vote_form(changed, PAGE, NAVIGATION)


@pytest.mark.parametrize("missing", ["http", "captcha", "nickname"])
async def test_missing_dependencies_do_not_contact_site(missing):
    site = Site()
    ctx = context(site, Solver())
    ctx = (
        replace(ctx, project=replace(ctx.project, nickname=None))
        if missing == "nickname"
        else replace(ctx, **{missing: None})
    )
    result = await ADAPTER.vote(ctx)
    assert result.status is VoteStatus.CONFIGURATION_ERROR
    assert not site.calls


async def test_unsupported_alias_cannot_enter_http_path():
    ctx = context(Site(), Solver())
    ctx = replace(
        ctx,
        project=replace(
            ctx.project,
            source_url=PAGE.replace("top-serveurs.net", "top-games.net"),
        ),
    )
    assert (await ADAPTER.vote(ctx)).status is VoteStatus.CONFIGURATION_ERROR
    assert (await ADAPTER.inspect(ctx)).status is InspectionStatus.UNSUPPORTED


async def test_uncertain_post_blocks_engine_replay_even_with_force(session):
    repo = ProjectRepository(session)
    project = repo.add(
        "top-games-net", ADAPTER.parse_url(PAGE), nickname="Player"
    )
    site, solver = Site(result="<p>unknown</p>"), Solver()
    engine = VotingEngine(
        AdapterRegistry([ADAPTER]), repo, http=site, captcha=solver
    )
    result = await engine.execute(project)
    assert result.error_code == "unconfirmed_submission"
    assert ExecutionRepository(session).unfinished(project.id) is not None
    assert (
        repo.get(project.id).execution_state
        == ProjectExecutionState.RECOVERY_REQUIRED
    )
    assert (
        await engine.execute(project, force=True)
    ).error_code == "recovery_required"
    assert len(solver.calls) == 1


async def test_provider_failure_pauses_scheduler_and_closes_journal(session):
    repo = ProjectRepository(session)
    project = repo.add(
        "top-games-net", ADAPTER.parse_url(PAGE), nickname="Player"
    )
    solver = Solver(CaptchaError("captcha_timeout", "Task deadline reached"))
    engine = VotingEngine(
        AdapterRegistry([ADAPTER]), repo, http=Site(), captcha=solver
    )
    result = await engine.execute(project)
    assert result.status is VoteStatus.MANUAL_ACTION_REQUIRED
    assert ExecutionRepository(session).unfinished(project.id) is None
    assert (await engine.execute(project)).status is VoteStatus.NOT_DUE
    assert len(solver.calls) == 1
