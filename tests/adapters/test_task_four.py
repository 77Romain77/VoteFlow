from contextlib import asynccontextmanager
from datetime import UTC, datetime

import pytest

from avr.adapters.sites import default_registry
from avr.adapters.sites.second_batch import ARK_SERVERS, RUST_SERVERS
from avr.adapters.sites.task_four_evidence import (
    assess_mclist,
    assess_minecraft_server_list,
    assess_topg,
    assess_topservers,
)
from avr.adapters.sites.topg import TOPG
from avr.domain.enums import (
    MigrationMaturity,
    ProjectExecutionState,
    VoteStatus,
)
from avr.domain.models import ProjectData, VoteContext
from avr.http.client import HttpResponse
from tests.helpers import site_fixture

NOW = datetime(2026, 8, 21, 12, tzinfo=UTC)


class SequenceHttp:
    def __init__(self, responses: list[HttpResponse]) -> None:
        self.responses = iter(responses)
        self.requests: list[tuple[str, str, dict[str, str] | None]] = []
        self.session_proxies: list[str | None] = []

    async def request(
        self, method: str, url: str, *, data=None, proxy_url=None
    ):
        self.requests.append((method, url, data))
        return next(self.responses)

    @asynccontextmanager
    async def session(self, *, proxy_url=None):
        self.session_proxies.append(proxy_url)
        yield self


def project(adapter, nickname: str | None = "Fixture Player") -> ProjectData:
    return ProjectData(
        "project",
        adapter.metadata.identifier,
        adapter.parse_url(
            adapter.metadata.url_patterns[0].format(id="42")
        ).canonical_url,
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


@pytest.mark.parametrize(
    ("site", "assessor"),
    [
        ("minecraft_server_list", assess_minecraft_server_list),
        ("mclist_io", assess_mclist),
    ],
)
def test_browser_targets_have_meaningful_fixture_states(
    site, assessor
) -> None:
    assert assessor(site_fixture(site, "form.html")).outcome == "eligible"
    assert assessor(site_fixture(site, "success.html")).outcome == "success"
    assert assessor(site_fixture(site, "cooldown.html")).outcome == "not_due"
    assert (
        assessor(site_fixture(site, "verification.html")).outcome == "manual"
    )
    assert assessor("<p>Success</p>").outcome == "unknown"


def test_topg_candidate_family_is_rejected_by_paired_contract() -> None:
    topg = assess_topg(site_fixture("topg_org", "form.html"))
    topservers = assess_topservers(site_fixture("topservers_com", "form.html"))
    assert (topg.nickname_field, topg.submit_control) == (
        "game_user",
        "submit",
    )
    assert (topservers.nickname_field, topservers.submit_control) == (
        "username",
        "voteForm",
    )
    cooldown = assess_topg(site_fixture("topg_org", "cooldown.html"))
    assert cooldown.outcome == "not_due"
    assert cooldown.cooldown.total_seconds() == 7384
    assert (
        assess_topg(site_fixture("topg_org", "success.html")).outcome
        == "success"
    )
    assert (
        assess_topg(site_fixture("topg_org", "verification.html")).outcome
        == "manual"
    )
    assert (
        assess_topservers(
            site_fixture("topservers_com", "success.html")
        ).outcome
        == "success"
    )
    assert (
        assess_topservers(
            site_fixture("topservers_com", "cooldown.html")
        ).outcome
        == "not_due"
    )
    assert (
        assess_topservers(
            site_fixture("topservers_com", "verification.html")
        ).outcome
        == "manual"
    )


def test_task_four_registry_and_catalog_maturities_are_coherent() -> None:
    registry = default_registry()
    expected = {
        "minecraft-server-list-com": MigrationMaturity.EXECUTABLE,
        "mclist-io": MigrationMaturity.EXECUTABLE,
        "ark-servers-net": MigrationMaturity.EXECUTABLE,
        "rust-servers-net": MigrationMaturity.EXECUTABLE,
        "topg-org": MigrationMaturity.EXECUTABLE,
        "topservers-com": MigrationMaturity.FIXTURE_VALIDATED,
    }
    assert {
        key: registry.get(key).metadata.migration_maturity for key in expected
    } == expected
    parsed = TOPG.parse_url("http://topg.org/minecraft-servers/server-405637/")
    assert parsed.external_id == "server-405637"
    assert (
        parsed.canonical_url
        == "https://topg.org/minecraft-servers/server-405637"
    )
    with pytest.raises(ValueError):
        TOPG.parse_url("https://topg.org/minecraft-servers/not-a-server")


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("adapter", "site"),
    [(ARK_SERVERS, "ark_servers"), (RUST_SERVERS, "rust_servers")],
)
async def test_listforge_complete_offline_submission(adapter, site) -> None:
    http = SequenceHttp(
        [
            HttpResponse(
                200, site_fixture(site, "form.html"), "fixture://form", {}
            ),
            HttpResponse(
                200, site_fixture(site, "success.html"), "fixture://result", {}
            ),
        ]
    )
    result = await adapter.vote(VoteContext(project(adapter), NOW, http=http))
    assert result.status is VoteStatus.SUCCESS
    assert http.requests == [
        ("GET", f"https://{adapter.metadata.domains[0]}/server/42/vote", None),
        (
            "POST",
            f"https://{adapter.metadata.domains[0]}/server/42/vote",
            {
                "csrf_token": f"fixture-token-{site}",
                "player": "Fixture Player",
            },
        ),
    ]
    assert adapter.metadata.migration_maturity is MigrationMaturity.EXECUTABLE
    assert http.session_proxies == [None]


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("adapter", "site", "minutes"),
    [(ARK_SERVERS, "ark_servers", 720), (RUST_SERVERS, "rust_servers", 1440)],
)
async def test_listforge_executed_already_voted(
    adapter, site, minutes
) -> None:
    http = SequenceHttp(
        [
            HttpResponse(
                200, site_fixture(site, "form.html"), "fixture://form", {}
            ),
            HttpResponse(
                200,
                site_fixture(site, "already_voted.html"),
                "fixture://result",
                {},
            ),
        ]
    )
    result = await adapter.vote(VoteContext(project(adapter), NOW, http=http))
    assert result.status is VoteStatus.NOT_DUE
    assert result.next_eligible_at == NOW + result.detected_cooldown
    assert result.detected_cooldown.total_seconds() == minutes * 60


