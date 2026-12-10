"""Python workflows for the four priority French rating sites.

Selectors and cooldowns were reviewed against JustMordeckai's upstream
scripts on 2026-10-13. Synthetic fixtures validate behavior; live operator
validation is tracked separately in docs/operator-validation.md.
"""

import asyncio
import re
import sys
from dataclasses import asdict, dataclass, field, replace
from datetime import UTC, datetime, timedelta
from time import monotonic
from urllib.parse import urlsplit

from bs4 import BeautifulSoup

from avr.adapters.base import SiteAdapter
from avr.adapters.sites.csrf_recovery import (
    is_csrf_rejection,
    rejected_post,
    retry_form_present,
)
from avr.adapters.sites.top_games_navigation import top_vote_navigation
from avr.browser.captcha import (
    CaptchaBrowserSession,
    CaptchaTarget,
    RejectedFormRecovery,
)
from avr.browser.client import BrowserEvidence, BrowserSession
from avr.browser.errors import BrowserError, browser_error_kind
from avr.captcha.base import CaptchaError
from avr.domain.enums import InspectionStatus, MigrationMaturity, VoteStatus
from avr.domain.models import (
    AdapterCapabilities,
    ParsedProject,
    SiteMetadata,
    VoteContext,
)
from avr.domain.results import InspectionResult, VoteResult


@dataclass(frozen=True, slots=True)
class Assessment:
    """Pure interpretation of one site-specific DOM snapshot."""

    state: str
    message: str
    delay: timedelta | None = None
    eligible_at: datetime | None = None
    verification_kind: str | None = None
    error_kind: str | None = None


def duration(text: str) -> timedelta | None:
    """Read French or compact hour/minute/second durations."""
    matches = re.findall(
        r"(\d+)\s*(heures?|minutes?|secondes?|h|m|s)\b", text.lower()
    )
    seconds = sum(
        int(n) * {"h": 3600, "m": 60, "s": 1}[unit[0]] for n, unit in matches
    )
    return timedelta(seconds=seconds) if seconds > 0 else None


def _remove_hidden_content(soup: BeautifulSoup) -> None:
    for hidden in soup.select('[hidden], [aria-hidden="true"], script, style'):
        hidden.decompose()


def visible_dom(html: str) -> BeautifulSoup:
    """Discard hidden content before assessing the current workflow."""
    soup = BeautifulSoup(html, "html.parser")
    _remove_hidden_content(soup)
    return soup


@dataclass(frozen=True, slots=True)
class Recipe:
    """Site-owned selectors and URL identity."""

    identifier: str
    domains: tuple[str, ...]
    nickname: str
    submit: str
    success: str
    errors: str
    cooldown: timedelta


@dataclass(slots=True)
class _InspectionProgress:
    stage: str = "session_open"
    evidence: BrowserEvidence | None = None
    assessment: Assessment | None = None
    verification_seen: bool = False
    captcha_kinds: set[bool] = field(default_factory=set)


@dataclass(slots=True)
class _VoteProgress:
    stage: str = "session_open"
    evidence: BrowserEvidence | None = None
    assessment: str = "unknown"
    verification_seen: bool = False
    captcha_kinds: set[bool] = field(default_factory=set)
    nickname_filled: bool = False
    submitted: bool = False
    submissions: int = 0
    csrf_retries: int = 0


