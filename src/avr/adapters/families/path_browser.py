"""Composable path-based browser site family."""

import re
from dataclasses import dataclass
from datetime import timedelta
from html.parser import HTMLParser
from urllib.parse import urlparse

from avr.adapters.base import SiteAdapter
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


class _TextParser(HTMLParser):
    def __init__(self) -> None:
        super().__init__()
        self.parts: list[str] = []

    def handle_data(self, data: str) -> None:
        self.parts.append(data)


@dataclass(frozen=True, slots=True)
class BrowserSiteConfig:
    """Typed configuration for a path-based browser integration."""

    identifier: str
    name: str
    domains: tuple[str, ...]
    path_pattern: str
    canonical_template: str
    cooldown: timedelta
    nickname_required: bool = True
    success_marker: str | None = None
    failure_marker: str | None = None
    maturity: MigrationMaturity = MigrationMaturity.FIXTURE_VALIDATED


def page_text(html: str) -> str:
    """Extract normalized visible text from a minimized HTML representation."""
    parser = _TextParser()
    parser.feed(html)
    return " ".join(" ".join(parser.parts).split())


def parse_relative_cooldown(html: str) -> timedelta | None:
    """Parse an explicit synthetic hours/minutes cooldown representation."""
    match = re.search(r'data-cooldown-(hours|minutes)=["\'](\d+)["\']', html)
    if match is None:
        return None
    value = int(match.group(2))
    return timedelta(**{match.group(1): value})


class PathBrowserAdapter(SiteAdapter):
    """Browser adapter composed from typed path and evidence configuration."""

    def __init__(self, config: BrowserSiteConfig) -> None:
        self.config = config
        self._path = re.compile(config.path_pattern)
        self.metadata = SiteMetadata(
            identifier=config.identifier,
            name=config.name,
            capabilities=AdapterCapabilities(
                browser_required=True,
                nickname_required=config.nickname_required,
                manual_verification_possible=True,
            ),
            default_cooldown=config.cooldown,
            url_patterns=(config.canonical_template.format(id="{id}"),),
            domains=config.domains,
            categories=(SiteCategory.GAME_SERVER,),
            migration_maturity=config.maturity,
        )

    def parse_url(self, url: str) -> ParsedProject:
        """Parse a configured site path deterministically."""
        parsed = urlparse(url)
        if (
            parsed.scheme not in {"http", "https"}
            or parsed.hostname not in self.config.domains
        ):
            raise ValueError(url)
        match = self._path.fullmatch(parsed.path)
        if match is None or not match.group("id"):
            raise ValueError(url)
        identifier = match.group("id")
        return ParsedProject(
            identifier, self.config.canonical_template.format(id=identifier)
        )

    async def inspect(self, context: VoteContext) -> InspectionResult:
        """Report that live browser inspection is deliberately unsupported."""
        return InspectionResult(
            InspectionStatus.UNSUPPORTED,
            "Live inspection is not implemented",
            context.now,
        )

    async def vote(self, context: VoteContext) -> VoteResult:
        """Require site-specific evidence and an actual action before
        success.
        """
        if context.browser is None:
            return VoteResult(
                VoteStatus.CONFIGURATION_ERROR,
                "Browser transport unavailable",
                context.now,
                error_code="browser_missing",
            )
        async with context.browser.session(
            proxy_url=context.proxy_url
        ) as session:
            outcome = await session.navigate(context.project.source_url)
        if (
            "captcha" in outcome.visible_text.casefold()
            or "verification required" in outcome.visible_text.casefold()
        ):
            return VoteResult(
                VoteStatus.MANUAL_ACTION_REQUIRED,
                "Manual verification is required",
                context.now,
                error_code="verification",
            )
        marker = self.config.success_marker
        if (
            marker is not None
            and outcome.action_performed
            and marker.casefold() in outcome.visible_text.casefold()
        ):
            return VoteResult(
                VoteStatus.SUCCESS,
                "Site-specific success verified",
                context.now,
            )
        failure_marker = self.config.failure_marker
        if (
            failure_marker is not None
            and outcome.action_performed
            and failure_marker.casefold() in outcome.visible_text.casefold()
        ):
            return VoteResult(
                VoteStatus.SITE_ERROR,
                "Site-specific failure verified",
                context.now,
                error_code="site_failure",
            )
        return VoteResult(
            VoteStatus.SKIPPED,
            (
                "Browser submission is unsupported withou"
                "t verified site-specific evidence"
            ),
            context.now,
            error_code="submission_unsupported",
        )
