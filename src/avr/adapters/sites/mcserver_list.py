"""Direct HTTP adapter for mcserver-list.eu."""

import json
from datetime import timedelta
from urllib.parse import quote, urlparse

from avr.adapters.base import SiteAdapter
from avr.domain.enums import (
    InspectionStatus,
    MigrationMaturity,
    SiteCategory,
    VoteStatus,
)
from avr.domain.errors import TransportError
from avr.domain.models import (
    AdapterCapabilities,
    ParsedProject,
    SiteMetadata,
    VoteContext,
)
from avr.domain.results import InspectionResult, VoteResult


class McServerListAdapter(SiteAdapter):
    """Submit one eligible nickname vote and require explicit JSON success."""

    metadata = SiteMetadata(
        identifier="mcserver-list-eu",
        name="MCServerList.eu",
        capabilities=AdapterCapabilities(
            direct_http=True, nickname_required=True
        ),
        default_cooldown=timedelta(hours=2),
        url_patterns=("https://mcserver-list.eu/hlasovat/{id}",),
        domains=("mcserver-list.eu",),
        categories=(SiteCategory.GAME_SERVER,),
        migration_maturity=MigrationMaturity.EXECUTABLE,
    )

    def parse_url(self, url: str) -> ParsedProject:
        """Parse the reference `/hlasovat/{id}` URL shape."""
        parsed = urlparse(url)
        parts = parsed.path.strip("/").split("/")
        if (
            parsed.hostname != "mcserver-list.eu"
            or len(parts) != 2
            or parts[0] != "hlasovat"
        ):
            raise ValueError(url)
        return ParsedProject(
            parts[1], f"https://mcserver-list.eu/hlasovat/{parts[1]}"
        )

    async def inspect(self, context: VoteContext) -> InspectionResult:
        """Decline to call the historical GET endpoint because it
        performs the vote.
        """
        return InspectionResult(
            InspectionStatus.UNSUPPORTED,
            (
                "No proven read-only inspection endpoint;"
                " the historical GET performs a vote"
            ),
            context.now,
            error_code="safe_read_not_proven",
        )

    async def vote(self, context: VoteContext) -> VoteResult:
        """Call the injected API transport and interpret explicit
        structured evidence.
        """
        if context.http is None:
            return VoteResult(
                VoteStatus.CONFIGURATION_ERROR,
                "HTTP transport unavailable",
                context.now,
            )
        if not context.project.nickname:
            return VoteResult(
                VoteStatus.CONFIGURATION_ERROR,
                "A Minecraft nickname is required",
                context.now,
                error_code="nickname_required",
            )
        url = "https://mcserver-list.eu/api/sendvote/{}/{}".format(
            quote(context.project.external_id, safe=""),
            quote(context.project.nickname, safe=""),
        )
        try:
            response = await context.http.request(
                "GET", url, proxy_url=context.proxy_url
            )
        except TransportError as exc:
            return VoteResult(
                VoteStatus.NETWORK_ERROR,
                str(exc),
                context.now,
                retryable=True,
                error_code="transport",
            )
        try:
            payload = json.loads(response.text)
            data = payload["data"]
        except (json.JSONDecodeError, KeyError, TypeError) as exc:
            return VoteResult(
                VoteStatus.SITE_ERROR,
                "Malformed vote API response",
                context.now,
                error_code="malformed_response",
                metadata={"detail": str(exc)},
            )
        if response.status_code == 200 and data.get("status") == "success":
            return VoteResult(
                VoteStatus.SUCCESS,
                "Vote explicitly accepted by API",
                context.now,
            )
        error = str(data.get("error", "unknown_error"))
        if "username_voted" in error:
            eligible = context.now + self.metadata.default_cooldown
            return VoteResult(
                VoteStatus.NOT_DUE,
                "Nickname has already voted",
                context.now,
                next_eligible_at=eligible,
                error_code="already_voted",
            )
        return VoteResult(
            VoteStatus.SITE_ERROR, error, context.now, error_code="api_error"
        )