class PriorityAdapter(SiteAdapter):
    """A bounded browser workflow with explicit submission evidence."""

    def __init__(self, recipe: Recipe, *, result_timeout: float = 20) -> None:
        self.recipe = recipe
        self.result_timeout = result_timeout
        self.metadata = SiteMetadata(
            recipe.identifier,
            recipe.domains[0],
            AdapterCapabilities(
                browser_required=True,
                nickname_required=True,
                manual_verification_possible=True,
            ),
            recipe.cooldown,
            tuple(f"https://{d}/..." for d in recipe.domains),
            domains=recipe.domains,
            migration_maturity=MigrationMaturity.EXECUTABLE,
        )

    def parse_url(self, url: str) -> ParsedProject:
        """Accept exact site hosts and recognized page/vote URL shapes."""
        parsed = urlsplit(url)
        host = (parsed.hostname or "").removeprefix("www.")
        if (
            parsed.scheme not in ("http", "https")
            or host not in self.recipe.domains
            or parsed.username
            or parsed.password
            or parsed.port not in (None, 80, 443)
        ):
            raise ValueError("unsupported host")
        path = parsed.path.strip("/")
        if not re.fullmatch(r"[a-zA-Z0-9_./-]+", path) or ".." in path:
            raise ValueError("invalid project path")
        parts = path.split("/")
        kind = self.recipe.identifier
        if kind == "top-games-net":
            if len(parts) == 3 and parts[1] == "vote":
                parts.pop(1)
            if len(parts) != 2:
                raise ValueError("expected /game/server or /game/vote/server")
            identifier = "/".join(parts)
            path = f"{parts[0]}/vote/{parts[1]}"
        elif kind == "serveur-prive-net":
            if parts[-1] == "vote":
                parts.pop()
            if len(parts) == 3 and parts[0] in ("fr", "en"):
                parts.pop(0)
            if len(parts) != 2:
                raise ValueError("expected /game/server/vote")
            identifier = "/".join(parts)
            path = identifier + "/vote"
        elif kind == "serveur-minecraft-com":
            if len(parts) != 1 or not parts[0].isdigit():
                raise ValueError("expected a numeric server ID")
            identifier = path
        elif parts[0] == "serveur":
            if (
                len(parts) not in (2, 3)
                or not parts[1].isdigit()
                or (len(parts) == 3 and parts[2] != "voter")
            ):
                raise ValueError("expected /serveur/ID/voter")
            identifier = parts[1]
            path = f"serveur/{identifier}/voter"
        else:
            if parts[-1] == "vote":
                parts.pop()
            if len(parts) != 2 or parts[0] != "serveurs":
                raise ValueError("expected /serveurs/name.id/vote")
            identifier = parts[1]
            path = f"serveurs/{identifier}/vote"
        return ParsedProject(identifier, f"https://{host}/{path}")

    def assess(
        self,
        html: str,
        *,
        submitted: bool,
        ignore_csrf_rejection: bool = False,
    ) -> Assessment:
        """Read verification metadata and visible site-specific outcomes."""
        soup = BeautifulSoup(html, "html.parser")
        # Browser snapshots mark head/title as hidden because their computed
        # display is none. Read document metadata before pruning hidden DOM.
        title = (
            soup.title.get_text(strip=True).casefold() if soup.title else ""
        )
        if title in (
            "just a moment...",
            "just a moment…",
        ):
            return Assessment(
                "manual",
                "Waiting for browser verification on the site",
                verification_kind="browser_challenge",
            )
        _remove_hidden_content(soup)
        if title == "attention required! | cloudflare" and any(
            heading.get_text(" ", strip=True).casefold()
            == "sorry, you have been blocked"
            for heading in soup.select("h1")
        ):
            return Assessment(
                "blocked",
                "Cloudflare has blocked access to this site; "
                "contact the site owner",
                error_kind="access_blocked",
            )
        r = self.recipe
        kind = r.identifier
        error = " ".join(
            el.get_text(" ", strip=True) for el in soup.select(r.errors)
        )
        low = error.casefold()
        if kind == "serveur-minecraft-com" and is_csrf_rejection(error):
            if not ignore_csrf_rejection:
                return Assessment("error", error, error_kind="csrf_rejected")
            error = ""
        if error:
            if any(
                word in low
                for word in (
                    "déjà voté",
                    "devez attendre",
                    "avant de pouvoir",
                    "once at the same time",
                )
            ):
                return Assessment(
                    "cooldown", error, duration(error) or r.cooldown
                )
            if "captcha" in low:
                return Assessment(
                    "manual",
                    "Complete the site's CAPTCHA in the browser",
                    verification_kind="site_captcha",
                )
            return Assessment(
                "error",
                error,
                error_kind="internal_error"
                if re.search(
                    r"\b(erreur interne|internal (server )?error)\b", low
                )
                else None,
            )
        if kind == "serveur-prive-net":
            counter = soup.select_one(".message-blured [data-counter]")
            if counter is not None and not submitted:
                try:
                    instant = datetime.fromisoformat(
                        str(counter.get("data-counter"))
                    )
                    if instant.tzinfo is None:
                        raise ValueError
                    return Assessment(
                        "cooldown",
                        "Site cooldown",
                        eligible_at=instant.astimezone(UTC),
                    )
                except ValueError:
                    return Assessment("cooldown", "Site cooldown", r.cooldown)
        if kind == "top-games-net" and soup.select_one(
            ".vote-cooldown-section, #voteTimer"
        ):
            digits = [
                soup.select_one(f'#digitalCountdown [data-unit="{unit}"]')
                for unit in ("hours", "minutes", "seconds")
            ]
            delay = None
            if all(digits):
                try:
                    h, m, s = [
                        int(el.get_text(strip=True)) for el in digits if el
                    ]
                    delay = timedelta(hours=h, minutes=m, seconds=s)
                except ValueError:
                    pass
            timer = soup.select_one("#voteTimer")
            delay = delay or (duration(timer.get_text(" ")) if timer else None)
            return Assessment("cooldown", "Site cooldown", delay or r.cooldown)
        if kind == "serveur-minecraft-com" and any(
            "vous avez déjà voté pour ce serveur" in el.get_text().casefold()
            for el in soup.select("div.row p")
        ):
            return Assessment("cooldown", "Site cooldown", r.cooldown)
        success = soup.select_one(r.success)
        if success is not None:
            if kind == "serveur-minecraft-vote-fr":
                if "félicitation" not in success.get_text().casefold():
                    success = None
            elif (
                kind == "serveur-minecraft-com"
                and "vot" not in success.get_text().casefold()
            ):
                success = None
        if success is not None:
            if submitted:
                return Assessment("success", "Vote confirmed by the site")
            return Assessment(
                "cooldown",
                "Previous vote confirmation is already present",
                r.cooldown,
            )
        if kind == "serveur-minecraft-vote-fr":
            toast = soup.select_one(".toast-container")
            if toast and toast.get_text(strip=True):
                text = toast.get_text(" ", strip=True)
                if "devez attendre" in text.casefold():
                    return Assessment(
                        "cooldown", text, duration(text) or r.cooldown
                    )
                return Assessment("error", text)
        if soup.select_one("#challenge-running, #challenge-stage"):
            return Assessment(
                "manual",
                "Waiting for browser verification on the site",
                verification_kind="browser_challenge",
            )
        tokens = soup.select(
            '[name="mtcaptcha-verifiedtoken"], input.mtcaptcha-verifiedtoken, '
            '[name="g-recaptcha-response"], '
            '[name="h-captcha-response"], [name="cf-turnstile-response"]'
        )
        verified = any(
            str(el.get("value", "")).strip() or el.get_text(strip=True)
            for el in tokens
        )
        if not verified and (
            tokens
            or soup.select_one(
                ".mtcaptcha, .g-recaptcha, .h-captcha, .cf-turnstile, "
                'iframe[src*="challenges.cloudflare.com"]'
            )
        ):
            return Assessment(
                "manual",
                "Complete the site's CAPTCHA in the browser",
                verification_kind="site_captcha",
            )
        if soup.select_one('.fc-dialog-container, form[action*="login"]'):
            return Assessment(
                "manual",
                "Complete the consent or login in the browser",
                verification_kind="login_or_consent",
            )
        button = soup.select_one(r.submit)
        nickname = soup.select_one(r.nickname)
        if nickname is not None and button is not None:
            if button.has_attr("disabled"):
                if not str(nickname.get("value", "")).strip():
                    return Assessment(
                        "input_required",
                        "Vote form recognized; enter the nickname to continue",
                    )
                return Assessment(
                    "manual",
                    "Waiting for the site to enable voting",
                    verification_kind="form_disabled",
                )
            return Assessment("ready", "Vote form recognized")
        return Assessment(
            "unknown", "Expected vote form or outcome is missing"
        )

    def outcome(
        self,
        assessment: Assessment,
        context: VoteContext,
        *,
        submitted: bool = False,
    ) -> VoteResult:
        """Map a pure assessment to a domain result with UTC eligibility."""
        statuses = {
            "success": VoteStatus.SUCCESS,
            "cooldown": VoteStatus.NOT_DUE,
            "manual": VoteStatus.MANUAL_ACTION_REQUIRED,
            "blocked": VoteStatus.MANUAL_ACTION_REQUIRED,
        }
        now = datetime.now(UTC)
        eligible = assessment.eligible_at
        if assessment.state == "cooldown" and eligible is None:
            eligible = now + (assessment.delay or self.recipe.cooldown)
        uncertain = submitted and (
            assessment.state in ("manual", "blocked")
            or assessment.error_kind == "internal_error"
        )
        return VoteResult(
            statuses.get(assessment.state, VoteStatus.SITE_ERROR),
            assessment.message,
            context.now,
            next_eligible_at=eligible,
            error_code="unconfirmed_submission"
            if uncertain
            else "access_blocked"
            if assessment.state == "blocked"
            else "csrf_rejected"
            if assessment.error_kind == "csrf_rejected"
            else None,
            metadata={"site_error_kind": assessment.error_kind}
            if assessment.error_kind
            else {},
        )

    def browser_captcha_target(self, source_url: str) -> CaptchaTarget | None:
        """Describe the supported provider workflow for this canonical page."""
        project = self.parse_url(source_url)
        if self.recipe.identifier == "top-games-net":
            navigation = top_vote_navigation(project)
            if navigation is not None:
                return CaptchaTarget(
                    source_url,
                    navigation.submit_url,
                    "form#voteForm",
                    ("cf-turnstile-response", "cloudflare-token-captcha"),
                )
        elif self.recipe.identifier == "serveur-prive-net":
            return CaptchaTarget(
                source_url,
                project.canonical_url + "/form/ajax",
                "form#voteForm",
                ("mtcaptcha-verifiedtoken",),
                "mtcaptcha",
            )
        elif self.recipe.identifier == "serveur-minecraft-com":
            return CaptchaTarget(
                source_url,
                project.canonical_url,
                'form[name="form"]',
                ("g-recaptcha-response",),
                "recaptcha_v2",
            )
        return None

    async def _prepare_captcha(
        self,
        context: VoteContext,
        browser: BrowserSession,
        *,
        inspection: bool,
    ) -> CaptchaBrowserSession | None:
        if context.captcha is None:
            return None
        target = self.browser_captcha_target(context.project.source_url)
        if target is None or not isinstance(browser, CaptchaBrowserSession):
            raise CaptchaError(
                "captcha_configuration",
                "Browser CAPTCHA mode is unavailable "
                "for this adapter or browser",
            )
        await browser.enable_captcha(
            target,
            inspection=inspection,
        )
        return browser

    async def inspect(self, context: VoteContext) -> InspectionResult:
        """Wait for a readable workflow without filling or submitting it."""
        if context.browser is None:
            return InspectionResult(
                InspectionStatus.CONFIGURATION_ERROR,
                "Browser unavailable",
                context.now,
            )
        progress = _InspectionProgress()
        try:
            async with context.browser.session(
                proxy_url=context.proxy_url
            ) as browser:
                result = await self._inspect_in_session(
                    context, browser, progress
                )
                progress.stage = "session_close"
        except CaptchaError as exc:
            result = InspectionResult(
                InspectionStatus.MANUAL_ACTION_REQUIRED,
                str(exc),
                context.now,
                error_code=exc.code,
            )
        except BrowserError as exc:
            result = self._inspection_failure(context, progress, exc)
        except ValueError:
            result = InspectionResult(
                InspectionStatus.CONFIGURATION_ERROR,
                "Invalid browser or inspection configuration",
                context.now,
                error_code="browser_configuration",
            )
        return replace(
            result,
            metadata={
                **self._inspection_diagnostics(progress),
                **result.metadata,
            },
        )

    async def _inspect_in_session(
        self,
        context: VoteContext,
        browser: BrowserSession,
        progress: _InspectionProgress,
    ) -> InspectionResult:
        captcha_browser = await self._prepare_captcha(
            context, browser, inspection=True
        )
        progress.stage = "navigate"
        progress.evidence = await browser.navigate(context.project.source_url)
        deadline = monotonic() + self.result_timeout
        manual_started = False
        while True:
            host = (
                urlsplit(progress.evidence.final_url).hostname or ""
            ).removeprefix("www.")
            if host not in self.recipe.domains:
                progress.assessment = None
                return InspectionResult(
                    InspectionStatus.MANUAL_ACTION_REQUIRED,
                    "The site redirected to an external page",
                    context.now,
                    error_code="external_redirect",
                )
            assessment = self.assess(progress.evidence.html, submitted=False)
            progress.assessment = assessment
            if captcha_browser is not None and context.captcha is not None:
                if assessment.verification_kind == "browser_challenge":
                    progress.verification_seen = True
                    if True not in progress.captcha_kinds:
                        progress.captcha_kinds.add(True)
                        progress.stage = "captcha_solve"
                        print(
                            f"{self.metadata.name}: Requesting CAPTCHA "
                            "assistance for browser verification "
                            "(at most one paid task; inspection only).",
                            file=sys.stderr,
                        )
                        await captcha_browser.solve_captcha(
                            context.captcha,
                            proxy_url=context.proxy_url,
                            page_challenge=True,
                        )
                        deadline = monotonic() + self.result_timeout
                    if monotonic() >= deadline:
                        raise CaptchaError(
                            "captcha_unresolved",
                            "Browser verification remains unresolved; "
                            "no paid retry was made",
                        )
                    await asyncio.sleep(0.5)
                    progress.evidence = await browser.snapshot()
                    continue
                if assessment.verification_kind in (
                    "site_captcha",
                    "form_disabled",
                ):
                    progress.verification_seen = True
                    soup = visible_dom(progress.evidence.html)
                    target = self.browser_captcha_target(
                        context.project.source_url
                    )
                    if (
                        target is not None
                        and soup.select_one(target.form_selector)
                        and soup.select_one(self.recipe.nickname)
                        and soup.select_one(self.recipe.submit)
                    ):
                        return InspectionResult(
                            InspectionStatus.COMPLETED,
                            "Vote form recognized; "
                            "form CAPTCHA is left for voting",
                            context.now,
                        )
            if assessment.state not in ("unknown", "manual"):
                break
            if assessment.state == "manual":
                progress.verification_seen = True
                if not browser.manual_timeout_seconds:
                    break
                if not manual_started:
                    deadline = monotonic() + browser.manual_timeout_seconds
                    manual_started = True
                    print(
                        f"{self.metadata.name}: {assessment.message}. "
                        "Inspection only: complete verification or "
                        "consent if needed; do not click Vote.",
                        file=sys.stderr,
                    )
            if monotonic() >= deadline:
                break
            await asyncio.sleep(0.5)
            progress.stage = (
                "verification_wait"
                if assessment.state == "manual"
                else "form_wait"
            )
            progress.evidence = await browser.snapshot()
        status = {
            "ready": InspectionStatus.COMPLETED,
            "input_required": InspectionStatus.COMPLETED,
            "manual": InspectionStatus.MANUAL_ACTION_REQUIRED,
            "blocked": InspectionStatus.MANUAL_ACTION_REQUIRED,
            "cooldown": InspectionStatus.NOT_DUE,
        }.get(assessment.state, InspectionStatus.SITE_CHANGED)
        return InspectionResult(
            status,
            assessment.message,
            context.now,
            error_code="access_blocked"
            if assessment.state == "blocked"
            else None,
        )

    def _inspection_diagnostics(
        self, progress: _InspectionProgress
    ) -> dict[str, object]:
        assessment = progress.assessment
        soup = visible_dom(
            progress.evidence.html if progress.evidence is not None else ""
        )
        nickname = soup.select_one(self.recipe.nickname)
        button = soup.select_one(self.recipe.submit)
        return {
            "adapter_id": self.metadata.identifier,
            "browser_stage": progress.stage,
            "assessment": assessment.state if assessment else "unknown",
            "verification_seen": progress.verification_seen,
            "verification_kind": assessment.verification_kind
            if assessment
            else None,
            "page_host": urlsplit(progress.evidence.final_url).hostname
            if progress.evidence
            else None,
            "page_status_code": progress.evidence.page_status_code
            if progress.evidence
            else None,
            "cloudflare_ray_id": progress.evidence.cloudflare_ray_id
            if progress.evidence
            else None,
            "nickname_found": nickname is not None,
            "submit_found": button is not None,
            "submit_disabled": bool(button and button.has_attr("disabled")),
            "turnstile_error_codes": list(
                progress.evidence.turnstile_error_codes
            )
            if progress.evidence
            else [],
            "turnstile_errors_truncated": (
                progress.evidence.turnstile_errors_truncated
                if progress.evidence
                else False
            ),
        }

    def _inspection_failure(
        self,
        context: VoteContext,
        progress: _InspectionProgress,
        error: BrowserError,
    ) -> InspectionResult:
        kind = browser_error_kind(error)
        stage = progress.stage
        status = InspectionStatus.NETWORK_ERROR
        code = "browser_read_failed"
        message = f"Browser failed during inspection {stage} ({kind})"
        if kind == "closed" and stage != "session_open":
            status = InspectionStatus.MANUAL_ACTION_REQUIRED
            code = "browser_closed"
            message += "; keep the browser open until the CLI finishes"
        elif stage in ("session_open", "navigate"):
            code = "navigation"
        elif stage == "session_close":
            code = "browser_session_failed"
        return InspectionResult(
            status,
            message,
            context.now,
            error_code=code,
            metadata={"browser_error": kind},
        )

    async def vote(self, context: VoteContext) -> VoteResult:
        """Submit with explicit evidence and optional bounded CSRF recovery."""
        if (
            context.browser is None
            or not context.project.nickname
            or not context.project.nickname.strip()
        ):
            return VoteResult(
                VoteStatus.CONFIGURATION_ERROR,
                "A browser and nickname are required",
                context.now,
            )
        progress = _VoteProgress()
        try:
            async with context.browser.session(
                proxy_url=context.proxy_url
            ) as browser:
                result = await self._vote_in_session(
                    context, browser, progress
                )
                progress.stage = "session_close"
        except CaptchaError as exc:
            result = VoteResult(
                VoteStatus.MANUAL_ACTION_REQUIRED,
                str(exc),
                context.now,
                error_code="unconfirmed_submission"
                if progress.submitted
                else exc.code,
            )
        except BrowserError as exc:
            result = self._browser_failure(context, progress, exc)
        except ValueError as exc:
            result = VoteResult(
                VoteStatus.CONFIGURATION_ERROR, str(exc), context.now
            )
        return replace(
            result,
            metadata={**self._vote_diagnostics(progress), **result.metadata},
        )

    def _vote_diagnostics(self, progress: _VoteProgress) -> dict[str, object]:
        metadata: dict[str, object] = {
            "adapter_id": self.metadata.identifier,
            "browser_stage": progress.stage,
            "assessment": progress.assessment,
            "verification_seen": progress.verification_seen,
            "nickname_filled": progress.nickname_filled,
            "submission_attempted": bool(progress.submissions),
            "submission_attempts": progress.submissions,
            "csrf_retries": progress.csrf_retries,
        }
        if progress.evidence is not None:
            soup = visible_dom(progress.evidence.html)
            nickname = soup.select_one(self.recipe.nickname)
            button = soup.select_one(self.recipe.submit)
            metadata.update(
                page_host=urlsplit(progress.evidence.final_url).hostname,
                page_status_code=progress.evidence.page_status_code,
                cloudflare_ray_id=progress.evidence.cloudflare_ray_id,
                nickname_found=nickname is not None,
                submit_found=button is not None,
                submit_disabled=bool(button and button.has_attr("disabled")),
                post_submit_requests=[
                    asdict(item)
                    for item in progress.evidence.post_submit_requests
                ],
                requests_truncated=progress.evidence.requests_truncated,
                turnstile_error_codes=list(
                    progress.evidence.turnstile_error_codes
                ),
                turnstile_errors_truncated=(
                    progress.evidence.turnstile_errors_truncated
                ),
            )
        return metadata

    def _browser_failure(
        self,
        context: VoteContext,
        progress: _VoteProgress,
        error: BrowserError,
    ) -> VoteResult:
        kind = browser_error_kind(error)
        stage = progress.stage
        status = VoteStatus.SITE_ERROR
        code = "browser_read_failed"
        retryable = False
        message = f"Browser failed during {stage} ({kind})"
        if progress.submitted:
            code = "unconfirmed_submission"
            message += (
                "; submission was attempted and its outcome is uncertain"
            )
        elif stage == "session_open":
            status = VoteStatus.NETWORK_ERROR
            code = "navigation"
            retryable = True
        elif kind == "closed":
            status = VoteStatus.MANUAL_ACTION_REQUIRED
            code = "browser_closed"
            message += "; keep the browser open until the CLI finishes"
        elif stage == "navigate":
            status = VoteStatus.NETWORK_ERROR
            code = "navigation"
            retryable = True
        elif stage == "nickname_fill":
            code = "form_interaction_failed"
        elif stage == "session_close":
            code = "browser_session_failed"
        return VoteResult(
            status,
            message,
            context.now,
            retryable=retryable,
            error_code=code,
            metadata={"browser_error": kind},
        )

    async def _vote_in_session(
        self,
        context: VoteContext,
        browser: BrowserSession,
        progress: _VoteProgress,
    ) -> VoteResult:
        navigation = (
            top_vote_navigation(self.parse_url(context.project.source_url))
            if self.recipe.identifier == "top-games-net"
            else None
        )
        captcha_browser = await self._prepare_captcha(
            context, browser, inspection=False
        )
        progress.stage = "navigate"
        progress.evidence = await browser.navigate(context.project.source_url)
        deadline = monotonic() + self.result_timeout
        manual_deadline = None
        notified = False
        while True:
            evidence = progress.evidence
            # Verification may navigate after the initial page load as well.
            host = (urlsplit(evidence.final_url).hostname or "").removeprefix(
                "www."
            )
            if host not in self.recipe.domains and not (
                progress.submitted
                and navigation is not None
                and navigation.accepts_result(evidence.final_url)
            ):
                return VoteResult(
                    VoteStatus.MANUAL_ACTION_REQUIRED,
                    "The site redirected to an external login or challenge",
                    context.now,
                    error_code="unconfirmed_submission"
                    if progress.submitted
                    else "external_redirect",
                )
            assessment = self.assess(
                evidence.html,
                submitted=progress.submitted,
                ignore_csrf_rejection=bool(progress.csrf_retries)
                and not progress.submitted,
            )
            progress.assessment = assessment.state
            if (
                assessment.error_kind == "csrf_rejected"
                and context.retry_csrf
                and context.captcha is not None
                and progress.submitted
                and not progress.csrf_retries
                and isinstance(browser, RejectedFormRecovery)
                and rejected_post(evidence, context.project.source_url)
            ):
                progress.stage = "csrf_recovery"
                if await self._renew_csrf_form(context, browser, progress):
                    print(
                        f"{self.metadata.name}: CSRF rejection confirmed; "
                        "retrying the returned form once with one additional "
                        "form CAPTCHA task, subject to the task budget.",
                        file=sys.stderr,
                    )
                    progress.csrf_retries = 1
                    progress.submitted = False
                    progress.nickname_filled = False
                    progress.captcha_kinds.discard(False)
                    deadline = monotonic() + self.result_timeout
                    manual_deadline = None
                    continue
                assessment = self.assess(
                    progress.evidence.html, submitted=True
                )
            if assessment.state in ("success", "cooldown", "error", "blocked"):
                return self.outcome(
                    assessment, context, submitted=progress.submitted
                )
            if assessment.state == "manual":
                progress.verification_seen = True
            # Upstream fills serveur-prive's nickname before asking for the
            # CAPTCHA. Do not change that form field after verification if
            # it is already available and editable beforehand.
            captcha_form = (
                self.recipe.identifier == "serveur-prive-net"
                or (
                    self.recipe.identifier
                    in ("top-games-net", "serveur-minecraft-com")
                    and context.captcha is not None
                )
            ) and assessment.verification_kind == "site_captcha"
            nickname = (
                visible_dom(evidence.html).select_one(self.recipe.nickname)
                if captcha_form
                else None
            )
            fill_before_captcha = nickname is not None and not any(
                nickname.has_attr(attribute)
                for attribute in ("disabled", "readonly")
            )
            if (
                (
                    assessment.state in ("ready", "input_required")
                    or fill_before_captcha
                )
                and not progress.submitted
                and not progress.nickname_filled
            ):
                progress.stage = "nickname_fill"
                await browser.fill(
                    self.recipe.nickname, context.project.nickname or ""
                )
                progress.nickname_filled = True
                progress.stage = "readiness_check"
                progress.evidence = await browser.snapshot()
                continue
            if (
                captcha_browser is not None
                and context.captcha is not None
                and not progress.submitted
                and assessment.verification_kind
                in ("browser_challenge", "site_captcha", "form_disabled")
            ):
                page_challenge = (
                    assessment.verification_kind == "browser_challenge"
                )
                if page_challenge not in progress.captcha_kinds:
                    progress.captcha_kinds.add(page_challenge)
                    progress.stage = "captcha_solve"
                    kind = "browser" if page_challenge else "form"
                    print(
                        f"{self.metadata.name}: Requesting CAPTCHA "
                        f"assistance for {kind} verification "
                        "(at most one paid task for this challenge).",
                        file=sys.stderr,
                    )
                    await captcha_browser.solve_captcha(
                        context.captcha,
                        proxy_url=context.proxy_url,
                        page_challenge=page_challenge,
                    )
                    manual_deadline = monotonic() + self.result_timeout
                if monotonic() >= (manual_deadline or deadline):
                    raise CaptchaError(
                        "captcha_unresolved",
                        "Verification remains unresolved; "
                        "no paid retry was made",
                    )
                await asyncio.sleep(0.5)
                progress.evidence = await browser.snapshot()
                continue
            if assessment.state == "manual":
                timeout = browser.manual_timeout_seconds
                if not timeout:
                    return self.outcome(
                        assessment, context, submitted=progress.submitted
                    )
                if manual_deadline is None:
                    manual_deadline = monotonic() + timeout
                if not notified:
                    print(
                        f"{self.metadata.name}: {assessment.message}. "
                        "Keep the browser open; the CLI submits once "
                        "verification is complete. Do not click Vote.",
                        file=sys.stderr,
                    )
                    notified = True
            if assessment.state == "ready" and not progress.submitted:
                progress.stage = "submit"
                progress.submitted = True
                progress.submissions += 1
                if navigation is None:
                    await browser.click(self.recipe.submit)
                else:
                    await browser.click(
                        self.recipe.submit,
                        document_post_urls=(navigation.submit_url,),
                    )
                deadline = monotonic() + self.result_timeout
                manual_deadline = None
            if monotonic() >= (manual_deadline or deadline):
                if assessment.state == "manual":
                    return self.outcome(
                        assessment, context, submitted=progress.submitted
                    )
                return VoteResult(
                    VoteStatus.SITE_ERROR,
                    "No confirmed result; inspect history before retrying",
                    context.now,
                    error_code="unconfirmed_submission"
                    if progress.submitted
                    else "site_changed",
                )
            await asyncio.sleep(0.5)
            progress.stage = (
                "result_wait"
                if progress.submitted
                else "verification_wait"
                if assessment.state == "manual"
                else "form_wait"
            )
            progress.evidence = await browser.snapshot()

    async def _renew_csrf_form(
        self,
        context: VoteContext,
        browser: BrowserSession,
        progress: _VoteProgress,
    ) -> bool:
        """Wait briefly for the rejection form, then rearm once in place."""
        if not isinstance(browser, RejectedFormRecovery):
            return False
        deadline = monotonic() + self.result_timeout
        try:
            while progress.evidence is not None:
                evidence = progress.evidence
                if self.assess(
                    evidence.html, submitted=True
                ).error_kind != "csrf_rejected" or not rejected_post(
                    evidence, context.project.source_url
                ):
                    return False
                if retry_form_present(evidence, context.project.source_url):
                    return await browser.renew_rejected_form()
                if monotonic() >= deadline:
                    return False
                await asyncio.sleep(0.1)
                progress.evidence = await browser.snapshot()
        except BrowserError:
            # No second submit was attempted; the first has an explicit result.
            return False
        return False


