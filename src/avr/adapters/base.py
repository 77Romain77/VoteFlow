"""Site adapter contract."""

from abc import ABC, abstractmethod
from datetime import datetime

from avr.domain.models import ParsedProject, SiteMetadata, VoteContext
from avr.domain.results import InspectionResult, VoteResult


class SiteAdapter(ABC):
    """Contract implemented by every rating-site integration."""

    metadata: SiteMetadata

    @abstractmethod
    def parse_url(self, url: str) -> ParsedProject:
        """Parse and canonicalize a supported URL."""

    @abstractmethod
    async def inspect(self, context: VoteContext) -> InspectionResult:
        """Inspect eligibility without submitting a vote."""

    @abstractmethod
    async def vote(self, context: VoteContext) -> VoteResult:
        """Submit one ordinary eligible vote."""

    def calculate_next_vote(
        self, result: VoteResult, *, now: datetime
    ) -> datetime | None:
        """Calculate persistence time from explicit or default cooldown
        data.
        """
        if result.next_eligible_at:
            return result.next_eligible_at
        cooldown = result.detected_cooldown
        if result.status.value == "success" and cooldown is None:
            cooldown = self.metadata.default_cooldown
        return now + cooldown if cooldown else None
