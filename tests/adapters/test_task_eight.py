"""Task #8 historical-evidence maturity and bounded browser tests."""

from contextlib import asynccontextmanager
from datetime import UTC, datetime, timedelta
from urllib.parse import urlsplit, urlunsplit

import pytest

from avr.adapters.sites import default_registry
from avr.adapters.sites.browser_catalog import CRAFTLIST, MCTOP, TOPCRAFT
from avr.adapters.sites.second_batch import TOP_SERVERS
from avr.adapters.sites.task_eight import (
    MINECRAFT_SERVERS,
    TOPG,
    assess_task_eight_fixture,
)
from avr.adapters.sites.topg import TOPG as CANONICAL_TOPG
from avr.adapters.sites.topg import TopGAdapter
from avr.browser.client import BrowserEvidence
from avr.domain.enums import (
    InspectionStatus,
    MigrationMaturity,
    ProjectExecutionState,
    VoteStatus,
)
from avr.domain.models import ProjectData, VoteContext
from tests.helpers import site_fixture

NOW = datetime(2026, 8, 30, tzinfo=UTC)


class Session:
    def __init__(
        self, evidence: list[BrowserEvidence], *, fail_click: bool = False
    ) -> None:
        self.evidence = iter(evidence)
        self.calls: list[tuple[str, object]] = []
        self.fail_click = fail_click

    async def navigate(self, url: str) -> BrowserEvidence:
        self.calls.append(("navigate", url))
        return next(self.evidence)

    async def snapshot(
        self, selectors: tuple[str, ...] = ()
    ) -> BrowserEvidence:
        self.calls.append(("snapshot", selectors))
        return next(self.evidence)

    async def fill(self, selector: str, value: str) -> None:
        self.calls.append(("fill", (selector, value)))

    async def click(self, selector: str) -> None:
        self.calls.append(("click", selector))
        if self.fail_click:
            raise RuntimeError("ambiguous dispatch")

    async def wait_for_any(
        self, selectors: tuple[str, ...]
    ) -> BrowserEvidence:
        self.calls.append(("wait", selectors))
        return next(self.evidence)


class Browser:
    def __init__(self, session: Session) -> None:
        self.item = session
        self.proxies: list[str | None] = []

    @asynccontextmanager
    async def session(self, *, proxy_url: str | None = None):
        self.proxies.append(proxy_url)
        yield self.item


class ExplodingBrowser:
    def session(self, *, proxy_url: str | None = None):
        raise AssertionError("browser must not be opened")


def project(adapter, nickname: str | None = "Player") -> ProjectData:
    identifier = (
        "server-42"
        if adapter is TOPG
        else ("game.42" if adapter is TOP_SERVERS else "42")
    )
    if adapter is TOPG:
        url = f"https://topg.org/minecraft-servers/{identifier}"
    else:
        url = adapter.metadata.url_patterns[0].format(id=identifier)
    parsed = adapter.parse_url(url)
    return ProjectData(
        "p",
        adapter.metadata.identifier,
        parsed.canonical_url,
        parsed.external_id,
        nickname,
        True,
        1,
        None,
        None,
        ProjectExecutionState.READY,
        0,
        None,
    )


def form_selectors(adapter) -> tuple[str, ...]:
    if adapter is MINECRAFT_SERVERS:
        return ("#vote-form #username", '#vote-form button[type="submit"]')
    if adapter is TOPG:
        return ("#vote", "#game_user", "#submit")
    return tuple(adapter._required)


def test_task_eight_maturity_decisions() -> None:
    registry = default_registry()
    expected = {
        "topcraft-ru": MigrationMaturity.FIXTURE_VALIDATED,
        "mctop-su": MigrationMaturity.FIXTURE_VALIDATED,
        "craftlist-org": MigrationMaturity.MANUAL_ONLY,
        "minecraftservers-org": MigrationMaturity.EXECUTABLE,
        "topg-org": MigrationMaturity.EXECUTABLE,
        "topservers-com": MigrationMaturity.FIXTURE_VALIDATED,
    }
    assert {
        key: registry.get(key).metadata.migration_maturity for key in expected
    } == expected