PRIORITY_ADAPTERS: tuple[PriorityAdapter, ...] = (
    PriorityAdapter(
        Recipe(
            "top-games-net",
            ("top-serveurs.net", "top-games.net"),
            "#playername",
            (
                "button#btnSubmitVote, form.vote-form but"
                'ton[type="submit"], form.form-vote butto'
                'n[type="submit"]'
            ),
            ".vote-success-header, .success-title",
            ".alert-danger",
            timedelta(hours=2),
        )
    ),
    PriorityAdapter(
        Recipe(
            "serveur-prive-net",
            ("serveur-prive.net",),
            "#username",
            "#voteBtn",
            (
                ".ajax-msg .message-success, #voteForm[da"
                'ta-vote-cooldown-pending="true"]'
            ),
            ".ajax-msg .message-danger",
            timedelta(minutes=90),
        )
    ),
    PriorityAdapter(
        Recipe(
            "serveur-minecraft-com",
            ("serveur-minecraft.com",),
            "#form_username",
            'form button[type="submit"]',
            "div.alert-success",
            ".alert-danger",
            timedelta(hours=3),
        )
    ),
    PriorityAdapter(
        Recipe(
            "serveur-minecraft-vote-fr",
            ("serveur-minecraft-vote.fr",),
            "#vote-pseudo, #pseudo",
            'form.srvp-vote-form button[type="submit"], #vote-action',
            ".toast-container",
            ".alert-danger",
            timedelta(minutes=90),
        )
    ),
)
