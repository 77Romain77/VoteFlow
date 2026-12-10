from contextlib import asynccontextmanager
from dataclasses import replace
from datetime import UTC, datetime, timedelta

import pytest

from avr.adapters.families.path_browser import (
    BrowserSiteConfig,
    PathBrowserAdapter,
    parse_relative_cooldown,
)
from avr.adapters.sites.browser_catalog import CRAFTLIST, MCTOP, TOPCRAFT
from avr.adapters.sites.mcserver_list import McServerListAdapter
from avr.adapters.sites.serverpact import (
    ServerPactAdapter,
    assess_serverpact_html,
)
from avr.domain.enums import VoteStatus
from avr.domain.models import ProjectData, VoteContext
from avr.http.client import HttpResponse
from tests.helpers import site_fixture

NOW = datetime(2026, 7, 1, tzinfo=UTC)


class FixtureHttp:
    def __init__(self, body: str, status: int = 200) -> None:
        self.body = body
        self.status = status
        self.requested_url = ""

    async def request(
        self, method: str, url: str, **kwargs: object
    ) -> HttpResponse:
        self.requested_url = url
        return HttpResponse(self.status, self.body, url, {})


def project(nickname: str | None = "Player Name") -> ProjectData:
    """Create a direct adapter project without persistence side effects."""
    from avr.domain.enums import ProjectExecutionState

    return ProjectData(
        "id",
        "mcserver-list-eu",
        "https://mcserver-list.eu/hlasovat/416",
        "416",
        nickname,
        True,
        100,
        None,
        None,
        ProjectExecutionState.READY,
        0,
        None,
    )


@pytest.mark.parametrize(
    ("adapter", "url", "identifier"),
    [
        (TOPCRAFT, "https://topcraft.club/servers/10496/vote/", "10496"),
        (MCTOP, "https://mctop.su/servers/5231/", "5231"),
        (CRAFTLIST, "https://craftlist.org/basicland", "basicland"),
        (
            ServerPactAdapter(),
            "https://www.serverpact.com/vote-26492123",
            "26492123",
        ),
        (
            McServerListAdapter(),
            "https://mcserver-list.eu/hlasovat/416",
            "416",
        ),
    ],
)
def test_real_url_parsers(adapter: object, url: str, identifier: str) -> None:
    assert adapter.parse_url(url).external_id == identifier
    with pytest.raises(ValueError):
        adapter.parse_url("https://unrelated.invalid/value")


def test_first_batch_canonicalization_and_strict_paths() -> None:
    topcraft_ru = TOPCRAFT.parse_url("https://topcraft.ru/servers/10496/")
    topcraft_club = TOPCRAFT.parse_url(
        "https://topcraft.club/servers/10496/vote/"
    )
    assert topcraft_ru == topcraft_club
    assert (
        topcraft_ru.canonical_url
        == "https://topcraft.club/servers/10496/vote/"
    )
    assert MCTOP.parse_url(
        "https://mctop.su/servers/5231"
    ).canonical_url.endswith("/5231/vote/")
    with pytest.raises(ValueError):
        MCTOP.parse_url("https://mctop.su/unrelated/5231")
    first = CRAFTLIST.parse_url("https://craftlist.org/basicland")
    second = CRAFTLIST.parse_url("https://craftlist.org/basicland/")
    assert first == second


def test_fixture_cooldown_parser() -> None:
    assert parse_relative_cooldown(
        site_fixture("topcraft", "cooldown.html")
    ) == timedelta(hours=12)
    assert parse_relative_cooldown("<p>eligible</p>") is None


@pytest.mark.parametrize(
    ("fixture", "status"),
    [
        ("success.html", VoteStatus.SUCCESS),
        ("cooldown.html", VoteStatus.NOT_DUE),
        ("verification.html", VoteStatus.MANUAL_ACTION_REQUIRED),
        ("failure.html", VoteStatus.SITE_ERROR),
    ],
)
def test_serverpact_pure_assessment(fixture: str, status: VoteStatus) -> None:
    result = assess_serverpact_html(
        site_fixture("serverpact", fixture), now=NOW
    )
    assert result.status is status
    if status is VoteStatus.NOT_DUE:
        assert result.next_eligible_at == NOW + timedelta(hours=12)


@pytest.mark.asyncio
async def test_serverpact_runtime_remains_manual_only() -> None:
    serverpact_project = replace(
        project(),
        adapter_id="serverpact-com",
        source_url="https://www.serverpact.com/vote-26492123",
        external_id="26492123",
    )
    result = await ServerPactAdapter().vote(
        VoteContext(serverpact_project, NOW)
    )
    assert result.status is VoteStatus.MANUAL_ACTION_REQUIRED