def test_canonical_imports_and_registry_are_authoritative() -> None:
    registry = default_registry()
    from avr.adapters.sites.mock import MinecraftServersBrowserAdapter

    for direct, registered, expected_type in (
        (CANONICAL_TOPG, registry.get("topg-org"), TopGAdapter),
        (
            MINECRAFT_SERVERS,
            registry.get("minecraftservers-org"),
            MinecraftServersBrowserAdapter,
        ),
    ):
        assert direct is registered
        assert isinstance(direct, expected_type)
        assert direct.metadata.identifier == registered.metadata.identifier
        assert (
            direct.metadata.migration_maturity
            is registered.metadata.migration_maturity
        )
        assert direct.metadata.capabilities == registered.metadata.capabilities


@pytest.mark.parametrize(
    ("identifier", "directory", "states"),
    (
        (
            "minecraftservers-org",
            "minecraftservers_org",
            {
                "eligible.html": "eligible",
                "success.html": "success",
                "failure.html": "failure",
                "cooldown.html": "not_due",
                "verification.html": "manual",
            },
        ),
        (
            "topg-org",
            "topg_org",
            {
                "form.html": "eligible",
                "success.html": "success",
                "cooldown.html": "not_due",
                "verification.html": "manual",
                "hcaptcha.html": "manual",
                "login.html": "manual",
                "social_auth.html": "manual",
            },
        ),
        (
            "topcraft-ru",
            "topcraft",
            {
                "form.html": "eligible",
                "cooldown.html": "not_due",
                "verification.html": "manual",
            },
        ),
        (
            "mctop-su",
            "mctop",
            {
                "form.html": "eligible",
                "cooldown.html": "not_due",
                "verification.html": "manual",
            },
        ),
        (
            "craftlist-org",
            "craftlist",
            {
                "form.html": "eligible",
                "cooldown.html": "not_due",
                "verification.html": "manual",
            },
        ),
        (
            "topservers-com",
            "topservers_com",
            {
                "form.html": "eligible",
                "cooldown.html": "not_due",
                "verification.html": "manual",
                "success.html": "success",
                "failure.html": "failure",
            },
        ),
    ),
)
def test_minimized_historical_fixtures_are_consumed(
    identifier, directory, states
) -> None:
    for filename, expected in states.items():
        assert (
            assess_task_eight_fixture(
                identifier, site_fixture(directory, filename)
            )
            == expected
        )
    assert (
        assess_task_eight_fixture(identifier, "<p>already voted success</p>")
        == "unknown"
    )


@pytest.mark.parametrize(
    "adapter",
    (TOPCRAFT, MCTOP, CRAFTLIST, MINECRAFT_SERVERS, TOPG, TOP_SERVERS),
)
@pytest.mark.asyncio
async def test_all_six_inspections_are_read_only_and_exact(adapter) -> None:
    item = project(adapter)
    selectors = form_selectors(adapter)
    session = Session(
        [
            BrowserEvidence(item.source_url, "ordinary vote form", (), False),
            BrowserEvidence(
                item.source_url, "ordinary vote form", selectors, False
            ),
        ]
    )
    browser = Browser(session)
    result = await adapter.inspect(
        VoteContext(item, NOW, browser=browser, proxy_url="http://fixed:9")
    )
    assert result.status is InspectionStatus.COMPLETED
    assert [name for name, _ in session.calls] == ["navigate", "snapshot"]
    assert browser.proxies == ["http://fixed:9"]


