"""Bounded, fixture-proven runtime shared by two ListForge integrations."""

from dataclasses import dataclass, replace
from datetime import timedelta
from html.parser import HTMLParser
from urllib.parse import urljoin, urlparse

from avr.adapters.families.path_browser import (
    BrowserSiteConfig,
    PathBrowserAdapter,
)
from avr.domain.enums import InspectionStatus, MigrationMaturity, VoteStatus
from avr.domain.errors import TransportError
from avr.domain.models import SiteMetadata, VoteContext
from avr.domain.results import InspectionResult, VoteResult


@dataclass(frozen=True, slots=True)
class ListForgeForm:
    """Ordinary ListForge vote-form fields extracted without side effects."""

    action: str
    token: str
    nickname_field: str


class _FormParser(HTMLParser):
    def __init__(self) -> None:
        super().__init__()
        self.action = ""
        self.token = ""
        self.nickname_field = ""

    def handle_starttag(
        self, tag: str, attrs: list[tuple[str, str | None]]
    ) -> None:
        values = dict(attrs)
        if tag == "form" and values.get("data-listforge-vote") == "true":
            self.action = values.get("action") or ""
        if tag != "input":
            return
        name = values.get("name") or ""
        if name == "csrf_token":
            self.token = values.get("value") or ""
        elif name == "player":
            self.nickname_field = name


def parse_listforge_form(html: str) -> ListForgeForm:
    """Parse the fixture-proven ListForge form contract or reject ambiguity."""
    parser = _FormParser()
    parser.feed(html)
    if not parser.action:
        raise ValueError(
            "ListForge vote form action is missing or unsupported"
        )
    if not parser.token or parser.nickname_field != "player":
        raise ValueError("ListForge vote form fields are incomplete")
    return ListForgeForm(parser.action, parser.token, parser.nickname_field)


def listforge_outcome(html: str) -> str:
    """Interpret only the paired-fixture, site-specific outcome codes."""
    if (
        'data-vote-result="accepted"' in html
        and "LISTFORGE_VOTE_ACCEPTED" in html
    ):
        return "success"
    if (
        'data-vote-result="rejected"' in html
        and "LISTFORGE_VOTE_REJECTED" in html
    ):
        return "failure"
    if (
        'data-vote-result="already-voted"' in html
        and "LISTFORGE_ALREADY_VOTED" in html
    ):
        return "not_due"
    if 'data-verification="captcha"' in html:
        return "manual"
    return "unknown"


def parse_listforge_cooldown(html: str) -> timedelta | None:
    """Parse the explicit integer-minute cooldown attached to an
    already-voted result.
    """
    marker = 'data-cooldown-minutes="'
    if marker not in html:
        return None
    value = html.split(marker, 1)[1].split('"', 1)[0]
    if not value.isdigit():
        return None
    return timedelta(minutes=int(value))