@pytest.mark.asyncio
async def test_mcserver_list_requires_explicit_api_success() -> None:
    success = FixtureHttp(site_fixture("mcserver_list", "success.json"))
    adapter = McServerListAdapter()
    result = await adapter.vote(VoteContext(project(), NOW, http=success))
    assert result.status is VoteStatus.SUCCESS
    assert success.requested_url.endswith("/416/Player%20Name")

    encoded = FixtureHttp(site_fixture("mcserver_list", "success.json"))
    encoded_project = replace(
        project("A/B @Player"), external_id="id/with space"
    )
    result = await adapter.vote(
        VoteContext(encoded_project, NOW, http=encoded)
    )
    assert result.status is VoteStatus.SUCCESS
    assert encoded.requested_url.endswith(
        "/id%2Fwith%20space/A%2FB%20%40Player"
    )

    cooldown = FixtureHttp(site_fixture("mcserver_list", "cooldown.json"))
    result = await adapter.vote(VoteContext(project(), NOW, http=cooldown))
    assert result.status is VoteStatus.NOT_DUE
    assert result.next_eligible_at == NOW + timedelta(hours=2)

    ambiguous = FixtureHttp('{"data": {}}')
    assert (
        await adapter.vote(VoteContext(project(), NOW, http=ambiguous))
    ).status is VoteStatus.SITE_ERROR
    malformed = FixtureHttp("not-json")
    assert (
        await adapter.vote(VoteContext(project(), NOW, http=malformed))
    ).status is VoteStatus.SITE_ERROR
    unsupported_status = FixtureHttp('{"data":{"status":"maybe"}}')
    assert (
        await adapter.vote(
            VoteContext(project(), NOW, http=unsupported_status)
        )
    ).status is VoteStatus.SITE_ERROR
    calls_before = success.requested_url
    assert (
        await adapter.vote(VoteContext(project(None), NOW, http=success))
    ).status is VoteStatus.CONFIGURATION_ERROR
    assert success.requested_url == calls_before


class FixtureBrowser:
    def __init__(
        self,
        *,
        manual: bool = False,
        action: bool = False,
        success: bool = False,
        failure: bool = False,
        text: str = "Vote accepted",
    ) -> None:
        self.manual = manual
        self.action = action
        self.success = success
        self.failure = failure
        self.text = text

    @asynccontextmanager
    async def session(self, **kwargs: object):
        yield self

    async def navigate(self, url: str):
        from avr.browser.client import BrowserEvidence

        return BrowserEvidence(
            "https://topcraft.club/servers/10496/vote/",
            "captcha" if self.manual else self.text,
            (),
            self.action,
        )


@pytest.mark.asyncio
async def test_path_browser_requires_action_and_site_evidence() -> None:
    browser_project = ProjectData(
        "id",
        "topcraft-ru",
        "https://topcraft.club/servers/10496/vote/",
        "10496",
        "Player",
        True,
        100,
        None,
        None,
        project().execution_state,
        0,
        None,
    )
    loaded = await TOPCRAFT.vote(
        VoteContext(browser_project, NOW, browser=FixtureBrowser())
    )
    assert loaded.status is VoteStatus.SKIPPED
    still_unsupported = await TOPCRAFT.vote(
        VoteContext(
            browser_project,
            NOW,
            browser=FixtureBrowser(action=True, success=True),
        )
    )
    assert still_unsupported.status is VoteStatus.SKIPPED
    manual = await TOPCRAFT.vote(
        VoteContext(browser_project, NOW, browser=FixtureBrowser(manual=True))
    )
    assert manual.status is VoteStatus.MANUAL_ACTION_REQUIRED


@pytest.mark.asyncio
async def test_path_family_requires_configured_site_specific_evidence() -> (
    None
):
    configured = PathBrowserAdapter(
        BrowserSiteConfig(
            identifier="fixture-only",
            name="Fixture Only",
            domains=("fixture.invalid",),
            path_pattern=r"/server/(?P<id>[^/]+)",
            canonical_template="https://fixture.invalid/server/{id}",
            cooldown=timedelta(hours=1),
            success_marker="fixture-specific accepted code 42",
            failure_marker="fixture-specific rejected code 17",
        )
    )
    configured_project = ProjectData(
        "id",
        "fixture-only",
        "https://fixture.invalid/server/1",
        "1",
        "Player",
        True,
        100,
        None,
        None,
        project().execution_state,
        0,
        None,
    )
    generic = await configured.vote(
        VoteContext(
            configured_project,
            NOW,
            browser=FixtureBrowser(action=True, success=True, text="success"),
        )
    )
    assert generic.status is VoteStatus.SKIPPED
    success = await configured.vote(
        VoteContext(
            configured_project,
            NOW,
            browser=FixtureBrowser(
                action=True,
                success=True,
                text="Fixture-specific accepted code 42",
            ),
        )
    )
    assert success.status is VoteStatus.SUCCESS
    failure = await configured.vote(
        VoteContext(
            configured_project,
            NOW,
            browser=FixtureBrowser(
                action=True,
                failure=True,
                text="Fixture-specific rejected code 17",
            ),
        )
    )
    assert failure.status is VoteStatus.SITE_ERROR
