"""Task #6 fixture interpretation and bounded execution regression tests."""

from contextlib import asynccontextmanager
from datetime import UTC, datetime

import pytest

from avr.adapters.sites.task_six import (
    MINECRAFT_IP_LIST,
    SURVIVAL_SERVERS,
    TRACKING_SERVERS,
    assess_task_six_fixture,
)
from avr.browser.client import BrowserEvidence
from avr.domain.enums import (
    MigrationMaturity,
    ProjectExecutionState,
    VoteStatus,
)
from avr.domain.models import ProjectData, VoteContext
from tests.helpers import site_fixture

NOW = datetime(2026, 8, 30, 12, tzinfo=UTC)
ADAPTERS = (MINECRAFT_IP_LIST, TRACKING_SERVERS, SURVIVAL_SERVERS)


class FakeSession:
    def __init__(
        self,
        before: BrowserEvidence,
        after: BrowserEvidence,
        *,
        fail_wait: bool = False,
    ) -> None:
        self.before = before
        self.after = after
        self.fail_wait = fail_wait
        self.actions: list[tuple[str, str, str | None]] = []

    async def navigate(self, url: str) -> BrowserEvidence:
        self.actions.append(("navigate", url, None))
        return self.before

    async def snapshot(
        self, selectors: tuple[str, ...] = ()
    ) -> BrowserEvidence:
        self.actions.append(("snapshot", "|".join(selectors), None))
        return self.before

    async def fill(self, selector: str, value: str) -> None:
        self.actions.append(("fill", selector, value))

    async def click(self, selector: str) -> None:
        self.actions.append(("click", selector, None))

    async def wait_for_any(
        self, selectors: tuple[str, ...]
    ) -> BrowserEvidence:
        self.actions.append(("wait", "|".join(selectors), None))
        if self.fail_wait:
            raise TimeoutError
        return self.after


class FakeBrowser:
    def __init__(self, session: FakeSession) -> None:
        self.fake = session
        self.proxies: list[str | None] = []

    @asynccontextmanager
    async def session(self, *, proxy_url: str | None = None):
        self.proxies.append(proxy_url)
        yield self.fake


