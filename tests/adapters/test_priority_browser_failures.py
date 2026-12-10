"""Browser failures identify the operation without leaking driver call logs."""

from contextlib import asynccontextmanager
from dataclasses import replace

import pytest
from playwright.async_api import TimeoutError as BrowserTimeoutError

from avr.adapters.sites.priority import PRIORITY_ADAPTERS
from avr.browser.client import BrowserEvidence
from avr.browser.errors import BrowserError
from avr.domain.enums import InspectionStatus, VoteStatus
from tests.adapters.test_priority import URLS, FakeBrowser, context_for

SECRET = "https://user:proxy-password@example.invalid/?token=private-token"


class FailingBrowser(FakeBrowser):
    manual_timeout_seconds = 1

    def __init__(self, stage, error):
        super().__init__(PRIORITY_ADAPTERS[1], URLS[1])
        self.stage = stage
        self.error = error
        self.reads = 0
        if stage == "verification_wait":
            self.start = "manual"

    @asynccontextmanager
    async def session(self, *, proxy_url=None):
        if self.stage == "session_open":
            raise self.error
        yield self
        if self.stage == "session_close":
            raise self.error

    async def navigate(self, url):
        if self.stage == "navigate":
            raise self.error
        return await super().navigate(url)

    async def fill(self, selector, value):
        if self.stage == "nickname_fill":
            raise self.error
        await super().fill(selector, value)

    async def click(self, selector):
        await super().click(selector)
        if self.stage == "submit":
            raise self.error

    async def snapshot(self, selectors=()):
        self.reads += 1
        if (
            (
                self.stage == "verification_wait"
                and self.reads > 1 + bool(self.fills)
            )
            or (self.stage == "readiness_check" and self.fills)
            or (self.stage == "result_wait" and self.clicks)
        ):
            raise self.error
        return await super().snapshot(selectors)


@pytest.mark.parametrize(
    ("stage", "status", "code", "attempted"),
    [
        ("session_open", VoteStatus.NETWORK_ERROR, "navigation", False),
        ("navigate", VoteStatus.NETWORK_ERROR, "navigation", False),
        (
            "verification_wait",
            VoteStatus.SITE_ERROR,
            "browser_read_failed",
            False,
        ),
        (
            "nickname_fill",
            VoteStatus.SITE_ERROR,
            "form_interaction_failed",
            False,
        ),
        (
            "readiness_check",
            VoteStatus.SITE_ERROR,
            "browser_read_failed",
            False,
        ),
        ("submit", VoteStatus.SITE_ERROR, "unconfirmed_submission", True),
        ("result_wait", VoteStatus.SITE_ERROR, "unconfirmed_submission", True),
        (
            "session_close",
            VoteStatus.SITE_ERROR,
            "unconfirmed_submission",
            True,
        ),
    ],
)
async def test_failure_identifies_stage_and_preserves_submission_guard(
    stage, status, code, attempted, monkeypatch
):
    async def no_sleep(_):
        pass

    monkeypatch.setattr("avr.adapters.sites.priority.asyncio.sleep", no_sleep)
    adapter = PRIORITY_ADAPTERS[1]
    browser = FailingBrowser(stage, BrowserTimeoutError(SECRET))
    result = await adapter.vote(context_for(adapter, 1, browser))
    assert result.status is status
    assert result.error_code == code
    assert result.metadata["browser_stage"] == stage
    assert result.metadata["browser_error"] == "timeout"
    assert result.metadata["submission_attempted"] is attempted
    assert result.retryable is (stage in ("session_open", "navigate"))
    assert browser.clicks == int(attempted)
    assert "proxy-password" not in repr(result)
    assert "private-token" not in repr(result)
    assert stage in result.message


@pytest.mark.parametrize(
    ("stage", "status", "code"),
    [
        ("session_open", VoteStatus.NETWORK_ERROR, "navigation"),
        (
            "verification_wait",
            VoteStatus.MANUAL_ACTION_REQUIRED,
            "browser_closed",
        ),
        ("submit", VoteStatus.SITE_ERROR, "unconfirmed_submission"),
    ],
)
async def test_closed_browser_distinguishes_launch_verification_and_submission(
    stage, status, code, monkeypatch
):
    async def no_sleep(_):
        pass

    monkeypatch.setattr("avr.adapters.sites.priority.asyncio.sleep", no_sleep)
    adapter = PRIORITY_ADAPTERS[1]
    browser = FailingBrowser(
        stage,
        BrowserError(
            "Target page, context or browser has been closed " + SECRET
        ),
    )
    result = await adapter.vote(context_for(adapter, 1, browser))
    assert result.status is status
    assert result.error_code == code
    assert result.metadata["verification_seen"] is (
        stage == "verification_wait"
    )
    assert result.metadata["nickname_filled"] is (
        stage in ("submit", "verification_wait")
    )
    assert result.metadata["submission_attempted"] is (stage == "submit")
    assert result.retryable is (stage == "session_open")
    assert ("keep the browser open" in result.message) is (
        stage == "verification_wait"
    )
    assert "private-token" not in repr(result)