@pytest.mark.parametrize("adapter", (MINECRAFT_SERVERS, TOPG))
@pytest.mark.asyncio
async def test_executable_order_and_exact_success(adapter) -> None:
    item = project(adapter)
    selectors = form_selectors(adapter)
    result_selector = (
        ".auth-msg" if adapter is MINECRAFT_SERVERS else ".alert.alert-success"
    )
    text = (
        "Vote recorded for this server"
        if adapter is MINECRAFT_SERVERS
        else "You voted successfully"
    )
    session = Session(
        [
            BrowserEvidence(item.source_url, "form", (), False),
            BrowserEvidence(item.source_url, "form", selectors, False),
            BrowserEvidence(item.source_url, text, (result_selector,), True),
        ]
    )
    browser = Browser(session)
    result = await adapter.vote(
        VoteContext(item, NOW, browser=browser, proxy_url="socks5://fixed:9")
    )
    assert result.status is VoteStatus.SUCCESS
    assert [name for name, _ in session.calls] == [
        "navigate",
        "snapshot",
        "fill",
        "click",
        "wait",
    ]
    assert browser.proxies == ["socks5://fixed:9"]


@pytest.mark.parametrize("adapter", (MINECRAFT_SERVERS, TOPG))
@pytest.mark.asyncio
async def test_success_requires_action_selector_and_exact_text(
    adapter,
) -> None:
    item = project(adapter)
    selectors = form_selectors(adapter)
    result_selector = (
        ".auth-msg" if adapter is MINECRAFT_SERVERS else ".alert.alert-success"
    )
    for text, matched, action in (
        ("Success", (result_selector,), True),
        ("You voted successfully", (), True),
        ("You voted successfully", (result_selector,), False),
    ):
        if adapter is MINECRAFT_SERVERS and text == "You voted successfully":
            text = "Vote recorded for this server"
        session = Session(
            [
                BrowserEvidence(item.source_url, "form", (), False),
                BrowserEvidence(item.source_url, "form", selectors, False),
                BrowserEvidence(item.source_url, text, matched, action),
            ]
        )
        assert (
            await adapter.vote(
                VoteContext(item, NOW, browser=Browser(session))
            )
        ).status is VoteStatus.SITE_ERROR


@pytest.mark.parametrize("adapter", (MINECRAFT_SERVERS, TOPG))
@pytest.mark.asyncio
async def test_manual_missing_nickname_and_ambiguity_stop_safely(
    adapter,
) -> None:
    no_nick = project(adapter, None)
    assert (
        await adapter.vote(VoteContext(no_nick, NOW))
    ).status is VoteStatus.CONFIGURATION_ERROR
    item = project(adapter)
    manual_selector = "#vote .h-captcha" if adapter is TOPG else ".auth-msg"
    session = Session(
        [
            BrowserEvidence(item.source_url, "form", (), False),
            BrowserEvidence(
                item.source_url,
                "CAPTCHA verification required",
                (*form_selectors(adapter), manual_selector),
                False,
            ),
        ]
    )
    assert (
        await adapter.vote(VoteContext(item, NOW, browser=Browser(session)))
    ).status is VoteStatus.MANUAL_ACTION_REQUIRED
    assert not {"fill", "click"} & {name for name, _ in session.calls}
    ambiguous = Session(
        [
            BrowserEvidence(item.source_url, "form", (), False),
            BrowserEvidence(
                item.source_url, "form", form_selectors(adapter), False
            ),
        ],
        fail_click=True,
    )
    assert (
        await adapter.vote(VoteContext(item, NOW, browser=Browser(ambiguous)))
    ).status is VoteStatus.SITE_ERROR
    assert [name for name, _ in ambiguous.calls].count("click") == 1


@pytest.mark.parametrize("adapter", (MINECRAFT_SERVERS, TOPG))
@pytest.mark.asyncio
async def test_unsafe_destinations_stop_before_mutation(adapter) -> None:
    item = project(adapter)
    for url in (
        item.source_url + "?x=1",
        item.source_url + "#wrong",
        item.source_url.replace("https://", "https://u:p@"),
        item.source_url.replace(
            adapter.metadata.domains[0], adapter.metadata.domains[0] + ":443"
        ),
        "https://example.invalid/vote/42",
    ):
        session = Session(
            [BrowserEvidence(url, "form", form_selectors(adapter), False)]
        )
        assert (
            await adapter.vote(
                VoteContext(item, NOW, browser=Browser(session))
            )
        ).status is VoteStatus.SITE_ERROR
        assert [name for name, _ in session.calls] == ["navigate"]


