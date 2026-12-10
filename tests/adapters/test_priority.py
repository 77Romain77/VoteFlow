"""Priority workflows: submission evidence, cooldowns and uncertainty."""

from contextlib import asynccontextmanager
from dataclasses import replace
from datetime import UTC, datetime, timedelta

import pytest

from avr.adapters.sites.priority import PRIORITY_ADAPTERS, duration
from avr.browser.client import BrowserEvidence
from avr.browser.errors import BrowserError
from avr.domain.enums import (
    InspectionStatus,
    ProjectExecutionState,
    VoteStatus,
)
from avr.domain.models import ProjectData, VoteContext
from tests.helpers import site_fixture

URLS = (
    "https://top-serveurs.net/minecraft/vote/example",
    "https://serveur-prive.net/minecraft/example/vote",
    "https://serveur-minecraft.com/123",
    "https://serveur-minecraft-vote.fr/serveur/123/voter",
)


def context_for(adapter, index, browser):
    parsed = adapter.parse_url(URLS[index])
    return VoteContext(
        ProjectData(
            "project",
            adapter.metadata.identifier,
            parsed.canonical_url,
            parsed.external_id,
            "Player",
            True,
            100,
            None,
            None,
            ProjectExecutionState.READY,
            0,
            None,
        ),
        datetime.now(UTC),
        browser=browser,
    )


class FakeBrowser:
    manual_timeout_seconds = 0

    def __init__(self, adapter, url, start="form", after="success"):
        self.adapter = adapter
        self.url = url
        self.start = start
        self.after = after
        self.clicks = 0
        self.fills = []
        self.document_post_urls = ()

    @asynccontextmanager
    async def session(self, *, proxy_url=None):
        yield self

    async def navigate(self, url):
        assert url == self.url
        return await self.snapshot()

    async def snapshot(self, selectors=()):
        if self.clicks and self.after == "exception":
            raise BrowserError("fixture failure with secret http://u:pw@proxy")
        name = self.after if self.clicks else self.start
        html = site_fixture(self.adapter.metadata.identifier, name + ".html")
        return BrowserEvidence(self.url, "", (), bool(self.clicks), html)

    async def fill(self, selector, value):
        self.fills.append((selector, value))

    async def click(self, selector, *, document_post_urls=()):
        assert selector == self.adapter.recipe.submit
        self.document_post_urls = document_post_urls
        self.clicks += 1


@pytest.mark.parametrize("index,adapter", list(enumerate(PRIORITY_ADAPTERS)))
def test_url_and_pure_evidence(index, adapter):
    assert adapter.parse_url(URLS[index]).canonical_url == URLS[index]
    for name, expected in [
        ("form", "ready"),
        ("manual", "manual"),
        ("cooldown", "cooldown"),
        ("error", "error"),
    ]:
        html = site_fixture(adapter.metadata.identifier, name + ".html")
        assert adapter.assess(html, submitted=False).state == expected
    success = site_fixture(adapter.metadata.identifier, "success.html")
    assert adapter.assess(success, submitted=False).state == "cooldown"
    assert adapter.assess(success, submitted=True).state == "success"
    assert (
        adapter.assess("<body>Welcome</body>", submitted=True).state
        == "unknown"
    )
    with pytest.raises(ValueError):
        adapter.parse_url(URLS[index].replace("https://", "https://u:p@"))
    with pytest.raises(ValueError):
        adapter.parse_url("https://evil.example/123")


@pytest.mark.parametrize(
    "path",
    (
        "/serveur/123",
        "/serveur/123/",
        "/serveur/123/voter",
        "/serveur/123/voter/?source=listing#vote",
    ),
)
def test_vote_fr_numeric_urls_share_identity(path):
    parsed = PRIORITY_ADAPTERS[3].parse_url(
        f"https://serveur-minecraft-vote.fr{path}"
    )
    assert parsed.external_id == "123"
    assert parsed.canonical_url == URLS[3]


@pytest.mark.parametrize(
    "path",
    (
        "/serveur",
        "/serveur/example/voter",
        "/serveur/123/vote",
        "/serveur/123/voter/extra",
        "/serveur/123/edit",
    ),
)
def test_vote_fr_rejects_unrecognized_numeric_paths(path):
    with pytest.raises(ValueError):
        PRIORITY_ADAPTERS[3].parse_url(
            f"https://serveur-minecraft-vote.fr{path}"
        )


def test_vote_fr_retains_legacy_slug_url():
    url = "https://serveur-minecraft-vote.fr/serveurs/example.123/vote"
    parsed = PRIORITY_ADAPTERS[3].parse_url(url)
    assert parsed.canonical_url == url
    assert parsed.external_id == "example.123"