@pytest.mark.parametrize("submitted", [False, True])
async def test_redirect_after_verification_or_submission_never_continues(
    submitted, monkeypatch
):
    async def no_sleep(_):
        pass

    monkeypatch.setattr("avr.adapters.sites.priority.asyncio.sleep", no_sleep)
    adapter = PRIORITY_ADAPTERS[1]

    class RedirectBrowser(FakeBrowser):
        manual_timeout_seconds = 1
        reads = 0

        async def snapshot(self, selectors=()):
            self.reads += 1
            evidence = await super().snapshot(selectors)
            if self.clicks or (not submitted and self.reads > 1):
                return replace(evidence, final_url=SECRET)
            return evidence

    browser = RedirectBrowser(
        adapter, URLS[1], start="form" if submitted else "manual"
    )
    result = await adapter.vote(context_for(adapter, 1, browser))
    assert result.status is VoteStatus.MANUAL_ACTION_REQUIRED
    assert result.error_code == (
        "unconfirmed_submission" if submitted else "external_redirect"
    )
    assert browser.clicks == int(submitted)
    assert "private-token" not in repr(result)
    assert "proxy-password" not in repr(result)


@pytest.mark.parametrize(
    ("index", "url"),
    [
        (0, "https://top-serveurs.net/minecraft/vote/the-fortress-of-thieves"),
        (
            1,
            "https://serveur-prive.net/minecraft/the-fortress-of-thieves-11312/vote",
        ),
        (2, "https://serveur-minecraft.com/2934"),
        (3, "https://serveur-minecraft-vote.fr/serveur/381/voter"),
    ],
)
async def test_operator_urls_are_preserved_without_contacting_live_sites(
    index, url
):
    adapter = PRIORITY_ADAPTERS[index]
    assert adapter.parse_url(url).canonical_url == url
    browser = FakeBrowser(adapter, url)
    context = context_for(adapter, index, browser)
    context = replace(
        context, project=replace(context.project, source_url=url)
    )
    result = await adapter.vote(context)
    assert result.status is VoteStatus.SUCCESS
    assert browser.clicks == 1


@pytest.mark.parametrize(
    "stage",
    [
        "session_open",
        "navigate",
        "form_wait",
        "verification_wait",
        "session_close",
    ],
)
@pytest.mark.parametrize("closed", [False, True])
async def test_inspection_failure_keeps_last_evidence_and_safe_error_category(
    stage, closed, monkeypatch
):
    async def no_sleep(_):
        pass

    monkeypatch.setattr("avr.adapters.sites.priority.asyncio.sleep", no_sleep)

    class InspectionFailingBrowser(FailingBrowser):
        async def snapshot(self, selectors=()):
            if self.stage == "form_wait":
                self.reads += 1
                if self.reads > 1:
                    raise self.error
                return BrowserEvidence(
                    self.url, "Loading", (), False, "<body>Loading</body>"
                )
            return await super().snapshot(selectors)

    error = (
        BrowserError(
            "Target page, context or browser has been closed " + SECRET
        )
        if closed
        else BrowserTimeoutError(SECRET)
    )
    browser = InspectionFailingBrowser(stage, error)
    adapter = PRIORITY_ADAPTERS[1]
    result = await adapter.inspect(context_for(adapter, 1, browser))
    interrupted = closed and stage != "session_open"
    assert result.status is (
        InspectionStatus.MANUAL_ACTION_REQUIRED
        if interrupted
        else InspectionStatus.NETWORK_ERROR
    )
    expected_code = (
        "browser_closed"
        if interrupted
        else "navigation"
        if stage in ("session_open", "navigate")
        else "browser_session_failed"
        if stage == "session_close"
        else "browser_read_failed"
    )
    assert result.error_code == expected_code
    assert result.metadata["browser_stage"] == stage
    assert result.metadata["browser_error"] == (
        "closed" if closed else "timeout"
    )
    assert result.metadata["verification_seen"] is (
        stage == "verification_wait"
    )
    assert result.metadata["verification_kind"] == (
        "site_captcha" if stage == "verification_wait" else None
    )
    assert result.metadata["nickname_found"] is (
        stage in ("verification_wait", "session_close")
    )
    assert result.metadata["submit_found"] is result.metadata["nickname_found"]
    if stage == "verification_wait":
        assert result.metadata["assessment"] == "manual"
    assert "proxy-password" not in repr(result)
    assert "private-token" not in repr(result)
    assert not browser.fills and not browser.clicks


async def test_invalid_inspection_configuration_is_not_a_network_failure():
    adapter = PRIORITY_ADAPTERS[1]
    browser = FailingBrowser("session_open", ValueError(SECRET))
    result = await adapter.inspect(context_for(adapter, 1, browser))
    assert result.status is InspectionStatus.CONFIGURATION_ERROR
    assert result.error_code == "browser_configuration"
    assert result.metadata["browser_stage"] == "session_open"
    assert not result.metadata["nickname_found"]
    assert "proxy-password" not in repr(result)
    assert "private-token" not in repr(result)
    assert not browser.fills and not browser.clicks
