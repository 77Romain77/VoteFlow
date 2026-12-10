"""Access refusals stop immediately without solving, submitting or retrying."""

from dataclasses import replace

import pytest

from avr.adapters.sites import priority
from avr.adapters.sites.priority import PRIORITY_ADAPTERS
from avr.browser.client import BrowserEvidence
from avr.domain.enums import VoteStatus
from tests.adapters.test_priority import URLS, FakeBrowser, context_for
from tests.helpers import site_fixture


def blocked_html():
    return site_fixture("serveur-minecraft-com", "access-blocked.html")


class BlockedBrowser(FakeBrowser):
    def __init__(self, adapter, index, *, after_submit=False):
        super().__init__(adapter, URLS[index])
        self.after_submit = after_submit
        self.snapshots = 0
        self.solves = 0

    async def enable_captcha(self, target, *, inspection):
        pass

    async def solve_captcha(self, solver, *, proxy_url, page_challenge):
        self.solves += 1
        raise AssertionError("An access block cannot be solved as a CAPTCHA")

    async def snapshot(self, selectors=()):
        self.snapshots += 1
        if self.after_submit and not self.clicks:
            return await super().snapshot(selectors)
        return BrowserEvidence(
            self.url,
            "",
            (),
            bool(self.clicks),
            blocked_html(),
            page_status_code=403,
            cloudflare_ray_id="0123456789abcdef-CDG",
        )


@pytest.mark.parametrize("adapter", PRIORITY_ADAPTERS)
@pytest.mark.parametrize("hidden_head", [False, True])
def test_cloudflare_block_uses_title_and_visible_heading(adapter, hidden_head):
    html = blocked_html()
    if hidden_head:
        html = html.replace("<head>", "<head hidden>").replace(
            "<title>", "<title hidden>"
        )
    assessment = adapter.assess(html, submitted=False)
    assert assessment.state == "blocked"
    assert assessment.error_kind == "access_blocked"
    assert assessment.verification_kind is None
    assert "synthetic-private-ray" not in repr(assessment)


@pytest.mark.parametrize(
    "html",
    [
        "<title>Attention Required! | Cloudflare</title><body>Loading</body>",
        "<h1>Sorry, you have been blocked</h1>",
        blocked_html().replace("<h1>", "<h1 hidden>"),
        blocked_html().replace("<h1>", '<h1 aria-hidden="true">'),
    ],
)
def test_incomplete_or_hidden_block_evidence_does_not_classify_as_blocked(
    html,
):
    assert (
        PRIORITY_ADAPTERS[2].assess(html, submitted=False).state == "unknown"
    )


@pytest.mark.parametrize("index,adapter", list(enumerate(PRIORITY_ADAPTERS)))
@pytest.mark.parametrize("operation", ["inspect", "vote"])
@pytest.mark.parametrize("timeout", [0, 180])
async def test_access_block_stops_without_waiting_or_provider_call(
    index, adapter, operation, timeout, monkeypatch, capsys
):
    async def unexpected_sleep(seconds):
        raise AssertionError("Access refusals must not wait for verification")

    monkeypatch.setattr(priority.asyncio, "sleep", unexpected_sleep)
    browser = BlockedBrowser(adapter, index)
    browser.manual_timeout_seconds = timeout
    context = replace(
        context_for(adapter, index, browser),
        captcha=object() if index in (0, 1, 2) else None,
    )
    result = await getattr(adapter, operation)(context)
    assert result.status.value == "manual_action_required"
    assert result.error_code == "access_blocked"
    assert result.metadata["assessment"] == "blocked"
    assert result.metadata["page_status_code"] == 403
    assert result.metadata["cloudflare_ray_id"] == "0123456789abcdef-CDG"
    if operation == "vote":
        assert not result.retryable
    assert not browser.fills and not browser.clicks and not browser.solves
    assert browser.snapshots == 1
    assert not capsys.readouterr().err
    assert "synthetic-private-ray" not in repr(result)


@pytest.mark.parametrize("index,adapter", list(enumerate(PRIORITY_ADAPTERS)))
async def test_access_block_after_submission_keeps_outcome_uncertain(
    index, adapter
):
    browser = BlockedBrowser(adapter, index, after_submit=True)
    result = await adapter.vote(context_for(adapter, index, browser))
    assert result.status is VoteStatus.MANUAL_ACTION_REQUIRED
    assert result.error_code == "unconfirmed_submission"
    assert result.metadata["site_error_kind"] == "access_blocked"
    assert result.metadata["submission_attempted"]
    assert browser.clicks == 1 and len(browser.fills) == 1
    assert not result.retryable
