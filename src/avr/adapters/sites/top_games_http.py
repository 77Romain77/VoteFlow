"""Opt-in HTTP prototype for Top Serveurs' standalone Turnstile form."""

from dataclasses import replace
from urllib.parse import urljoin, urlsplit

from avr.adapters.base import SiteAdapter
from avr.adapters.sites.priority import PRIORITY_ADAPTERS
from avr.adapters.sites.top_games_form import (
    FormUnavailable,
    browser_challenge,
    parse_vote_form,
)
from avr.adapters.sites.top_games_navigation import top_vote_navigation
from avr.captcha.base import CaptchaError
from avr.domain.enums import InspectionStatus, MigrationMaturity, VoteStatus
from avr.domain.errors import TransportError
from avr.domain.models import AdapterCapabilities, ParsedProject, VoteContext
from avr.domain.results import InspectionResult, VoteResult
from avr.http.client import HttpResponse

_BROWSER = next(
    a for a in PRIORITY_ADAPTERS if a.metadata.identifier == "top-games-net"
)


class TopGamesHttpAdapter(SiteAdapter):
    """Submit once in one HTTP session, with explicit destination checks."""

    metadata = replace(
        _BROWSER.metadata,
        capabilities=AdapterCapabilities(
            direct_http=True, nickname_required=True
        ),
        domains=("top-serveurs.net",),
        migration_maturity=MigrationMaturity.FIXTURE_VALIDATED,
    )

    def parse_url(self, url: str) -> ParsedProject:
        """Retain the existing identity, restricted to the observed host."""
        project = _BROWSER.parse_url(url)
        if top_vote_navigation(project) is None:
            raise ValueError(
                "HTTP mode currently supports only top-serveurs.net"
            )
        return project

    async def inspect(self, context: VoteContext) -> InspectionResult:
        """Fetch and validate a form without a provider call or submission."""
        if context.http is None:
            return InspectionResult(
                InspectionStatus.CONFIGURATION_ERROR,
                "HTTP transport unavailable",
                context.now,
            )
        try:
            project = self.parse_url(context.project.source_url)
            navigation = top_vote_navigation(project)
            assert navigation is not None
            async with context.http.session(
                proxy_url=context.proxy_url
            ) as session:
                response = await session.request(
                    "GET", project.canonical_url, follow_redirects=False
                )
            blocked = self._preflight(response, project.canonical_url)
            if blocked:
                return InspectionResult(
                    InspectionStatus.MANUAL_ACTION_REQUIRED,
                    blocked,
                    context.now,
                    error_code="http_preflight",
                )
            if (
                _BROWSER.assess(response.text, submitted=False).state
                == "cooldown"
            ):
                return InspectionResult(
                    InspectionStatus.NOT_DUE,
                    "Site reports a previous vote or cooldown",
                    context.now,
                )
            parse_vote_form(response.text, project.canonical_url, navigation)
        except FormUnavailable:
            return InspectionResult(
                InspectionStatus.SITE_CHANGED,
                (
                    "Static vote form or Turnstile configuration unavailable; "
                    "no provider task created"
                ),
                context.now,
                error_code="http_form_unavailable",
            )
        except ValueError:
            return InspectionResult(
                InspectionStatus.UNSUPPORTED,
                "HTTP mode currently supports only top-serveurs.net",
                context.now,
            )
        except TransportError:
            return InspectionResult(
                InspectionStatus.NETWORK_ERROR,
                "Could not load the HTTP voting page",
                context.now,
            )
        return InspectionResult(
            InspectionStatus.COMPLETED,
            "HTTP form recognized; no CAPTCHA task created or vote submitted",
            context.now,
            metadata={
                "transport": "http",
                "form_found": True,
                "sitekey_found": True,
            },
        )

    @staticmethod
    def _preflight(response: HttpResponse, expected_url: str) -> str | None:
        if browser_challenge(response):
            return (
                "Cloudflare browser challenge encountered; HTTP mode stopped "
                "before creating a CAPTCHA task"
            )
        if response.status_code != 200 or response.url != expected_url:
            return (
                "HTTP voting page did not match the supported response; "
                "no provider task created"
            )
        return None

    async def vote(self, context: VoteContext) -> VoteResult:
        """Use fresh form values and a single solution without replay/retry."""
        if (
            not context.project.nickname
            or context.http is None
            or context.captcha is None
        ):
            return VoteResult(
                VoteStatus.CONFIGURATION_ERROR,
                (
                    "HTTP voting requires a nickname, HTTP transport "
                    "and configured CAPTCHA provider"
                ),
                context.now,
            )
        submitted = False
        solver_called = False
        try:
            project = self.parse_url(context.project.source_url)
            navigation = top_vote_navigation(project)
            assert navigation is not None
            async with context.http.session(
                proxy_url=context.proxy_url
            ) as session:
                response = await session.request(
                    "GET", project.canonical_url, follow_redirects=False
                )
                blocked = self._preflight(response, project.canonical_url)
                if blocked:
                    return VoteResult(
                        VoteStatus.MANUAL_ACTION_REQUIRED,
                        blocked,
                        context.now,
                        error_code="http_preflight",
                    )
                assessment = _BROWSER.assess(response.text, submitted=False)
                if assessment.state == "cooldown":
                    return VoteResult(
                        VoteStatus.NOT_DUE,
                        "Site reports a previous vote or cooldown",
                        context.now,
                        next_eligible_at=context.now
                        + (assessment.delay or self.metadata.default_cooldown),
                    )
                form = parse_vote_form(
                    response.text, project.canonical_url, navigation
                )
                solver_called = True
                solution = await context.captcha.solve(
                    form.challenge, proxy_url=context.proxy_url
                )
                submitted = True  # A timeout after this point is ambiguous.
                origin = urlsplit(project.canonical_url)
                response = await session.request(
                    "POST",
                    navigation.submit_url,
                    data={
                        "_token": form.csrf,
                        "playername": context.project.nickname,
                        "cf-turnstile-response": solution.token,
                        "cloudflare-token-captcha": solution.token,
                    },
                    headers={
                        "Origin": f"{origin.scheme}://{origin.netloc}",
                        "Referer": project.canonical_url,
                    },
                    follow_redirects=False,
                )
                if response.url != navigation.submit_url:
                    return self._unconfirmed(context)
                if response.status_code in (302, 303):
                    location = response.headers.get("location", "")
                    if (
                        not location
                        or urljoin(response.url, location)
                        != navigation.success_url
                    ):
                        return self._unconfirmed(context)
                    response = await session.request(
                        "GET", navigation.success_url, follow_redirects=False
                    )
                if (
                    response.status_code == 200
                    and navigation.accepts_result(response.url)
                    and not browser_challenge(response)
                    and _BROWSER.assess(response.text, submitted=True).state
                    == "success"
                ):
                    return VoteResult(
                        VoteStatus.SUCCESS,
                        "Vote confirmed by the site",
                        context.now,
                        metadata={
                            "transport": "http",
                            "submission_attempted": True,
                        },
                    )
                return self._unconfirmed(context)
        except CaptchaError as exc:
            return VoteResult(
                VoteStatus.MANUAL_ACTION_REQUIRED,
                str(exc),
                context.now,
                error_code=exc.code,
                metadata={"transport": "http", "submission_attempted": False},
            )
        except FormUnavailable:
            return VoteResult(
                VoteStatus.MANUAL_ACTION_REQUIRED,
                (
                    "Static vote form or Turnstile configuration unavailable; "
                    "no provider task created"
                ),
                context.now,
                error_code="http_form_unavailable",
            )
        except ValueError:
            if submitted:
                return self._unconfirmed(context)
            return VoteResult(
                VoteStatus.CONFIGURATION_ERROR,
                "Unsupported HTTP workflow configuration",
                context.now,
            )
        except TransportError:
            if submitted:
                return self._unconfirmed(context)
            return VoteResult(
                VoteStatus.NETWORK_ERROR,
                "Could not load the HTTP voting page",
                context.now,
                retryable=False,
                metadata={"captcha_requested": solver_called},
            )

    @staticmethod
    def _unconfirmed(context: VoteContext) -> VoteResult:
        return VoteResult(
            VoteStatus.MANUAL_ACTION_REQUIRED,
            (
                "HTTP submission was attempted but success could not "
                "be confirmed; "
                "review the execution before retrying"
            ),
            context.now,
            error_code="unconfirmed_submission",
            metadata={"transport": "http", "submission_attempted": True},
        )
