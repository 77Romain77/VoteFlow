from contextlib import asynccontextmanager
from datetime import UTC, datetime

import pytest

from avr.adapters.sites import default_registry
from avr.adapters.sites.mock import MockDirectAdapter
from avr.browser.client import BrowserEvidence
from avr.domain.enums import (
    InspectionStatus,
    ProjectExecutionState,
    VoteStatus,
)
from avr.domain.errors import TransportError, UnsupportedSiteError
from avr.domain.models import ProjectData, VoteContext
from avr.http.client import HttpResponse

NOW = datetime(2026, 1, 1, tzinfo=UTC)
PROJECT = ProjectData(
    "p",
    "mock-direct",
    "https://mock.avr.test/projects/abc",
    "abc",
    None,
    True,
    1,
    None,
    None,
    ProjectExecutionState.READY,
    0,
    None,
)


class Http:
    def __init__(self, response: HttpResponse | Exception):
        self.response = response

    async def request(self, *args: object, **kwargs: object) -> HttpResponse:
        if isinstance(self.response, Exception):
            raise self.response
        return self.response


class Browser:
    def __init__(
        self,
        manual: bool,
        *,
        action: bool = False,
        success: bool = False,
        failure: bool = False,
        text: str = "page loaded",
    ):
        self.manual = manual
        self.action = action
        self.success = success
        self.failure = failure
        self.text = text

    @asynccontextmanager
    async def session(self, **kwargs: object):
        yield self

    async def navigate(self, url: str) -> BrowserEvidence:
        text = "captcha" if self.manual else self.text
        return BrowserEvidence("x", text, (), self.action)


def test_url_parsing_and_registry() -> None:
    registry = default_registry()
    assert [x.metadata.identifier for x in registry.all()] == [
        "ark-servers-net",
        "craftlist-org",
        "mclist-io",
        "mcserver-list-eu",
        "mctop-su",
        "minecraft-server-list-com",
        "minecraftiplist-com",
        "minecraftservers-org",
        "minecraftsurvivalservers-net",
        "mock-direct",
        "rust-servers-net",
        "serverpact-com",
        "serveur-minecraft-com",
        "serveur-minecraft-vote-fr",
        "serveur-prive-net",
        "top-games-net",
        "topcraft-ru",
        "topg-org",
        "topservers-com",
        "trackingservers-cloud",
    ]
    adapter, parsed = registry.recognize(
        "https://www.minecraftservers.org/vote/25531"
    )
    assert (
        adapter.metadata.identifier == "minecraftservers-org"
        and parsed.external_id == "25531"
    )
    assert (
        MockDirectAdapter()
        .parse_url("https://mock.avr.test/projects/a")
        .external_id
        == "a"
    )
    for url in ("bad", "https://minecraftservers.org/vote/nope"):
        with pytest.raises((ValueError, UnsupportedSiteError)):
            registry.recognize(url)
    with pytest.raises(UnsupportedSiteError):
        registry.get("no")


@pytest.mark.asyncio
async def test_direct_results() -> None:
    adapter = MockDirectAdapter()
    assert (
        await adapter.inspect(VoteContext(PROJECT, NOW))
    ).status is InspectionStatus.COMPLETED
    assert (
        await adapter.vote(VoteContext(PROJECT, NOW))
    ).status is VoteStatus.CONFIGURATION_ERROR
    ok = await adapter.vote(
        VoteContext(PROJECT, NOW, Http(HttpResponse(200, "accepted", "x", {})))
    )
    assert (
        ok.status is VoteStatus.SUCCESS
        and adapter.calculate_next_vote(ok, now=NOW) is not None
    )
    rejected = await adapter.vote(
        VoteContext(PROJECT, NOW, Http(HttpResponse(400, "no", "x", {})))
    )
    assert rejected.status is VoteStatus.SITE_ERROR
    failed = await adapter.vote(
        VoteContext(PROJECT, NOW, Http(TransportError("offline")))
    )
    assert failed.status is VoteStatus.NETWORK_ERROR and failed.retryable


def test_duplicate_adapter_identifier_is_rejected() -> None:
    from avr.adapters.registry import AdapterRegistry
    from avr.domain.errors import DuplicateAdapterError

    adapter = MockDirectAdapter()
    with pytest.raises(
        DuplicateAdapterError, match="MockDirectAdapter conflicts"
    ):
        AdapterRegistry((adapter, adapter))
