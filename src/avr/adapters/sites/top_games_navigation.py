"""Known form-navigation destinations, separate from project URL aliases."""

from dataclasses import dataclass
from urllib.parse import urlsplit

from avr.domain.models import ParsedProject


@dataclass(frozen=True, slots=True)
class VoteNavigation:
    """Exact cross-origin routes for one project's form submission."""

    submit_url: str
    success_url: str

    def accepts_result(self, url: str) -> bool:
        """Accept known destinations; DOM evidence still decides success."""
        return url in (self.submit_url, self.success_url)


def top_vote_navigation(project: ParsedProject) -> VoteNavigation | None:
    """Derive destinations from a validated, canonical Top project URL.

    The vote host is a workflow destination, not another project alias.
    No equivalent destination has been established for top-games.net.
    """
    if urlsplit(project.canonical_url).hostname != "top-serveurs.net":
        return None
    game, slug = project.external_id.split("/")
    origin = "https://vote.top-serveurs.net"
    return VoteNavigation(
        f"{origin}/vote/{game}/{slug}",
        f"{origin}/{game}/vote/{slug}/success",
    )
