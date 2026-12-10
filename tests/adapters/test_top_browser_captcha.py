"""Opt-in provider workflow decisions without live browsers or paid tasks."""

from dataclasses import replace

import pytest

from avr.adapters.sites.priority import PRIORITY_ADAPTERS, PriorityAdapter
from avr.browser.client import BrowserEvidence
from avr.captcha.base import CaptchaError
from avr.domain.enums import InspectionStatus, VoteStatus
from tests.adapters.test_priority import URLS, FakeBrowser, context_for
from tests.helpers import site_fixture


class Browser(FakeBrowser):
    def __init__(self, adapter, *, initial="challenge", failure=None):
        super().__init__(adapter, URLS[0])
        self.phase = initial
        self.failure = failure
        self.solves = []
        self.events = []
        self.inspection = None

    async def enable_captcha(self, target, *, inspection):
        self.events.append("enable")
        assert target.source_url == URLS[0]
        self.inspection = inspection

    async def navigate(self, url):
        self.events.append("navigate")
        return await self.snapshot()

    async def solve_captcha(self, solver, *, proxy_url, page_challenge):
        self.solves.append(page_challenge)
        self.events.append("solve_page" if page_challenge else "solve_form")
        assert proxy_url == "http://proxy.example:8080"
        if self.failure:
            raise self.failure
        self.phase = "widget" if page_challenge else "ready"

    async def fill(self, selector, value):
        await super().fill(selector, value)
        self.events.append("fill")

    async def snapshot(self, selectors=()):
        name = (
            "success"
            if self.clicks
            else (
                "provider-challenge"
                if self.phase == "challenge"
                else "provider-form"
            )
        )
        html = site_fixture("top-games-net", name + ".html")
        if self.phase == "ready":
            html = html.replace(" disabled>", ">").replace(
                'class="cf-turnstile"', ""
            )
        return BrowserEvidence(self.url, "", (), bool(self.clicks), html)


def setup(**kwargs):
    adapter = PriorityAdapter(PRIORITY_ADAPTERS[0].recipe, result_timeout=0.01)
    browser = Browser(adapter, **kwargs)
    context = replace(
        context_for(adapter, 0, browser),
        captcha=object(),
        proxy_url="http://proxy.example:8080",
    )
    return adapter, browser, context


async def test_inspection_solves_page_only_without_filling_or_voting():
    adapter, browser, context = setup()
    result = await adapter.inspect(context)
    assert result.status is InspectionStatus.COMPLETED
    assert result.metadata["nickname_found"]
    assert browser.solves == [True]
    assert browser.inspection is True
    assert not browser.fills and browser.clicks == 0
    assert browser.events[:2] == ["enable", "navigate"]


async def test_headless_vote_fills_before_form_solving_and_submits_once():
    adapter, browser, context = setup()
    result = await adapter.vote(context)
    assert result.status is VoteStatus.SUCCESS
    assert browser.solves == [True, False]
    assert browser.events == [
        "enable",
        "navigate",
        "solve_page",
        "fill",
        "solve_form",
    ]
    assert browser.clicks == 1 and browser.inspection is False


async def test_inspection_of_accessible_form_never_pays():
    adapter, browser, context = setup(initial="widget")
    result = await adapter.inspect(context)
    assert result.status is InspectionStatus.COMPLETED
    assert not browser.solves and not browser.fills and not browser.clicks


@pytest.mark.parametrize("method", ["vote", "inspect"])
async def test_provider_failure_stops_without_submission(method):
    adapter, browser, context = setup(
        failure=CaptchaError("captcha_rejected", "Provider rejected the task")
    )
    result = await getattr(adapter, method)(context)
    assert result.status.value == "manual_action_required"
    assert result.error_code == "captcha_rejected"
    assert not browser.clicks and browser.solves == [True]


async def test_missing_solver_keeps_existing_human_workflow():
    adapter, browser, context = setup()
    result = await adapter.vote(replace(context, captcha=None))
    assert result.status is VoteStatus.MANUAL_ACTION_REQUIRED
    assert browser.events == ["navigate"]
    assert not browser.solves


async def test_provider_solution_is_not_success_evidence():
    adapter, browser, context = setup()

    async def no_progress(*args, **kwargs):
        browser.solves.append(kwargs["page_challenge"])

    browser.solve_captcha = no_progress
    result = await adapter.vote(context)
    assert result.status is VoteStatus.MANUAL_ACTION_REQUIRED
    assert result.error_code == "captcha_unresolved"
    assert browser.solves == [True] and not browser.clicks
