"""Deterministic adapters demonstrating direct and browser paths."""

from datetime import timedelta
from urllib.parse import urlparse

from avr.adapters.base import SiteAdapter
from avr.adapters.families.path_browser import page_text
from avr.adapters.sites.task_eight import (
    MinecraftServersAdapter,
    assess_task_eight_fixture,
    parse_minecraftservers_cooldown,
)
from avr.domain.enums import InspectionStatus, VoteStatus
from avr.domain.errors import TransportError
from avr.domain.models import (
    AdapterCapabilities,
    ParsedProject,
    SiteMetadata,
    VoteContext,
)
from avr.domain.results import InspectionResult, VoteResult


class MockDirectAdapter(SiteAdapter):
    """Side-effect-free direct adapter used for architecture validation."""

    metadata = SiteMetadata(
        "mock-direct",
        "Mock Direct",
        AdapterCapabilities(direct_http=True),
        timedelta(hours=24),
        ("https://mock.avr.test/projects/{id}",),
        reference_catalog=False,
    )

    def parse_url(self, url: str) -> ParsedProject:
        """Parse the deterministic direct URL."""
        parsed = urlparse(url)
        parts = parsed.path.strip("/").split("/")
        if (
            parsed.hostname != "mock.avr.test"
            or len(parts) != 2
            or parts[0] != "projects"
            or not parts[1]
        ):
            raise ValueError(url)
        return ParsedProject(
            parts[1], f"https://mock.avr.test/projects/{parts[1]}"
        )

    async def inspect(self, context: VoteContext) -> InspectionResult:
        """Report eligibility for the deterministic adapter."""
        return InspectionResult(
            InspectionStatus.COMPLETED, "eligible", context.now
        )

    async def vote(self, context: VoteContext) -> VoteResult:
        """Use the injected transport and interpret a compact fixture
        response.
        """
        if context.http is None:
            return VoteResult(
                VoteStatus.CONFIGURATION_ERROR,
                "HTTP transport unavailable",
                context.now,
                error_code="http_missing",
            )
        try:
            response = await context.http.request(
                "POST",
                context.project.source_url + "/vote",
                proxy_url=context.proxy_url,
            )
        except TransportError as exc:
            return VoteResult(
                VoteStatus.NETWORK_ERROR,
                str(exc),
                context.now,
                retryable=True,
                error_code="transport",
            )
        if response.status_code == 200 and "accepted" in response.text.lower():
            return VoteResult(
                VoteStatus.SUCCESS,
                "Vote accepted",
                context.now,
                metadata={"status_code": response.status_code},
            )
        return VoteResult(
            VoteStatus.SITE_ERROR,
            "Site did not accept vote",
            context.now,
            error_code="rejected",
        )


# Backwards-compatible name with the one authoritative implementation.
MinecraftServersBrowserAdapter = MinecraftServersAdapter


def assess_minecraftservers_html(html: str) -> tuple[str, timedelta | None]:
    """Assess minimized MinecraftServers.org DOM evidence without
    browser side effects.
    """
    outcome = assess_task_eight_fixture("minecraftservers-org", html)
    cooldown = parse_minecraftservers_cooldown(page_text(html))
    return ("cooldown" if outcome == "not_due" else outcome), cooldown
