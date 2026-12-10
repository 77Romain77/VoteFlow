"""Second fixture-validated browser integration batch."""

from datetime import timedelta

from avr.adapters.families import BrowserSiteConfig, PathBrowserAdapter
from avr.adapters.families.listforge import ListForgeAdapter
from avr.adapters.sites.browser_execution import MC_LIST, MINECRAFT_SERVER_LIST
from avr.adapters.sites.task_eight import (
    HistoricalReadOnlyAdapter,
    OwnedTextEvidence,
)
from avr.adapters.sites.task_six import (
    MINECRAFT_IP_LIST,
    SURVIVAL_SERVERS,
    TRACKING_SERVERS,
)
from avr.domain.enums import MigrationMaturity


def _site(
    identifier: str,
    name: str,
    domain: str,
    path: str,
    canonical: str,
) -> PathBrowserAdapter:
    return PathBrowserAdapter(
        BrowserSiteConfig(
            identifier=identifier,
            name=name,
            domains=(domain,),
            path_pattern=path,
            canonical_template=canonical,
            cooldown=timedelta(hours=24),
            maturity=MigrationMaturity.PARSING,
        )
    )


TOP_SERVERS = HistoricalReadOnlyAdapter(
    BrowserSiteConfig(
        "topservers-com",
        "TopServers",
        ("topservers.com",),
        r"/(?P<id>[a-z0-9-]+\.\d+)/?",
        "https://topservers.com/{id}#vote",
        timedelta(hours=24),
    ),
    selectors=(
        "#voteForm",
        "#username",
        'form#voteForm button[type="submit"]',
        "div.alert.alert-warning",
        "div.alert.alert-error",
        "div.alert.alert-success",
    ),
    required=frozenset(
        ("#voteForm", "#username", 'form#voteForm button[type="submit"]')
    ),
    not_due=(
        OwnedTextEvidence(
            "div.alert.alert-warning", ("must wait until tomorrow",)
        ),
    ),
    manual_text=("second anti-bot validation",),
    fragment="vote",
)

ARK_SERVERS = ListForgeAdapter(
    BrowserSiteConfig(
        identifier="ark-servers-net",
        name="ARK Servers",
        domains=("ark-servers.net",),
        path_pattern=r"/server/(?P<id>\d+)/?(?:vote/?)?",
        canonical_template="https://ark-servers.net/server/{id}/vote",
        cooldown=timedelta(hours=24),
    )
)
RUST_SERVERS = ListForgeAdapter(
    BrowserSiteConfig(
        identifier="rust-servers-net",
        name="Rust Servers",
        domains=("rust-servers.net",),
        path_pattern=r"/server/(?P<id>\d+)/?(?:vote/?)?",
        canonical_template="https://rust-servers.net/server/{id}/vote",
        cooldown=timedelta(hours=24),
    )
)

SECOND_BATCH = (
    MINECRAFT_SERVER_LIST,
    MINECRAFT_IP_LIST,
    TRACKING_SERVERS,
    MC_LIST,
    SURVIVAL_SERVERS,
    TOP_SERVERS,
    ARK_SERVERS,
    RUST_SERVERS,
)