def project(adapter, nickname: str | None = "Fixture Player") -> ProjectData:
    url = adapter.metadata.url_patterns[0].format(
        id="42" if adapter is SURVIVAL_SERVERS else "fixture-42"
    )
    parsed = adapter.parse_url(url)
    return ProjectData(
        "id",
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


def evidence(
    adapter,
    text: str,
    selectors: tuple[str, ...],
    action: bool = False,
    url: str | None = None,
) -> BrowserEvidence:
    item = project(adapter)
    return BrowserEvidence(url or item.source_url, text, selectors, action)


@pytest.mark.parametrize("adapter", ADAPTERS)
@pytest.mark.parametrize(
    "fixture,outcome",
    [
        ("form.html", "eligible"),
        ("success.html", "success"),
        ("not_due.html", "not_due"),
        ("failure.html", "failure"),
        ("manual.html", "manual"),
    ],
)
def test_every_fixture_has_a_strict_parser_consumer(
    adapter, fixture: str, outcome: str
) -> None:
    parsed = assess_task_six_fixture(
        adapter.metadata.identifier,
        site_fixture(adapter.metadata.identifier, fixture),
    )
    assert parsed.outcome == outcome
    assert parsed.nickname_control is (fixture == "form.html")
    assert parsed.submit_control is (fixture == "form.html")


@pytest.mark.parametrize("adapter", ADAPTERS)
def test_strict_urls_and_canonicalization_remain_stable(adapter) -> None:
    item = project(adapter)
    assert adapter.parse_url(item.source_url).canonical_url == item.source_url
    for unsafe in (
        item.source_url.replace("https://", "ftp://"),
        item.source_url.replace(
            adapter.metadata.domains[0], f"evil.{adapter.metadata.domains[0]}"
        ),
        f"https://{adapter.metadata.domains[0]}/unrelated/42",
    ):
        with pytest.raises(ValueError):
            adapter.parse_url(unsafe)


@pytest.mark.asyncio
@pytest.mark.parametrize("adapter", ADAPTERS)
async def test_success_workflow_is_ordered_and_clicks_exactly_once(
    adapter,
) -> None:
    workflow = adapter.workflow
    session = FakeSession(
        evidence(adapter, "Vote form", (workflow.nickname, workflow.submit)),
        evidence(adapter, workflow.success_text, (workflow.success,), True),
    )
    browser = FakeBrowser(session)
    result = await adapter.vote(
        VoteContext(
            project(adapter),
            NOW,
            browser=browser,
            proxy_url="http://fixed:8080",
        )
    )
    assert result.status is VoteStatus.SUCCESS
    assert [action[0] for action in session.actions] == [
        "navigate",
        "snapshot",
        "fill",
        "click",
        "wait",
    ]
    assert sum(action[0] == "click" for action in session.actions) == 1
    assert browser.proxies == ["http://fixed:8080"]
    assert adapter.metadata.migration_maturity is MigrationMaturity.EXECUTABLE


@pytest.mark.asyncio
@pytest.mark.parametrize("adapter", ADAPTERS)
@pytest.mark.parametrize(
    ("selector_present", "result_text", "action_performed"),
    [
        (False, "proven", True),
        (True, "success", True),
        (True, "unrelated notification", True),
        (True, "proven", False),
    ],
)
async def test_success_requires_selector_proven_text_and_action(
    adapter, selector_present: bool, result_text: str, action_performed: bool
) -> None:
    workflow = adapter.workflow
    before = evidence(
        adapter, "Vote form", (workflow.nickname, workflow.submit)
    )
    text = workflow.success_text if result_text == "proven" else result_text
    selectors = (workflow.success,) if selector_present else ()
    session = FakeSession(
        before, evidence(adapter, text, selectors, action_performed)
    )

    result = await adapter.vote(
        VoteContext(project(adapter), NOW, browser=FakeBrowser(session))
    )

    assert result.status is VoteStatus.SITE_ERROR
    assert sum(item[0] == "click" for item in session.actions) == 1


@pytest.mark.parametrize("adapter", ADAPTERS)
def test_success_container_with_unrelated_text_is_not_fixture_success(
    adapter,
) -> None:
    fixture = site_fixture(adapter.metadata.identifier, "success.html")
    unrelated = fixture.replace(
        adapter.workflow.success_text, "Unrelated status"
    )

    parsed = assess_task_six_fixture(adapter.metadata.identifier, unrelated)

    assert parsed.outcome == "unknown"


@pytest.mark.asyncio
@pytest.mark.parametrize("adapter", ADAPTERS)
async def test_pre_action_guards_never_click(adapter) -> None:
    workflow = adapter.workflow
    cases = [
        evidence(
            adapter,
            "CAPTCHA verification required",
            (workflow.nickname, workflow.submit),
        ),
        evidence(adapter, "Incomplete", (workflow.nickname,)),
        evidence(
            adapter,
            "Vote form",
            (workflow.nickname, workflow.submit),
            url="https://attacker.example/vote",
        ),
    ]
    expected = (
        VoteStatus.MANUAL_ACTION_REQUIRED,
        VoteStatus.SITE_ERROR,
        VoteStatus.SITE_ERROR,
    )
    for before, status in zip(cases, expected, strict=True):
        session = FakeSession(before, evidence(adapter, "", ()))
        result = await adapter.vote(
            VoteContext(project(adapter), NOW, browser=FakeBrowser(session))
        )
        assert result.status is status
        assert not any(action[0] == "click" for action in session.actions)
    missing = FakeSession(cases[1], evidence(adapter, "", ()))
    result = await adapter.vote(
        VoteContext(project(adapter, None), NOW, browser=FakeBrowser(missing))
    )
    assert result.status is VoteStatus.CONFIGURATION_ERROR
    assert missing.actions == []


@pytest.mark.asyncio
@pytest.mark.parametrize("adapter", ADAPTERS)
async def test_post_action_ambiguity_generic_success_and_redirect_never_retry(
    adapter,
) -> None:
    workflow = adapter.workflow
    before = evidence(
        adapter, "Vote form", (workflow.nickname, workflow.submit)
    )
    outcomes = [
        (evidence(adapter, "success", (), True), False),
        (
            evidence(
                adapter,
                "Vote accepted",
                (workflow.success,),
                True,
                "https://attacker.example/result",
            ),
            False,
        ),
    ]
    for after, _ in outcomes:
        session = FakeSession(before, after)
        result = await adapter.vote(
            VoteContext(project(adapter), NOW, browser=FakeBrowser(session))
        )
        assert result.status is VoteStatus.SITE_ERROR
        assert sum(action[0] == "click" for action in session.actions) == 1
    timed_out = FakeSession(before, evidence(adapter, "", ()), fail_wait=True)
    result = await adapter.vote(
        VoteContext(project(adapter), NOW, browser=FakeBrowser(timed_out))
    )
    assert result.status is VoteStatus.SITE_ERROR
    assert sum(action[0] == "click" for action in timed_out.actions) == 1


@pytest.mark.asyncio
@pytest.mark.parametrize("adapter", ADAPTERS)
async def test_proven_rejection_and_daily_eligibility_evidence(
    adapter,
) -> None:
    workflow = adapter.workflow
    before = evidence(
        adapter, "Vote form", (workflow.nickname, workflow.submit)
    )
    not_due = FakeSession(
        before,
        evidence(adapter, workflow.already_voted, (workflow.failure,), True),
    )
    assert (
        await adapter.vote(
            VoteContext(project(adapter), NOW, browser=FakeBrowser(not_due))
        )
    ).status is VoteStatus.NOT_DUE
    rejected = FakeSession(
        before,
        evidence(adapter, "Nickname rejected", (workflow.failure,), True),
    )
    assert (
        await adapter.vote(
            VoteContext(project(adapter), NOW, browser=FakeBrowser(rejected))
        )
    ).status is VoteStatus.SITE_ERROR
