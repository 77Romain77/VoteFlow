"""Read-only inspection waits for live pages without exposing page secrets."""

from dataclasses import replace

import pytest

from avr.adapters.sites import priority
from avr.adapters.sites.priority import PRIORITY_ADAPTERS, PriorityAdapter
from avr.browser.client import BrowserEvidence
from avr.domain.enums import InspectionStatus, VoteStatus
from tests.adapters.test_priority import URLS, FakeBrowser, context_for
from tests.helpers import site_fixture


@pytest.fixture
def clock(monkeypatch):
    class Clock:
        now = 0.0

        async def sleep(self, seconds):
            self.now += seconds

    clock = Clock()
    monkeypatch.setattr(priority, "monotonic", lambda: clock.now)
    monkeypatch.setattr(priority.asyncio, "sleep", clock.sleep)
    return clock


class SequenceBrowser(FakeBrowser):
    def __init__(self, adapter, states, *, manual_timeout=0):
        super().__init__(adapter, URLS[0])
        self.states = states
        self.snapshots = 0
        self.manual_timeout_seconds = manual_timeout
        self.redirect_after = None

    async def snapshot(self, selectors=()):
        self.start = self.states[min(self.snapshots, len(self.states) - 1)]
        self.snapshots += 1
        evidence = await super().snapshot(selectors)
        if self.redirect_after and self.snapshots >= self.redirect_after:
            return replace(
                evidence, final_url="https://external.invalid/login"
            )
        return evidence


async def test_inspection_waits_for_delayed_form_without_mutation(clock):
    adapter = PriorityAdapter(PRIORITY_ADAPTERS[0].recipe, result_timeout=1)
    browser = SequenceBrowser(adapter, ["loading", "form"])
    result = await adapter.inspect(context_for(adapter, 0, browser))
    assert result.status is InspectionStatus.COMPLETED
    assert result.metadata["nickname_found"]
    assert result.metadata["submit_found"]
    assert browser.snapshots == 2
    assert clock.now == 0.5
    assert not browser.fills and not browser.clicks


async def test_inspection_waits_for_verification_and_consent(clock, capsys):
    adapter = PRIORITY_ADAPTERS[0]
    browser = SequenceBrowser(
        adapter, ["challenge", "manual", "form"], manual_timeout=2
    )
    result = await adapter.inspect(context_for(adapter, 0, browser))
    assert result.status is InspectionStatus.COMPLETED
    assert clock.now == 1
    assert "do not click Vote" in capsys.readouterr().err
    assert not browser.fills and not browser.clicks


@pytest.mark.parametrize("state", ["challenge", "manual"])
async def test_headless_inspection_returns_verification_immediately(
    state, clock
):
    adapter = PRIORITY_ADAPTERS[0]
    browser = SequenceBrowser(adapter, [state])
    result = await adapter.inspect(context_for(adapter, 0, browser))
    assert result.status is InspectionStatus.MANUAL_ACTION_REQUIRED
    assert clock.now == 0
    assert browser.snapshots == 1
    assert not browser.fills and not browser.clicks


async def test_inspection_manual_wait_is_bounded(clock):
    adapter = PRIORITY_ADAPTERS[0]
    browser = SequenceBrowser(adapter, ["manual"], manual_timeout=1)
    result = await adapter.inspect(context_for(adapter, 0, browser))
    assert result.status is InspectionStatus.MANUAL_ACTION_REQUIRED
    assert clock.now == 1
    assert not browser.fills and not browser.clicks


async def test_unknown_page_reports_safe_diagnostics_after_timeout(clock):
    adapter = PriorityAdapter(PRIORITY_ADAPTERS[0].recipe, result_timeout=1)
    browser = SequenceBrowser(adapter, ["loading"])
    result = await adapter.inspect(context_for(adapter, 0, browser))
    assert result.status is InspectionStatus.SITE_CHANGED
    assert clock.now == 1
    assert result.metadata == {
        "adapter_id": "top-games-net",
        "browser_stage": "session_close",
        "assessment": "unknown",
        "verification_seen": False,
        "verification_kind": None,
        "page_host": "top-serveurs.net",
        "page_status_code": None,
        "cloudflare_ray_id": None,
        "nickname_found": False,
        "submit_found": False,
        "submit_disabled": False,
        "turnstile_error_codes": [],
        "turnstile_errors_truncated": False,
    }
    assert not browser.fills and not browser.clicks


@pytest.mark.parametrize("redirect_after", [1, 2])
async def test_inspection_rechecks_redirects_while_waiting(
    redirect_after, clock
):
    adapter = PRIORITY_ADAPTERS[0]
    browser = SequenceBrowser(adapter, ["loading", "form"])
    browser.redirect_after = redirect_after
    result = await adapter.inspect(context_for(adapter, 0, browser))
    assert result.status is InspectionStatus.MANUAL_ACTION_REQUIRED
    assert result.error_code == "external_redirect"
    assert browser.snapshots == redirect_after
    assert not browser.fills and not browser.clicks


