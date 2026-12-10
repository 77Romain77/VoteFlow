"""Serveur-prive uses provider assistance before its one AJAX submission."""

from dataclasses import replace

import pytest

from avr.adapters.sites.priority import PRIORITY_ADAPTERS, PriorityAdapter
from avr.browser.client import BrowserEvidence
from avr.captcha.base import CaptchaError
from tests.adapters.test_priority import URLS, FakeBrowser, context_for
from tests.helpers import site_fixture


class Browser(FakeBrowser):
    def __init__(self, adapter, *, after="success", failure=None):
        super().__init__(adapter, URLS[1], after=after)
        self.events = []
        self.solved = False
        self.failure = failure

    async def enable_captcha(self, target, *, inspection):
        assert target.source_url == URLS[1]
        assert target.submit_url == URLS[1] + "/form/ajax"
        assert target.form_kind == "mtcaptcha"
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
        html = site_fixture("serveur-prive-net", "provider-form.html")
        if self.solved:
            html = html.replace(
                'name="mtcaptcha-verifiedtoken" value=""',
                'name="mtcaptcha-verifiedtoken" value="mt-token"',
            )
        return BrowserEvidence(self.url, "", (), False, html)


def setup(**kwargs):
    adapter = PriorityAdapter(PRIORITY_ADAPTERS[1].recipe, result_timeout=0.01)
    browser = Browser(adapter, **kwargs)
    return (
        adapter,
        browser,
        replace(context_for(adapter, 1, browser), captcha=object()),
    )


async def test_inspection_leaves_form_untouched_and_makes_no_paid_task():
    adapter, browser, context = setup()
    result = await adapter.inspect(context)
    assert result.status.value == "completed"
    assert browser.events == ["inspect"]
    assert not browser.fills and not browser.clicks


async def test_headless_provider_vote_requires_site_confirmation():
    adapter, browser, context = setup()
    result = await adapter.vote(context)
    assert result.status.value == "success"
    assert browser.events == ["vote", "solve"] and browser.clicks == 1


async def test_provider_failure_does_not_submit():
    adapter, browser, context = setup(
        failure=CaptchaError("captcha_rejected", "Rejected")
    )
    result = await adapter.vote(context)
    assert result.error_code == "captcha_rejected"
    assert browser.events == ["vote", "solve"] and not browser.clicks


@pytest.mark.parametrize("after", ["internal-error", "challenge"])
async def test_uncertain_submission_still_requires_recovery(after):
    adapter, browser, context = setup(after=after)
    result = await adapter.vote(context)
    assert result.error_code == "unconfirmed_submission"
    assert browser.events == ["vote", "solve"] and browser.clicks == 1