@pytest.mark.asyncio
async def test_listforge_negative_and_manual_results() -> None:
    missing = await ARK_SERVERS.vote(
        VoteContext(project(ARK_SERVERS, None), NOW)
    )
    assert missing.status is VoteStatus.CONFIGURATION_ERROR
    for fixture, expected in [
        ("failure.html", VoteStatus.SITE_ERROR),
        ("verification.html", VoteStatus.MANUAL_ACTION_REQUIRED),
    ]:
        http = SequenceHttp(
            [
                HttpResponse(
                    200,
                    site_fixture("ark_servers", "form.html"),
                    "fixture://form",
                    {},
                ),
                HttpResponse(
                    200,
                    site_fixture("ark_servers", fixture),
                    "fixture://result",
                    {},
                ),
            ]
        )
        assert (
            await ARK_SERVERS.vote(
                VoteContext(project(ARK_SERVERS), NOW, http=http)
            )
        ).status is expected
    unknown = SequenceHttp(
        [
            HttpResponse(
                200,
                site_fixture("ark_servers", "form.html"),
                "fixture://form",
                {},
            ),
            HttpResponse(200, "<p>Success</p>", "fixture://result", {}),
        ]
    )
    assert (
        await ARK_SERVERS.vote(
            VoteContext(project(ARK_SERVERS), NOW, http=unknown)
        )
    ).status is VoteStatus.SITE_ERROR


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "action",
    [
        "https://attacker.example/collect",
        "https://rust-servers.net/server/42/vote",
        "http://ark-servers.net/server/42/vote",
        "/server/99/vote",
        "//attacker.example/collect",
        "file:///server/42/vote",
        "javascript:alert(1)",
    ],
)
async def test_listforge_hostile_actions_never_submit(action: str) -> None:
    form = (
        f'<form data-listforge-vote="true" action="{action}">'
        '<input name="csrf_token" value="token"><input name="player"></form>'
    )
    http = SequenceHttp([HttpResponse(200, form, "fixture://form", {})])
    result = await ARK_SERVERS.vote(
        VoteContext(project(ARK_SERVERS), NOW, http=http)
    )
    assert result.status is VoteStatus.SITE_ERROR
    assert [request[0] for request in http.requests] == ["GET"]


@pytest.mark.asyncio
async def test_listforge_static_proxy_is_bound_once_to_execution() -> None:
    http = SequenceHttp(
        [
            HttpResponse(
                200,
                site_fixture("ark_servers", "form.html"),
                "fixture://form",
                {},
            ),
            HttpResponse(
                200,
                site_fixture("ark_servers", "success.html"),
                "fixture://result",
                {},
            ),
        ]
    )
    result = await ARK_SERVERS.vote(
        VoteContext(
            project(ARK_SERVERS),
            NOW,
            http=http,
            proxy_url="http://proxy.test:8080",
        )
    )
    assert result.status is VoteStatus.SUCCESS
    assert http.session_proxies == ["http://proxy.test:8080"]