def unsafe_destinations(item: ProjectData) -> tuple[str, ...]:
    """Build credential, port, query, fragment, origin, and project
    violations.
    """
    parsed = urlsplit(item.source_url)
    other_path = parsed.path.replace(item.external_id, item.external_id + "9")
    return (
        urlunsplit(
            (
                parsed.scheme,
                "evil.invalid",
                parsed.path,
                parsed.query,
                parsed.fragment,
            )
        ),
        urlunsplit(
            (
                parsed.scheme,
                parsed.netloc,
                other_path,
                parsed.query,
                parsed.fragment,
            )
        ),
        urlunsplit(
            (
                parsed.scheme,
                f"user:secret@{parsed.netloc}",
                parsed.path,
                "",
                parsed.fragment,
            )
        ),
        urlunsplit(
            (
                parsed.scheme,
                f"{parsed.netloc}:443",
                parsed.path,
                "",
                parsed.fragment,
            )
        ),
        urlunsplit(
            (
                parsed.scheme,
                parsed.netloc,
                parsed.path,
                "source=bad",
                parsed.fragment,
            )
        ),
        urlunsplit((parsed.scheme, parsed.netloc, parsed.path, "", "wrong")),
    )


@pytest.mark.parametrize(
    "adapter",
    (TOPCRAFT, MCTOP, CRAFTLIST, MINECRAFT_SERVERS, TOPG, TOP_SERVERS),
)
@pytest.mark.asyncio
async def test_all_inspections_reject_every_unsafe_destination(
    adapter,
) -> None:
    item = project(adapter)
    for destination in unsafe_destinations(item):
        session = Session(
            [
                BrowserEvidence(
                    destination, "form", form_selectors(adapter), False
                )
            ]
        )
        result = await adapter.inspect(
            VoteContext(item, NOW, browser=Browser(session))
        )
        assert result.status is InspectionStatus.SITE_CHANGED
        assert [name for name, _ in session.calls] == ["navigate"]


@pytest.mark.parametrize(
    "adapter",
    (TOPCRAFT, MCTOP, CRAFTLIST, MINECRAFT_SERVERS, TOPG, TOP_SERVERS),
)
@pytest.mark.asyncio
async def test_all_inspections_require_controls_and_owned_status_container(
    adapter,
) -> None:
    item = project(adapter)
    missing = Session(
        [
            BrowserEvidence(item.source_url, "page", (), False),
            BrowserEvidence(item.source_url, "page", (), False),
        ]
    )
    assert (
        await adapter.inspect(VoteContext(item, NOW, browser=Browser(missing)))
    ).status is InspectionStatus.SITE_CHANGED
    not_due_text = {
        TOPCRAFT: "You already voted",
        MCTOP: "You already voted",
        CRAFTLIST: "Your next vote is possible later",
        MINECRAFT_SERVERS: (
            "You already voted; vote again in 2 hours, 3 minutes"
        ),
        TOPG: "You already voted; retry in 2 hour 3 min 4 sec",
        TOP_SERVERS: "You must wait until tomorrow",
    }[adapter]
    unrelated = Session(
        [
            BrowserEvidence(item.source_url, "page", (), False),
            BrowserEvidence(
                item.source_url, not_due_text, form_selectors(adapter), False
            ),
        ]
    )
    result = await adapter.inspect(
        VoteContext(item, NOW, browser=Browser(unrelated))
    )
    assert result.status is InspectionStatus.COMPLETED

    owned = {
        TOPCRAFT: "div.tooltip-inner",
        MCTOP: "div.tooltip-inner",
        CRAFTLIST: ".vote-status",
        MINECRAFT_SERVERS: ".auth-msg",
        TOPG: ".alert.alert-warning",
        TOP_SERVERS: "div.alert.alert-warning",
    }[adapter]
    due = Session(
        [
            BrowserEvidence(item.source_url, "page", (), False),
            BrowserEvidence(
                item.source_url,
                not_due_text,
                (*form_selectors(adapter), owned),
                False,
            ),
        ]
    )
    assert (
        await adapter.inspect(VoteContext(item, NOW, browser=Browser(due)))
    ).status is InspectionStatus.NOT_DUE


