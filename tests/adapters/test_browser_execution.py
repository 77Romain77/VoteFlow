from contextlib import asynccontextmanager
from datetime import UTC, datetime

import pytest

from avr.adapters.sites.browser_execution import MC_LIST, MINECRAFT_SERVER_LIST
from avr.browser.client import BrowserEvidence
from avr.domain.enums import (
    MigrationMaturity,
    ProjectExecutionState,
    VoteStatus,
)
from avr.domain.models import ProjectData, VoteContext

NOW = datetime(2026, 8, 21, 12, tzinfo=UTC)


class FakeSession:
    def __init__(
        self, url: str, before: BrowserEvidence, after: BrowserEvidence
    ) -> None:
        self.url = url
        self.before = before
        self.after = after
        self.actions: list[tuple[str, str, str | None]] = []
        self.clicked = False

    async def navigate(self, url: str) -> BrowserEvidence:
        self.actions.append(("navigate", url, None))
        return self.before

    async def snapshot(
        self, selectors: tuple[str, ...] = ()
    ) -> BrowserEvidence:
        self.actions.append(("snapshot", "|".join(selectors), None))
        return self.after if self.clicked else self.before

    async def wait_for_any(
        self, selectors: tuple[str, ...]
    ) -> BrowserEvidence:
        self.actions.append(("wait", "|".join(selectors), None))
        return self.after

    async def fill(self, selector: str, value: str) -> None:
        self.actions.append(("fill", selector, value))

    async def click(self, selector: str) -> None:
        self.actions.append(("click", selector, None))
        self.clicked = True


class FakeBrowser:
    def __init__(self, session: FakeSession) -> None:
        self.fake_session = session
        self.proxies: list[str | None] = []

    @asynccontextmanager
    async def session(self, *, proxy_url: str | None = None):
        self.proxies.append(proxy_url)
        yield self.fake_session


def project(adapter, nickname: str | None = "Fixture Player") -> ProjectData:
    url = adapter.parse_url(
        adapter.metadata.url_patterns[0].format(id="42")
    ).canonical_url
    return ProjectData(
        "id",
        adapter.metadata.identifier,
        url,
        "42",
        nickname,
        True,
        1,
        None,
        None,
        ProjectExecutionState.READY,
        0,
        None,
    )


def evidence(
    adapter,
    text: str,
    selectors: tuple[str, ...],
    action: bool = False,
    *,
    url: str | None = None,
) -> BrowserEvidence:
    canonical = adapter.parse_url(
        adapter.metadata.url_patterns[0].format(id="42")
    ).canonical_url
    return BrowserEvidence(url or canonical, text, selectors, action)


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("adapter", "form", "result_text", "result_selector", "fill", "click"),
    [
        (
            MINECRAFT_SERVER_LIST,
            ("#ignnn", "#voteButton"),
            "Vote Registered",
            "#voteerror > font",
            "#ignnn",
            "#voteButton",
        ),
        (
            MC_LIST,
            ("#nickname", "#submit"),
            "Your vote has been added",
            "div.xl\\:container.text-center",
            "#nickname",
            "#submit",
        ),
    ],
)
async def test_complete_browser_workflow(
    adapter, form, result_text, result_selector, fill, click
) -> None:
    fake = FakeSession(
        "",
        evidence(adapter, "Vote form", form),
        evidence(adapter, result_text, (result_selector,), True),
    )
    browser = FakeBrowser(fake)
    result = await adapter.vote(
        VoteContext(
            project(adapter),
            NOW,
            browser=browser,
            proxy_url="http://static:8080",
        )
    )
    assert result.status is VoteStatus.SUCCESS
    assert [
        action[:2] for action in fake.actions if action[0] in {"fill", "click"}
    ] == [
        ("fill", fill),
        ("click", click),
    ]
    assert browser.proxies == ["http://static:8080"]
    assert adapter.metadata.migration_maturity is MigrationMaturity.EXECUTABLE


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "adapter,form",
    [
        (MINECRAFT_SERVER_LIST, ("#ignnn", "#voteButton")),
        (MC_LIST, ("#nickname", "#submit")),
    ],
)
async def test_manual_and_missing_nickname_stop_before_mutation(
    adapter, form
) -> None:
    session = FakeSession(
        "",
        evidence(adapter, "Verification required: CAPTCHA", form),
        evidence(adapter, "", ()),
    )
    result = await adapter.vote(
        VoteContext(project(adapter), NOW, browser=FakeBrowser(session))
    )
    assert result.status is VoteStatus.MANUAL_ACTION_REQUIRED
    assert not any(action[0] == "click" for action in session.actions)
    missing = FakeSession(
        "", evidence(adapter, "Vote form", form), evidence(adapter, "", ())
    )
    result = await adapter.vote(
        VoteContext(project(adapter, None), NOW, browser=FakeBrowser(missing))
    )
    assert result.status is VoteStatus.CONFIGURATION_ERROR
    assert missing.actions == []


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "adapter,form",
    [
        (MINECRAFT_SERVER_LIST, ("#ignnn", "#voteButton")),
        (MC_LIST, ("#nickname", "#submit")),
    ],
)
async def test_success_text_without_action_and_ambiguous_click_are_not_success(
    adapter, form
) -> None:
    no_action = FakeSession(
        "",
        evidence(adapter, "Vote form", form),
        evidence(adapter, "Success", (), False),
    )
    result = await adapter.vote(
        VoteContext(project(adapter), NOW, browser=FakeBrowser(no_action))
    )
    assert result.status is VoteStatus.SITE_ERROR
    assert sum(action[0] == "click" for action in no_action.actions) == 1

    unverified_action = FakeSession(
        "",
        evidence(adapter, "Vote form", form),
        evidence(adapter, "Success", (), True),
    )
    result = await adapter.vote(
        VoteContext(
            project(adapter), NOW, browser=FakeBrowser(unverified_action)
        )
    )
    assert result.status is VoteStatus.SITE_ERROR
    assert (
        sum(action[0] == "click" for action in unverified_action.actions) == 1
    )


@pytest.mark.asyncio
@pytest.mark.parametrize("adapter", [MINECRAFT_SERVER_LIST, MC_LIST])
async def test_executable_browser_page_load_alone_is_not_success(
    adapter,
) -> None:
    page_only = FakeSession(
        "",
        evidence(adapter, "Success", ()),
        evidence(adapter, "Success", (), False),
    )
    result = await adapter.vote(
        VoteContext(project(adapter), NOW, browser=FakeBrowser(page_only))
    )
    assert result.status is VoteStatus.SITE_ERROR
    assert not any(action[0] == "click" for action in page_only.actions)


@pytest.mark.asyncio
async def test_cross_origin_navigation_is_rejected_without_click() -> None:
    form = ("#nickname", "#submit")
    session = FakeSession(
        "",
        evidence(
            MC_LIST, "Vote form", form, url="https://attacker.example/vote"
        ),
        evidence(MC_LIST, "", ()),
    )
    result = await MC_LIST.vote(
        VoteContext(project(MC_LIST), NOW, browser=FakeBrowser(session))
    )
    assert result.status is VoteStatus.SITE_ERROR
    assert not any(action[0] == "click" for action in session.actions)
