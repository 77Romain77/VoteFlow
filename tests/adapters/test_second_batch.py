from datetime import timedelta
from pathlib import Path

import pytest

from avr.adapters.families.listforge import (
    listforge_outcome,
    parse_listforge_form,
)
from avr.adapters.sites.mock import assess_minecraftservers_html
from avr.adapters.sites.second_batch import (
    ARK_SERVERS,
    MC_LIST,
    MINECRAFT_IP_LIST,
    MINECRAFT_SERVER_LIST,
    RUST_SERVERS,
    SURVIVAL_SERVERS,
    TOP_SERVERS,
    TRACKING_SERVERS,
)
from tests.helpers import site_fixture


@pytest.mark.parametrize(
    ("adapter", "url", "external_id", "canonical"),
    [
        (
            MINECRAFT_SERVER_LIST,
            "http://minecraft-server-list.com/server/292028/",
            "292028",
            "https://minecraft-server-list.com/server/292028/vote/",
        ),
        (
            MINECRAFT_IP_LIST,
            "https://minecraftiplist.com/server/PurplePrison-5020/vote",
            "PurplePrison-5020",
            "https://minecraftiplist.com/server/PurplePrison-5020/vote",
        ),
        (
            TRACKING_SERVERS,
            "https://trackingservers.cloud/server/dcgaming-network",
            "dcgaming-network",
            "https://trackingservers.cloud/server/vote/dcgaming-network",
        ),
        (
            MC_LIST,
            "https://mclist.io/server/61609/vote",
            "61609",
            "https://mclist.io/server/61609/vote",
        ),
        (
            SURVIVAL_SERVERS,
            "https://minecraftsurvivalservers.net/server/64",
            "64",
            "https://minecraftsurvivalservers.net/server/64/vote",
        ),
        (
            TOP_SERVERS,
            "https://topservers.com/minecraft-server-hypixel.3368#vote",
            "minecraft-server-hypixel.3368",
            "https://topservers.com/minecraft-server-hypixel.3368#vote",
        ),
        (
            ARK_SERVERS,
            "https://ark-servers.net/server/42/vote",
            "42",
            "https://ark-servers.net/server/42/vote",
        ),
        (
            RUST_SERVERS,
            "https://rust-servers.net/server/42/vote",
            "42",
            "https://rust-servers.net/server/42/vote",
        ),
    ],
)
def test_second_batch_strict_urls(
    adapter, url: str, external_id: str, canonical: str
) -> None:
    parsed = adapter.parse_url(url)
    assert parsed.external_id == external_id
    assert parsed.canonical_url == canonical
    with pytest.raises(ValueError):
        adapter.parse_url(
            f"https://{adapter.metadata.domains[0]}/unrelated/path"
        )
    with pytest.raises(ValueError):
        adapter.parse_url("https://unrelated.invalid/server/42")


def test_minecraftservers_fixture_evidence() -> None:
    assert (
        assess_minecraftservers_html(
            site_fixture("minecraftservers_org", "eligible.html")
        )[0]
        == "eligible"
    )
    assert (
        assess_minecraftservers_html(
            site_fixture("minecraftservers_org", "success.html")
        )[0]
        == "success"
    )
    assert (
        assess_minecraftservers_html(
            site_fixture("minecraftservers_org", "failure.html")
        )[0]
        == "failure"
    )
    assert (
        assess_minecraftservers_html(
            site_fixture("minecraftservers_org", "verification.html")
        )[0]
        == "manual"
    )
    state, cooldown = assess_minecraftservers_html(
        site_fixture("minecraftservers_org", "cooldown.html")
    )
    assert state == "cooldown"
    assert cooldown == timedelta(hours=23, minutes=59)
    assert assess_minecraftservers_html("<main>loaded</main>")[0] == "unknown"


@pytest.mark.parametrize("site", ["ark_servers", "rust_servers"])
def test_listforge_paired_fixture_contract(site: str) -> None:
    form = parse_listforge_form(site_fixture(site, "form.html"))
    assert form.action == "/server/42/vote"
    assert form.nickname_field == "player"
    assert form.token.startswith("fixture-token-")
    assert listforge_outcome(site_fixture(site, "success.html")) == "success"
    assert listforge_outcome(site_fixture(site, "failure.html")) == "failure"
    assert (
        listforge_outcome(site_fixture(site, "verification.html")) == "manual"
    )
    assert listforge_outcome("<p>Success</p>") == "unknown"


def test_listforge_rejects_incomplete_or_generic_forms() -> None:
    with pytest.raises(ValueError):
        parse_listforge_form(
            '<form action="/server/42/vote"><input name="player"></form>'
        )


def test_task_three_fixture_inventory_has_explicit_consumers() -> None:
    """Keep only the fixture contracts exercised by the tests above."""
    root = Path("tests/fixtures/sites")
    task_three = {"minecraftservers_org", "ark_servers", "rust_servers"}
    actual = {
        path.relative_to(root).as_posix()
        for site in task_three
        for path in (root / site).iterdir()
    }
    expected = {
        *(
            f"minecraftservers_org/{name}.html"
            for name in (
                "eligible",
                "cooldown",
                "success",
                "failure",
                "verification",
            )
        ),
        *(
            f"{site}/{name}.html"
            for site in ("ark_servers", "rust_servers")
            for name in (
                "form",
                "success",
                "failure",
                "verification",
                "already_voted",
            )
        ),
    }
    assert actual == expected