@pytest.mark.parametrize(
    "adapter",
    (TOPCRAFT, MCTOP, CRAFTLIST, MINECRAFT_SERVERS, TOPG, TOP_SERVERS),
)
@pytest.mark.asyncio
async def test_all_inspections_classify_manual_and_network_without_mutation(
    adapter,
) -> None:
    item = project(adapter)
    text = (
        "second anti-bot validation"
        if adapter is TOP_SERVERS
        else (
            "verification required"
            if adapter is TOPG
            else "CAPTCHA verification"
        )
    )
    manual = Session(
        [
            BrowserEvidence(item.source_url, "page", (), False),
            BrowserEvidence(
                item.source_url, text, form_selectors(adapter), False
            ),
        ]
    )
    result = await adapter.inspect(
        VoteContext(item, NOW, browser=Browser(manual))
    )
    assert result.status is InspectionStatus.MANUAL_ACTION_REQUIRED
    assert [name for name, _ in manual.calls] == ["navigate", "snapshot"]

    class NetworkSession(Session):
        async def navigate(self, url: str) -> BrowserEvidence:
            self.calls.append(("navigate", url))
            raise RuntimeError("offline")

    network = NetworkSession([])
    result = await adapter.inspect(
        VoteContext(item, NOW, browser=Browser(network))
    )
    assert result.status is InspectionStatus.NETWORK_ERROR
    assert [name for name, _ in network.calls] == ["navigate"]


@pytest.mark.asyncio
async def test_topg_hcaptcha_inspection_is_structurally_manual() -> None:
    item = project(TOPG)
    controls = (*form_selectors(TOPG), "#vote .h-captcha")
    session = Session(
        [
            BrowserEvidence(item.source_url, "page", (), False),
            BrowserEvidence(item.source_url, "ordinary form", controls, False),
        ]
    )
    result = await TOPG.inspect(
        VoteContext(item, NOW, browser=Browser(session))
    )
    assert result.status is InspectionStatus.MANUAL_ACTION_REQUIRED
    assert [name for name, _ in session.calls] == ["navigate", "snapshot"]


@pytest.mark.parametrize(
    ("text", "extra_selector"),
    (("ordinary form", "#vote .h-captcha"), ("Login to vote", "#vote")),
)
@pytest.mark.asyncio
async def test_topg_structural_challenge_and_login_stop_execution(
    text, extra_selector
) -> None:
    item = project(TOPG)
    session = Session(
        [
            BrowserEvidence(item.source_url, "page", (), False),
            BrowserEvidence(
                item.source_url,
                text,
                (*form_selectors(TOPG), extra_selector),
                False,
            ),
        ]
    )
    result = await TOPG.vote(VoteContext(item, NOW, browser=Browser(session)))
    assert result.status is VoteStatus.MANUAL_ACTION_REQUIRED
    assert [name for name, _ in session.calls] == ["navigate", "snapshot"]


