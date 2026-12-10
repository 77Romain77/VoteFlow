"""Non-mutating inspection contracts for every executable adapter."""

from contextlib import asynccontextmanager
from datetime import UTC, datetime

import pytest

from avr.adapters.sites import default_registry
from avr.adapters.sites.browser_execution import MC_LIST, MINECRAFT_SERVER_LIST
from avr.adapters.sites.task_six import (
    MINECRAFT_IP_LIST,
    SURVIVAL_SERVERS,
    TRACKING_SERVERS,
)
from avr.browser.client import BrowserEvidence
from avr.domain.enums import InspectionStatus, ProjectExecutionState
from avr.domain.errors import TransportError
from avr.domain.models import ProjectData, VoteContext
from avr.http.client import HttpResponse

NOW = datetime(2026, 8, 30, tzinfo=UTC)
BROWSERS = (
    MINECRAFT_SERVER_LIST,
    MC_LIST,
    MINECRAFT_IP_LIST,
    TRACKING_SERVERS,
    SURVIVAL_SERVERS,
)


def project(adapter):
    external = (
        "fixture-42"
        if adapter in (MINECRAFT_IP_LIST, TRACKING_SERVERS)
        else "42"
    )
    parsed = adapter.parse_url(
        adapter.metadata.url_patterns[0].format(id=external)
    )
    return ProjectData(
        "p",
        adapter.metadata.identifier,
        parsed.canonical_url,
        parsed.external_id,
        "Player",
        False,
        1,
        NOW,
        NOW,
        ProjectExecutionState.MANUAL_ACTION_REQUIRED,
        7,
        None,
    )


def controls(adapter):
    if adapter is MINECRAFT_SERVER_LIST:
        return ("#ignnn", "#voteButton")
    if adapter is MC_LIST:
        return ("#nickname", "#submit")
    return (adapter.workflow.nickname, adapter.workflow.submit)


class BrowserSession:
    def __init__(self, evidence):
        self.evidence = evidence
        self.calls = []

    async def navigate(self, url):
        self.calls.append(("navigate", url))
        return self.evidence

    async def snapshot(self, selectors=()):
        self.calls.append(("snapshot", selectors))
        return self.evidence

    async def fill(self, selector, value):
        self.calls.append(("fill", selector))

    async def click(self, selector):
        self.calls.append(("click", selector))

    async def wait_for_any(self, selectors):
        self.calls.append(("wait", selectors))
        return self.evidence


class Browser:
    def __init__(self, session):
        self.item = session
        self.proxies = []

    @asynccontextmanager
    async def session(self, *, proxy_url=None):
        self.proxies.append(proxy_url)
        yield self.item


@pytest.mark.asyncio
@pytest.mark.parametrize("adapter", BROWSERS)
async def test_browser_inspection_is_navigation_and_snapshot_only(adapter):
    item = project(adapter)
    session = BrowserSession(
        BrowserEvidence(item.source_url, "Vote form", controls(adapter), False)
    )
    browser = Browser(session)
    result = await adapter.inspect(
        VoteContext(item, NOW, browser=browser, proxy_url="http://fixed:9")
    )
    assert result.status is InspectionStatus.COMPLETED
    assert [call[0] for call in session.calls] == ["navigate", "snapshot"]
    assert browser.proxies == ["http://fixed:9"]


@pytest.mark.asyncio
@pytest.mark.parametrize("adapter", BROWSERS)
async def test_browser_inspection_classifies_safety_evidence(adapter):
    item = project(adapter)
    for text, selectors, url, expected in (
        ("generic text", (), item.source_url, InspectionStatus.SITE_CHANGED),
        (
            "CAPTCHA",
            (),
            item.source_url,
            InspectionStatus.MANUAL_ACTION_REQUIRED,
        ),
        (
            "Vote form",
            controls(adapter),
            "https://evil.example/vote",
            InspectionStatus.SITE_CHANGED,
        ),
    ):
        session = BrowserSession(BrowserEvidence(url, text, selectors, False))
        result = await adapter.inspect(
            VoteContext(item, NOW, browser=Browser(session))
        )
        assert result.status is expected
        assert not {"fill", "click", "wait"} & {
            call[0] for call in session.calls
        }


