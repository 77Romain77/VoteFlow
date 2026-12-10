"""Serveur-minecraft provider assistance preserves native vote evidence."""

from dataclasses import replace

import pytest

from avr.adapters.sites.priority import PRIORITY_ADAPTERS, PriorityAdapter
from avr.browser.client import BrowserEvidence
from avr.captcha.base import CaptchaError
from tests.adapters.test_priority import URLS, FakeBrowser, context_for
from tests.helpers import site_fixture


class Browser(FakeBrowser):
    def __init__(self, adapter, *, after="success", failure=None):
        super().__init__(adapter, URLS[2], after=after)
        self.events = []
        self.solved = False
        self.failure = failure

    async def enable_captcha(self, target, *, inspection):
        assert target.source_url == target.submit_url == URLS[2]
        assert target.form_kind == "recaptcha_v2"
        assert target.form_selector == 'form[name="form"]'
        self.events.append("inspect" if inspection else "vote")

    async def solve_captcha(self, solver, *, proxy_url, page_challenge):
        assert not page_challenge
        assert self.fills == [(self.adapter.recipe.nickname, "Player")]
        self.events.append("solve")
        if self.failure:
            raise self.failure
        self.solved = True

    async def snapshot(self, selectors=()):
        if self.clicks:
            return await super().snapshot(selectors)
        html = site_fixture("serveur-minecraft-com", "provider-form.html")
        if self.solved:
            html = html.replace(
                'style="display: none"></textarea>',
                'style="display: none">synthetic-token</textarea>',
            )
        return BrowserEvidence(self.url, "", (), False, html)


def setup(**kwargs):
    adapter = PriorityAdapter(PRIORITY_ADAPTERS[2].recipe, result_timeout=0.01)
    browser = Browser(adapter, **kwargs)
    return (
        adapter,
        browser,
        replace(context_for(adapter, 2, browser), captcha=object()),
    )


async def test_inspection_recognizes_form_without_mutation_or_solving():
    adapter, browser, context = setup()
    result = await adapter.inspect(context)
    assert result.status.value == "completed"
    assert browser.events == ["inspect"]
    assert not browser.fills and not browser.clicks


async def test_vote_fills_before_provider_and_requires_site_confirmation():
    adapter, browser, context = setup()
    result = await adapter.vote(context)
    assert result.status.value == "success"
    assert browser.events == ["vote", "solve"] and browser.clicks == 1


async def test_provider_failure_stops_without_submission():
    adapter, browser, context = setup(
        failure=CaptchaError("captcha_rejected", "Rejected")
    )
    result = await adapter.vote(context)
    assert result.error_code == "captcha_rejected"
    assert browser.events == ["vote", "solve"] and not browser.clicks


@pytest.mark.parametrize("after", ["manual", "access-blocked"])
async def test_unconfirmed_submission_keeps_recovery_guard(after):
    adapter, browser, context = setup(after=after)
    result = await adapter.vote(context)
    assert result.error_code == "unconfirmed_submission"
    assert browser.clicks == 1
