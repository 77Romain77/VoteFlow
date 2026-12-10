"""An internal error after a submit is not evidence of a rejected vote."""

from dataclasses import replace

import pytest

from avr.adapters.registry import AdapterRegistry
from avr.adapters.sites.priority import PRIORITY_ADAPTERS
from avr.browser.client import BrowserRequestEvidence
from avr.domain.enums import VoteStatus
from avr.engine.voting import VotingEngine
from avr.persistence.executions import ExecutionRepository
from avr.persistence.models import VoteAttemptRecord
from avr.persistence.repositories import ProjectRepository, project_data
from avr.services import SessionStateService
from tests.adapters.test_priority import URLS, FakeBrowser, context_for
from tests.helpers import site_fixture


@pytest.mark.parametrize("submitted", [False, True])
async def test_internal_error_is_uncertain_only_after_submission(submitted):
    adapter = PRIORITY_ADAPTERS[1]
    browser = FakeBrowser(
        adapter,
        URLS[1],
        start="form" if submitted else "internal-error",
        after="internal-error",
    )
    result = await adapter.vote(context_for(adapter, 1, browser))
    assert result.status is VoteStatus.SITE_ERROR
    assert result.error_code == (
        "unconfirmed_submission" if submitted else None
    )
    assert result.metadata["site_error_kind"] == "internal_error"
    assert result.metadata["submission_attempted"] is submitted
    assert not result.retryable
    assert browser.clicks == int(submitted)


@pytest.mark.parametrize(
    "message", ["Erreur interne", "Internal server error", "Internal error"]
)
def test_internal_error_messages_are_classified(message):
    adapter = PRIORITY_ADAPTERS[1]
    html = site_fixture("serveur-prive-net", "internal-error.html").replace(
        "Erreur : Erreur interne, rechargez la page", message
    )
    assert adapter.assess(html, submitted=True).error_kind == "internal_error"


@pytest.mark.parametrize("status", [200, 403, 500])
async def test_response_status_is_diagnostic_not_success_or_retry_permission(
    status,
):
    adapter = PRIORITY_ADAPTERS[1]

    class ObservedBrowser(FakeBrowser):
        async def snapshot(self, selectors=()):
            evidence = await super().snapshot(selectors)
            return replace(
                evidence,
                post_submit_requests=(
                    BrowserRequestEvidence(
                        "POST", "fetch", status, "json", False
                    ),
                )
                if self.clicks
                else (),
            )

    browser = ObservedBrowser(adapter, URLS[1], after="internal-error")
    result = await adapter.vote(context_for(adapter, 1, browser))
    assert result.error_code == "unconfirmed_submission"
    assert result.status is VoteStatus.SITE_ERROR
    assert result.metadata["post_submit_requests"][0]["status_code"] == status
    assert browser.clicks == 1


async def test_internal_error_blocks_force_and_reset_until_explicit_review(
    session, tmp_path
):
    adapter = PRIORITY_ADAPTERS[1]
    repo = ProjectRepository(session)
    data = repo.add(
        adapter.metadata.identifier,
        adapter.parse_url(URLS[1]),
        nickname="Player",
    )
    browser = FakeBrowser(adapter, URLS[1], after="internal-error")
    engine = VotingEngine(AdapterRegistry([adapter]), repo, browser=browser)
    outcome = await engine.execute(data)
    assert outcome.error_code == "unconfirmed_submission"
    assert repo.get(data.id).execution_state == "recovery_required"
    assert repo.get(data.id).next_attempt_at is None
    journal = ExecutionRepository(session)
    entry = journal.unfinished(data.id)
    assert entry.state == "uncertain"
    assert entry.resolved_at is None
    SessionStateService(repo, tmp_path / "sessions").reset(data.id)
    blocked = await engine.execute(project_data(repo.get(data.id)), force=True)
    assert blocked.error_code == "recovery_required"
    assert browser.clicks == 1
    assert session.query(VoteAttemptRecord).count() == 1


async def test_nickname_is_filled_before_captcha_and_never_refilled(
    monkeypatch, capsys
):
    adapter = PRIORITY_ADAPTERS[1]
    events = []

    class CaptchaBrowser(FakeBrowser):
        manual_timeout_seconds = 10

        async def fill(self, selector, value):
            assert not events
            events.append("nickname")
            await super().fill(selector, value)

        async def click(self, selector):
            assert events == ["nickname", "captcha"]
            events.append("submit")
            await super().click(selector)

    browser = CaptchaBrowser(adapter, URLS[1], start="manual")

    async def solve(_):
        if "captcha" not in events:
            assert events == ["nickname"]
            assert "CAPTCHA" in capsys.readouterr().err
            events.append("captcha")
            browser.start = "form"

    monkeypatch.setattr("avr.adapters.sites.priority.asyncio.sleep", solve)
    result = await adapter.vote(context_for(adapter, 1, browser))
    assert result.status is VoteStatus.SUCCESS
    assert events == ["nickname", "captcha", "submit"]
    assert len(browser.fills) == browser.clicks == 1


@pytest.mark.parametrize("attribute", ["disabled", "readonly"])
async def test_uneditable_nickname_is_not_filled_during_captcha(attribute):
    adapter = PRIORITY_ADAPTERS[1]

    class LockedBrowser(FakeBrowser):
        async def snapshot(self, selectors=()):
            evidence = await super().snapshot(selectors)
            return replace(
                evidence,
                html=evidence.html.replace(
                    'id="username"', f'id="username" {attribute}'
                ),
            )

    browser = LockedBrowser(adapter, URLS[1], start="manual")
    result = await adapter.vote(context_for(adapter, 1, browser))
    assert result.status is VoteStatus.MANUAL_ACTION_REQUIRED
    assert not browser.fills and not browser.clicks