async def test_disabled_empty_nickname_is_a_recognized_form(clock):
    adapter = PRIORITY_ADAPTERS[3]
    browser = FakeBrowser(adapter, URLS[3], start="disabled-nickname")
    result = await adapter.inspect(context_for(adapter, 3, browser))
    assert result.status is InspectionStatus.COMPLETED
    assert result.metadata["assessment"] == "input_required"
    assert result.metadata["submit_disabled"]
    assert "synthetic-verified-token" not in repr(result)
    assert not browser.fills and not browser.clicks


def test_modern_token_field_identifies_pending_verification():
    adapter = PRIORITY_ADAPTERS[3]
    html = site_fixture(adapter.metadata.identifier, "modern-manual.html")
    assert adapter.assess(html, submitted=False).state == "manual"


async def test_vote_fills_disabled_form_once_then_checks_readiness(clock):
    adapter = PRIORITY_ADAPTERS[3]

    class ReactiveBrowser(FakeBrowser):
        async def snapshot(self, selectors=()):
            self.start = "form" if self.fills else "disabled-nickname"
            return await super().snapshot(selectors)

    browser = ReactiveBrowser(adapter, URLS[3])
    result = await adapter.vote(context_for(adapter, 3, browser))
    assert result.status is VoteStatus.SUCCESS
    assert browser.fills == [(adapter.recipe.nickname, "Player")]
    assert browser.clicks == 1


async def test_disabled_form_that_never_enables_is_bounded(clock):
    adapter = PriorityAdapter(PRIORITY_ADAPTERS[3].recipe, result_timeout=1)
    browser = FakeBrowser(adapter, URLS[3], start="disabled-nickname")
    result = await adapter.vote(context_for(adapter, 3, browser))
    assert result.status is VoteStatus.SITE_ERROR
    assert result.error_code == "site_changed"
    assert browser.fills == [(adapter.recipe.nickname, "Player")]
    assert not browser.clicks
    assert clock.now == 1


@pytest.mark.parametrize("operation", ["inspect", "vote"])
@pytest.mark.parametrize("timeout", [0, 1])
async def test_snapshot_challenge_wait_is_bounded_without_submission(
    operation, timeout, clock, capsys
):
    adapter = PRIORITY_ADAPTERS[1]

    class ChallengeBrowser(FakeBrowser):
        manual_timeout_seconds = timeout
        navigations = 0
        snapshots = 0

        async def navigate(self, url):
            self.navigations += 1
            return await super().navigate(url)

        async def snapshot(self, selectors=()):
            self.snapshots += 1
            return BrowserEvidence(
                self.url,
                "Verifying you are human.",
                (),
                False,
                site_fixture("serveur-prive-net", "challenge-snapshot.html"),
            )

    browser = ChallengeBrowser(adapter, URLS[1])
    result = await getattr(adapter, operation)(
        context_for(adapter, 1, browser)
    )
    assert result.status.value == "manual_action_required"
    assert result.metadata["assessment"] == "manual"
    if operation == "vote":
        assert result.metadata["verification_seen"]
        assert not result.metadata["submission_attempted"]
    assert clock.now == timeout
    assert browser.navigations == 1
    assert browser.snapshots == 1 + timeout * 2
    assert not browser.fills and not browser.clicks
    assert capsys.readouterr().err.count(
        "Waiting for browser verification"
    ) == (1 if timeout else 0)


@pytest.mark.parametrize("timeout", [0, 1])
async def test_visible_site_captcha_is_distinct_from_browser_challenge(
    timeout, clock, capsys
):
    adapter = PRIORITY_ADAPTERS[1]
    browser = FakeBrowser(adapter, URLS[1], start="manual")
    browser.manual_timeout_seconds = timeout
    result = await adapter.inspect(context_for(adapter, 1, browser))
    assert result.status is InspectionStatus.MANUAL_ACTION_REQUIRED
    assert result.metadata["verification_kind"] == "site_captcha"
    assert result.metadata["nickname_found"]
    assert result.metadata["submit_found"]
    assert "site's CAPTCHA" in result.message
    assert clock.now == timeout
    assert ("site's CAPTCHA" in capsys.readouterr().err) is bool(timeout)
    assert not browser.fills and not browser.clicks


@pytest.mark.parametrize(
    "html",
    [
        "<title hidden>Just a moment...</title>",
        '<div id="challenge-stage">Verification</div>',
        '<div id="challenge-running">Verification</div>',
    ],
)
def test_interstitial_markers_identify_browser_challenge(html):
    assessment = PRIORITY_ADAPTERS[1].assess(html, submitted=False)
    assert assessment.state == "manual"
    assert assessment.verification_kind == "browser_challenge"