class ListForgeAdapter(PathBrowserAdapter):
    """Execute the independently fixture-proven ARK/Rust ListForge form
    flow.
    """

    def __init__(self, config: BrowserSiteConfig) -> None:
        super().__init__(config)
        self.metadata = dataclass_replace_maturity(self.metadata)

    async def inspect(self, context: VoteContext) -> InspectionResult:
        """Fetch and validate the ordinary vote form without submitting it."""
        if not context.project.nickname:
            return InspectionResult(
                InspectionStatus.CONFIGURATION_ERROR,
                "Nickname is required",
                context.now,
                error_code="nickname_required",
            )
        if context.http is None:
            return InspectionResult(
                InspectionStatus.CONFIGURATION_ERROR,
                "HTTP transport unavailable",
                context.now,
            )
        try:
            async with context.http.session(
                proxy_url=context.proxy_url
            ) as session:
                response = await session.request(
                    "GET", context.project.source_url
                )
            if (
                response.status_code != 200
                or response.url != context.project.source_url
            ):
                raise ValueError("unexpected form destination")
            outcome = listforge_outcome(response.text)
            if outcome == "manual":
                return InspectionResult(
                    InspectionStatus.MANUAL_ACTION_REQUIRED,
                    "Manual verification is required",
                    context.now,
                    error_code="verification",
                )
            if outcome == "not_due":
                return InspectionResult(
                    InspectionStatus.NOT_DUE,
                    "Site reports an existing vote",
                    context.now,
                )
            form = parse_listforge_form(response.text)
            validate_listforge_action(
                form.action,
                canonical_url=context.project.source_url,
                integration_domain=self.metadata.domains[0],
                external_id=context.project.external_id,
            )
        except TransportError:
            return InspectionResult(
                InspectionStatus.NETWORK_ERROR,
                "Vote form request failed",
                context.now,
            )
        except ValueError:
            return InspectionResult(
                InspectionStatus.SITE_CHANGED,
                "Unsupported vote form",
                context.now,
                error_code="form_changed",
            )
        return InspectionResult(
            InspectionStatus.COMPLETED,
            "Eligible vote form verified",
            context.now,
        )

    async def vote(self, context: VoteContext) -> VoteResult:
        """Submit a nickname and CSRF token, accepting only explicit
        outcome evidence.
        """
        if not context.project.nickname:
            return VoteResult(
                VoteStatus.CONFIGURATION_ERROR,
                "Nickname is required",
                context.now,
                error_code="nickname_required",
            )
        if context.http is None:
            return VoteResult(
                VoteStatus.CONFIGURATION_ERROR,
                "HTTP transport unavailable",
                context.now,
            )
        try:
            async with context.http.session(
                proxy_url=context.proxy_url
            ) as session:
                form_response = await session.request(
                    "GET", context.project.source_url
                )
                form = parse_listforge_form(form_response.text)
                submission_url = validate_listforge_action(
                    form.action,
                    canonical_url=context.project.source_url,
                    integration_domain=self.metadata.domains[0],
                    external_id=context.project.external_id,
                )
                response = await session.request(
                    "POST",
                    submission_url,
                    data={
                        "csrf_token": form.token,
                        form.nickname_field: context.project.nickname,
                    },
                )
        except TransportError:
            return VoteResult(
                VoteStatus.NETWORK_ERROR, "Vote request failed", context.now
            )
        except ValueError:
            return VoteResult(
                VoteStatus.SITE_ERROR, "Unsupported vote form", context.now
            )
        outcome = listforge_outcome(response.text)
        if outcome == "success":
            return VoteResult(
                VoteStatus.SUCCESS,
                "ListForge vote acceptance verified",
                context.now,
            )
        if outcome == "manual":
            return VoteResult(
                VoteStatus.MANUAL_ACTION_REQUIRED,
                "Manual verification is required",
                context.now,
                error_code="verification",
            )
        if outcome == "not_due":
            cooldown = parse_listforge_cooldown(response.text)
            return VoteResult(
                VoteStatus.NOT_DUE,
                "Site reports that this player already voted",
                context.now,
                detected_cooldown=cooldown,
                next_eligible_at=context.now + cooldown if cooldown else None,
            )
        return VoteResult(
            VoteStatus.SITE_ERROR,
            "ListForge rejected or did not explicitly accept the vote",
            context.now,
            error_code="site_failure"
            if outcome == "failure"
            else "unknown_response",
        )


def validate_listforge_action(
    action: str,
    *,
    canonical_url: str,
    integration_domain: str,
    external_id: str,
) -> str:
    """Resolve an untrusted form action only inside the exact HTTPS
    integration target.
    """
    resolved = urlparse(urljoin(canonical_url, action))
    expected_path = f"/server/{external_id}/vote"
    if (
        resolved.scheme != "https"
        or resolved.hostname != integration_domain
        or resolved.port is not None
        or resolved.username is not None
        or resolved.password is not None
        or resolved.path != expected_path
        or resolved.params
        or resolved.query
        or resolved.fragment
    ):
        raise ValueError(
            "ListForge vote form action has an unsafe destination"
        )
    return resolved.geturl()


def dataclass_replace_maturity(metadata: SiteMetadata) -> SiteMetadata:
    """Return metadata marked executable without weakening its other
    capabilities.
    """
    return replace(
        metadata,
        capabilities=replace(
            metadata.capabilities, direct_http=True, browser_required=False
        ),
        migration_maturity=MigrationMaturity.EXECUTABLE,
    )
