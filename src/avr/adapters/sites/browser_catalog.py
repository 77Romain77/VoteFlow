"""First fixture-backed browser metadata batch from the reference catalog."""

from datetime import timedelta

from avr.adapters.families import BrowserSiteConfig
from avr.adapters.sites.task_eight import (
    HistoricalReadOnlyAdapter,
    ManualOnlyHistoricalAdapter,
    OwnedTextEvidence,
)
from avr.domain.enums import MigrationMaturity

TOPCRAFT = HistoricalReadOnlyAdapter(
    BrowserSiteConfig(
        identifier="topcraft-ru",
        name="TopCraft",
        domains=("topcraft.ru", "topcraft.club"),
        path_pattern=r"/servers/(?P<id>[^/]+)/?(?:vote/?)?",
        canonical_template="https://topcraft.club/servers/{id}/vote/",
        cooldown=timedelta(hours=24),
    ),
    selectors=(
        "#userLoginWrap",
        'input[name="nick"]',
        ".voteBtn",
        "div.tooltip-inner",
    ),
    required=frozenset(("#userLoginWrap", 'input[name="nick"]', ".voteBtn")),
    not_due=(
        OwnedTextEvidence(
            "div.tooltip-inner",
            ("already voted", "уже голосовали", "сможете проголосовать"),
        ),
    ),
    manual_text=("captcha", "капч", "social network", "социальную сеть"),
)

MCTOP = HistoricalReadOnlyAdapter(
    BrowserSiteConfig(
        identifier="mctop-su",
        name="McTOP",
        domains=("mctop.su",),
        path_pattern=r"/servers/(?P<id>[^/]+)/?(?:vote/?)?",
        canonical_template="https://mctop.su/servers/{id}/vote/",
        cooldown=timedelta(hours=24),
    ),
    selectors=(
        "#userLoginWrap",
        'input[name="nick"]',
        ".voteBtn",
        "div.tooltip-inner",
    ),
    required=frozenset(("#userLoginWrap", 'input[name="nick"]', ".voteBtn")),
    not_due=(
        OwnedTextEvidence(
            "div.tooltip-inner",
            ("already voted", "уже голосовали", "сможете проголосовать"),
        ),
    ),
    manual_text=("captcha", "капч", "social network", "социальную сеть"),
)

CRAFTLIST = ManualOnlyHistoricalAdapter(
    BrowserSiteConfig(
        identifier="craftlist-org",
        name="CraftList",
        domains=("craftlist.org",),
        path_pattern=r"/(?P<id>[^/]+)/?",
        canonical_template="https://craftlist.org/{id}",
        cooldown=timedelta(hours=24),
        maturity=MigrationMaturity.MANUAL_ONLY,
    ),
    selectors=(
        ".sidebar .card-body .btn",
        "#voteModal",
        "#frm-voteForm-nickName",
        ".vote-status",
    ),
    required=frozenset((".sidebar .card-body .btn",)),
    not_due=(
        OwnedTextEvidence(
            ".vote-status",
            ("next vote", "possible vote", "možný hlas", "nächster vote"),
        ),
    ),
    manual_text=("robot", "captcha", "high risk of being blocked"),
)

BROWSER_CATALOG = (TOPCRAFT, MCTOP, CRAFTLIST)