@pytest.mark.parametrize("adapter", (MINECRAFT_SERVERS, TOPG))
@pytest.mark.asyncio
async def test_pre_action_not_due_stops_before_mutation(adapter) -> None:
    item = project(adapter)
    if adapter is TOPG:
        text = "You already voted; retry in 2 hour 3 min 4 sec"
        owned = ".alert.alert-warning"
        expected = timedelta(hours=2, minutes=3, seconds=4)
    else:
        text = (
            "You have already voted. You can vote aga"
            "in in 23 hours, 59 minutes."
        )
        owned = ".auth-msg"
        expected = timedelta(hours=23, minutes=59)
    session = Session(
        [
            BrowserEvidence(item.source_url, "page", (), False),
            BrowserEvidence(
                item.source_url, text, (*form_selectors(adapter), owned), False
            ),
        ]
    )
    result = await adapter.vote(
        VoteContext(item, NOW, browser=Browser(session))
    )
    assert result.status is VoteStatus.NOT_DUE
    assert result.detected_cooldown == expected
    assert result.next_eligible_at == NOW + expected
    assert [name for name, _ in session.calls] == ["navigate", "snapshot"]


@pytest.mark.asyncio
async def test_minecraftservers_not_due_without_duration() -> None:
    item = project(MINECRAFT_SERVERS)
    session = Session(
        [
            BrowserEvidence(item.source_url, "page", (), False),
            BrowserEvidence(
                item.source_url,
                "You have already voted",
                (*form_selectors(MINECRAFT_SERVERS), ".auth-msg"),
                False,
            ),
        ]
    )
    result = await MINECRAFT_SERVERS.vote(
        VoteContext(item, NOW, browser=Browser(session))
    )
    assert result.status is VoteStatus.NOT_DUE
    assert result.detected_cooldown is None
    assert result.next_eligible_at is None
    assert [name for name, _ in session.calls] == ["navigate", "snapshot"]


@pytest.mark.asyncio
async def test_missing_nickname_and_craftlist_manual_never_open_browser() -> (
    None
):
    missing = project(MINECRAFT_SERVERS, None)
    assert (
        await MINECRAFT_SERVERS.vote(
            VoteContext(missing, NOW, browser=ExplodingBrowser())
        )
    ).status is VoteStatus.CONFIGURATION_ERROR
    craftlist = project(CRAFTLIST)
    result = await CRAFTLIST.vote(
        VoteContext(craftlist, NOW, browser=ExplodingBrowser())
    )
    assert result.status is VoteStatus.MANUAL_ACTION_REQUIRED
    assert result.error_code == "manual_only"


@pytest.mark.asyncio
async def test_missing_controls_and_unsafe_post_action() -> None:
    for adapter in (MINECRAFT_SERVERS, TOPG):
        item = project(adapter)
        missing = Session(
            [
                BrowserEvidence(item.source_url, "page", (), False),
                BrowserEvidence(item.source_url, "page", (), False),
            ]
        )
        assert (
            await adapter.vote(
                VoteContext(item, NOW, browser=Browser(missing))
            )
        ).status is VoteStatus.SITE_ERROR
        assert [name for name, _ in missing.calls] == ["navigate", "snapshot"]

        success_selector = (
            ".auth-msg"
            if adapter is MINECRAFT_SERVERS
            else ".alert.alert-success"
        )
        success_text = (
            "Thanks for voting"
            if adapter is MINECRAFT_SERVERS
            else "voted successfully"
        )
        unsafe = Session(
            [
                BrowserEvidence(item.source_url, "page", (), False),
                BrowserEvidence(
                    item.source_url, "form", form_selectors(adapter), False
                ),
                BrowserEvidence(
                    "https://evil.invalid/result",
                    success_text,
                    (success_selector,),
                    True,
                ),
            ]
        )
        assert (
            await adapter.vote(VoteContext(item, NOW, browser=Browser(unsafe)))
        ).status is VoteStatus.SITE_ERROR
        assert [name for name, _ in unsafe.calls].count("click") == 1


def test_topg_success_uses_historically_proven_twelve_hour_default() -> None:
    result = __import__(
        "avr.domain.results", fromlist=["VoteResult"]
    ).VoteResult(VoteStatus.SUCCESS, "accepted", NOW)
    assert TOPG.calculate_next_vote(result, now=NOW) == NOW + timedelta(
        hours=12
    )
