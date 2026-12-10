"""Pure parsing and metadata for the deferred ServerPact integration."""

from dataclasses import dataclass
from datetime import datetime, timedelta
from urllib.parse import urlparse

from avr.adapters.base import SiteAdapter
from avr.adapters.families.path_browser import page_text
from avr.domain.enums import (
    InspectionStatus,
    MigrationMaturity,
    SiteCategory,
    VoteStatus,
)
from avr.domain.models import (
    AdapterCapabilities,
    ParsedProject,
    SiteMetadata,
    VoteContext,
)
from avr.domain.results import InspectionResult, VoteResult


@dataclass(frozen=True, slots=True)
class ServerPactAssessment:
    """Pure interpretation of a minimized ServerPact response page."""

    status: VoteStatus
    message: str
    next_eligible_at: datetime | None = None


def assess_serverpact_html(
    html: str, *, now: datetime
) -> ServerPactAssessment:
    """Interpret explicit success, cooldown, verification, or failure
    evidence.
    """
    text = page_text(html).casefold()
    if "captcha" in text or "verify you are human" in text:
        return ServerPactAssessment(
            VoteStatus.MANUAL_ACTION_REQUIRED, "Verification required"
        )
    if "successfully voted" in text or "succesfully voted" in text:
        return ServerPactAssessment(
            VoteStatus.SUCCESS, "Explicit success message found"
        )
    if "already voted" in text or "only vote once" in text:
        return ServerPactAssessment(
            VoteStatus.NOT_DUE, "Already voted", now + timedelta(hours=12)
        )
    return ServerPactAssessment(
        VoteStatus.SITE_ERROR, "No recognized response evidence"
    )


class ServerPactAdapter(SiteAdapter):
    """Expose safe parsing while leaving the legacy CAPTCHA workflow
    unsupported.
    """

    metadata = SiteMetadata(
        identifier="serverpact-com",
        name="ServerPact",
        capabilities=AdapterCapabilities(
            nickname_required=True, manual_verification_possible=True
        ),
        default_cooldown=timedelta(hours=12),
        url_patterns=("https://www.serverpact.com/vote-{id}",),
        domains=("serverpact.com", "www.serverpact.com"),
        categories=(SiteCategory.GAME_SERVER,),
        migration_maturity=MigrationMaturity.MANUAL_ONLY,
    )

    def parse_url(self, url: str) -> ParsedProject:
        """Parse the reference `/vote-{id}` URL shape."""
        parsed = urlparse(url)
        path = parsed.path.strip("/")
        if parsed.hostname not in self.metadata.domains or not path.startswith(
            "vote-"
        ):
            raise ValueError(url)
        identifier = path.removeprefix("vote-")
        if not identifier:
            raise ValueError(url)
        return ParsedProject(
            identifier, f"https://www.serverpact.com/vote-{identifier}"
        )

    async def inspect(self, context: VoteContext) -> InspectionResult:
        """Report that live inspection remains deliberately unsupported."""
        return InspectionResult(
            InspectionStatus.UNSUPPORTED,
            "Live inspection is unsupported",
            context.now,
        )

    async def vote(self, context: VoteContext) -> VoteResult:
        """Decline the reference CAPTCHA workflow rather than
        reproducing it.
        """
        return VoteResult(
            VoteStatus.MANUAL_ACTION_REQUIRED,
            "ServerPact verification must be completed manually",
            context.now,
            error_code="manual_verification",
        )