@pytest.mark.asyncio
@pytest.mark.parametrize("adapter", (MINECRAFT_SERVER_LIST, MC_LIST))
async def test_task_five_inspection_requires_exact_canonical_destination(
    adapter,
):
    item = project(adapter)
    canonical = item.source_url
    other_id = canonical.replace(f"/{item.external_id}/", "/99/")
    suffix = canonical.rstrip("/") + "/unexpected"
    query = canonical + "?source=unexpected"
    fragment = canonical + "#unexpected"
    port = canonical.replace(
        adapter.metadata.domains[0], f"{adapter.metadata.domains[0]}:443"
    )
    credentials = canonical.replace("https://", "https://operator:secret@")
    cross_origin = canonical.replace(
        adapter.metadata.domains[0], "example.invalid"
    )

    accepted = BrowserSession(
        BrowserEvidence(canonical, "Vote form", controls(adapter), False)
    )
    result = await adapter.inspect(
        VoteContext(item, NOW, browser=Browser(accepted))
    )
    assert result.status is InspectionStatus.COMPLETED

    for destination in (
        suffix,
        other_id,
        query,
        fragment,
        port,
        credentials,
        cross_origin,
    ):
        session = BrowserSession(
            BrowserEvidence(destination, "Vote form", controls(adapter), False)
        )
        result = await adapter.inspect(
            VoteContext(item, NOW, browser=Browser(session))
        )
        assert result.status is InspectionStatus.SITE_CHANGED
        assert [call[0] for call in session.calls] == ["navigate"]


class HttpSession:
    def __init__(self, response):
        self.response = response
        self.methods = []

    async def request(self, method, url, *, data=None):
        self.methods.append(method)
        if isinstance(self.response, Exception):
            raise self.response
        return self.response


class Http:
    def __init__(self, session):
        self.item = session
        self.proxies = []

    @asynccontextmanager
    async def session(self, *, proxy_url=None):
        self.proxies.append(proxy_url)
        yield self.item


@pytest.mark.asyncio
@pytest.mark.parametrize("identifier", ("ark-servers-net", "rust-servers-net"))
async def test_listforge_inspection_gets_once_and_never_posts(identifier):
    adapter = default_registry().get(identifier)
    item = project(adapter)
    action = f"/server/{item.external_id}/vote"
    html = (
        f'<form data-listforge-vote="true" action="{action}">'
        '<input name="csrf_token" value="token"><input name="player"></form>'
    )
    session = HttpSession(HttpResponse(200, html, item.source_url, {}))
    http = Http(session)
    result = await adapter.inspect(
        VoteContext(item, NOW, http=http, proxy_url="socks5://fixed:9")
    )
    assert result.status is InspectionStatus.COMPLETED
    assert session.methods == ["GET"]
    assert http.proxies == ["socks5://fixed:9"]


@pytest.mark.asyncio
async def test_direct_vote_get_is_never_called_for_unsupported_inspection():
    adapter = default_registry().get("mcserver-list-eu")
    item = project(adapter)
    session = HttpSession(AssertionError("mutation endpoint called"))
    result = await adapter.inspect(VoteContext(item, NOW, http=Http(session)))
    assert result.status is InspectionStatus.UNSUPPORTED
    assert session.methods == []


@pytest.mark.asyncio
async def test_listforge_transport_errors_are_structured():
    adapter = default_registry().get("ark-servers-net")
    item = project(adapter)
    result = await adapter.inspect(
        VoteContext(
            item, NOW, http=Http(HttpSession(TransportError("offline")))
        )
    )
    assert result.status is InspectionStatus.NETWORK_ERROR


@pytest.mark.asyncio
async def test_pre_action_not_due_is_structured():
    adapter = TRACKING_SERVERS
    item = project(adapter)
    evidence = BrowserEvidence(
        item.source_url,
        "You must wait until tomorrow",
        (adapter.workflow.failure,),
        False,
    )
    result = await adapter.inspect(
        VoteContext(item, NOW, browser=Browser(BrowserSession(evidence)))
    )
    assert result.status is InspectionStatus.NOT_DUE


@pytest.mark.asyncio
async def test_missing_inspection_configuration_is_structured():
    adapter = MC_LIST
    item = project(adapter)
    no_nickname = ProjectData(
        item.id,
        item.adapter_id,
        item.source_url,
        item.external_id,
        None,
        item.enabled,
        item.priority,
        item.next_eligible_at,
        item.next_attempt_at,
        item.execution_state,
        item.consecutive_failures,
        item.proxy_profile_id,
    )
    assert (
        await adapter.inspect(VoteContext(no_nickname, NOW))
    ).status is InspectionStatus.CONFIGURATION_ERROR