@pytest.mark.parametrize("index,adapter", list(enumerate(PRIORITY_ADAPTERS)))
async def test_success_requires_one_submission(index, adapter):
    browser = FakeBrowser(adapter, URLS[index])
    result = await adapter.vote(context_for(adapter, index, browser))
    assert result.status is VoteStatus.SUCCESS
    assert browser.clicks == 1
    assert browser.fills == [(adapter.recipe.nickname, "Player")]


@pytest.mark.parametrize("state", ["cooldown", "manual", "success", "error"])
@pytest.mark.parametrize("index,adapter", list(enumerate(PRIORITY_ADAPTERS)))
async def test_preexisting_outcome_never_submits(index, adapter, state):
    browser = FakeBrowser(adapter, URLS[index], start=state)
    result = await adapter.vote(context_for(adapter, index, browser))
    assert result.status is not VoteStatus.SUCCESS
    assert browser.clicks == 0


@pytest.mark.parametrize("index,adapter", list(enumerate(PRIORITY_ADAPTERS)))
async def test_uncertain_submission_is_not_retryable(index, adapter):
    browser = FakeBrowser(adapter, URLS[index], after="exception")
    result = await adapter.vote(context_for(adapter, index, browser))
    assert result.status is VoteStatus.SITE_ERROR
    assert result.error_code == "unconfirmed_submission"
    assert not result.retryable
    assert "pw" not in result.message
    assert browser.clicks == 1


@pytest.mark.parametrize("index,adapter", list(enumerate(PRIORITY_ADAPTERS)))
async def test_post_submission_verification_keeps_outcome_uncertain(
    index, adapter
):
    browser = FakeBrowser(adapter, URLS[index], after="manual")
    result = await adapter.vote(context_for(adapter, index, browser))
    assert result.status is VoteStatus.MANUAL_ACTION_REQUIRED
    assert result.error_code == "unconfirmed_submission"
    assert browser.clicks == 1


@pytest.mark.parametrize("index,adapter", list(enumerate(PRIORITY_ADAPTERS)))
async def test_inspection_and_missing_configuration(index, adapter):
    browser = FakeBrowser(adapter, URLS[index])
    context = context_for(adapter, index, browser)
    result = await adapter.inspect(context)
    assert result.status is InspectionStatus.COMPLETED
    assert not browser.fills and not browser.clicks
    missing = replace(context, project=replace(context.project, nickname=None))
    assert (
        await adapter.vote(missing)
    ).status is VoteStatus.CONFIGURATION_ERROR
    assert (
        await adapter.inspect(replace(context, browser=None))
    ).status is InspectionStatus.CONFIGURATION_ERROR


def test_cooldown_details_and_verified_subscriber():
    top, prive, _, vote = PRIORITY_ADAPTERS
    assert top.assess(
        site_fixture("top-games-net", "cooldown.html"), submitted=False
    ).delay == timedelta(hours=1, minutes=12, seconds=5)
    iso = prive.assess(
        site_fixture("serveur-prive-net", "cooldown.html"), submitted=False
    )
    assert iso.eligible_at == datetime(2099, 10, 13, 10, 30, tzinfo=UTC)
    verified = (
        site_fixture("serveur-prive-net", "manual.html")
        + '<input class="mtcaptcha-verifiedtoken" value="operator-token">'
    )
    assert prive.assess(verified, submitted=False).state == "ready"
    error = (
        '<div class="ajax-msg"><div class="message-danger">'
        "Vous avez déjà voté. Prochain vote dans 54 minutes 23 secondes"
        "</div></div>"
    )
    assert prive.assess(error, submitted=True).delay == timedelta(
        minutes=54, seconds=23
    )
    assert vote.assess(
        site_fixture("serveur-minecraft-vote-fr", "cooldown.html"),
        submitted=True,
    ).delay == timedelta(hours=1, minutes=2, seconds=3)
    assert duration("1h 30m") == timedelta(minutes=90)
    assert duration("no timer") is None


@pytest.mark.parametrize("adapter", PRIORITY_ADAPTERS)
@pytest.mark.parametrize("submitted", [False, True])
def test_challenge_title_survives_hidden_snapshot_metadata(adapter, submitted):
    html = site_fixture("serveur-prive-net", "challenge-snapshot.html")
    assert adapter.assess(html, submitted=submitted).state == "manual"


@pytest.mark.parametrize("adapter", PRIORITY_ADAPTERS)
@pytest.mark.parametrize("outcome", ["success", "error", "cooldown"])
def test_document_metadata_does_not_expose_hidden_outcomes(adapter, outcome):
    hidden = site_fixture(adapter.metadata.identifier, outcome + ".html")
    html = (
        "<html><head hidden><title hidden>Vote</title></head>"
        f"<body><div hidden>{hidden}</div></body></html>"
    )
    assert adapter.assess(html, submitted=True).state == "unknown"
