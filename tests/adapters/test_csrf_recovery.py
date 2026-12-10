"""Only explicit CSRF rejection may unlock one separately budgeted retry."""

from dataclasses import replace

import pytest

from avr.adapters.sites.csrf_recovery import (
    is_csrf_rejection,
    retry_form_present,
)
from avr.adapters.sites.priority import PRIORITY_ADAPTERS, PriorityAdapter
from avr.browser.client import BrowserEvidence, BrowserRequestEvidence
from avr.captcha.base import RecaptchaV2Challenge
from avr.captcha.budget import BudgetedCaptchaSolver
from tests.adapters.test_priority import context_for
from tests.adapters.test_serveur_minecraft_browser_captcha import Browser
from tests.helpers import site_fixture
from tests.unit.test_browser_captcha import Solver

ERROR = "Erreur Le jeton CSRF est invalide. Veuillez renvoyer le formulaire."


class RecoveringBrowser(Browser):
    def __init__(
        self, adapter, *, twice=False, ambiguous=False, message=ERROR
    ):
        super().__init__(adapter)
        self.twice, self.ambiguous, self.message = twice, ambiguous, message
        self.renewals = 0

    async def solve_captcha(self, solver, *, proxy_url, page_challenge):
        assert not page_challenge
        await solver.solve(
            RecaptchaV2Challenge(self.url, "key"), proxy_url=proxy_url
        )
        self.solved = True
        self.events.append("solve")

    async def renew_rejected_form(self):
        self.renewals += 1
        assert self.renewals == 1 and self.clicks == 1
        self.solved = False
        return True

    async def snapshot(self, selectors=()):
        if self.clicks == 0 or (self.clicks == 2 and not self.twice):
            return await super().snapshot(selectors)
        html = site_fixture("serveur-minecraft-com", "provider-form.html")
        html = html.replace("synthetic-csrf", "fresh-csrf")
        if self.renewals and self.solved:
            html = html.replace(
                'style="display: none"></textarea>',
                'style="display: none">fresh-token</textarea>',
            )
        html = f'<div class="alert-danger">{self.message}</div>' + html
        return BrowserEvidence(
            self.url,
            "",
            (),
            True,
            html,
            tuple(
                BrowserRequestEvidence(
                    "POST", "document", 200, "html", self.ambiguous
                )
                for _ in range(self.clicks)
            ),
            page_status_code=200,
        )


@pytest.mark.parametrize(
    "enabled,twice,budget,ambiguous,message,expected,posts,charges",
    [
        (False, False, 3, False, ERROR, "site_error", 1, 1),
        (True, False, 3, False, ERROR, "success", 2, 2),
        (True, True, 3, False, ERROR, "site_error", 2, 2),
        (True, False, 1, False, ERROR, "manual_action_required", 1, 1),
        (True, False, 3, True, ERROR, "site_error", 1, 1),
        (True, False, 3, False, "Erreur interne", "site_error", 1, 1),
    ],
)
async def test_bounded_csrf_recovery(
    enabled, twice, budget, ambiguous, message, expected, posts, charges
):
    adapter = PriorityAdapter(PRIORITY_ADAPTERS[2].recipe, result_timeout=0.01)
    browser = RecoveringBrowser(
        adapter, twice=twice, ambiguous=ambiguous, message=message
    )
    solver = Solver()
    limited = BudgetedCaptchaSolver(solver, max_tasks=budget)
    context = replace(
        context_for(adapter, 2, browser), captcha=limited, retry_csrf=enabled
    )
    result = await adapter.vote(context)
    assert result.status.value == expected
    assert browser.clicks == posts and len(solver.calls) == charges
    assert result.metadata["submission_attempts"] == posts
    assert not result.retryable
    if budget == 1:
        assert result.error_code == "captcha_budget"
        assert result.metadata["submission_attempted"]
    if message == "Erreur interne":
        assert result.error_code == "unconfirmed_submission"
        assert not browser.renewals


@pytest.mark.parametrize(
    "message",
    [
        "Invalid CSRF",
        ERROR + " Erreur interne",
        "Captcha refusé",
        "Vous avez déjà voté",
    ],
)
def test_only_exact_observed_rejection_is_recognized(message):
    assert not is_csrf_rejection(message)


@pytest.mark.parametrize(
    "change", ["action", "missing", "duplicate", "success", "disabled"]
)
def test_recovery_requires_unambiguous_native_form(change):
    url = "https://serveur-minecraft.com/123"
    html = site_fixture("serveur-minecraft-com", "provider-form.html")
    if change == "action":
        html = html.replace('method="post"', 'method="post" action="/other"')
    elif change == "missing":
        html = html.replace('name="form[_token]"', 'name="other"')
    elif change == "duplicate":
        html = html.replace(
            "</form>", '<input name="form[_token]" value="another"></form>'
        )
    elif change == "success":
        html += '<div class="alert-success">Vote confirmé</div>'
    else:
        html = html.replace('type="submit"', 'type="submit" disabled')
    assert not retry_form_present(
        BrowserEvidence(url, "", (), True, html), url
    )
