"""Vote orchestration service."""

from collections.abc import Callable
from dataclasses import replace
from datetime import UTC, datetime, timedelta
from pathlib import Path
from time import monotonic

from avr.adapters.base import SiteAdapter
from avr.adapters.registry import AdapterRegistry
from avr.browser.client import BrowserTransport
from avr.browser.playwright_client import PlaywrightTransport
from avr.captcha.base import CaptchaSolver
from avr.domain.enums import ProjectExecutionState, VoteStatus
from avr.domain.errors import AvrError, RecoveryRequiredError
from avr.domain.models import ProjectData, VoteContext
from avr.domain.results import VoteResult
from avr.engine.retry import RetryPolicy
from avr.engine.transport_health import (
    ObservedBrowserTransport,
    ObservedHttpTransport,
    TransportHealth,
)
from avr.http.client import HttpTransport
from avr.persistence.executions import RECOVERY_MESSAGE, ExecutionRepository
from avr.persistence.repositories import ProjectRepository, project_data
from avr.proxies.pools import NoRouteError, PoolService, Route
from avr.proxies.service import ProxyService


class VotingEngine:
    """Execute adapters and persist only actual adapter executions."""

    def __init__(
        self,
        registry: AdapterRegistry,
        projects: ProjectRepository,
        *,
        http: HttpTransport | None = None,
        browser: BrowserTransport | None = None,
        proxies: ProxyService | None = None,
        retry: RetryPolicy | None = None,
        clock: Callable[[], datetime] | None = None,
        timer: Callable[[], float] = monotonic,
        state_root: Path | None = None,
        captcha: CaptchaSolver | None = None,
        retry_csrf: bool = False,
    ) -> None:
        self.registry = registry
        self.projects = projects
        self.http = http
        self.browser = browser
        self.proxies = proxies
        self.retry = retry or RetryPolicy()
        self.clock = clock or (lambda: datetime.now(UTC))
        self.timer = timer
        self.state_root = state_root
        self.captcha = captcha
        self.retry_csrf = retry_csrf

    async def execute(
        self,
        project: ProjectData,
        *,
        now: datetime | None = None,
        force: bool = False,
    ) -> VoteResult:
        """Execute one project, without persisting disabled or not-due
        checks.
        """
        instant = now or self.clock()
        # Callers may hold a stale snapshot after an earlier execution.
        row = self.projects.get(project.id)
        self.projects.session.refresh(row)
        project = project_data(row)
        journal = ExecutionRepository(self.projects.session)
        if journal.unfinished(project.id) is not None:
            return VoteResult(
                VoteStatus.MANUAL_ACTION_REQUIRED,
                RECOVERY_MESSAGE,
                instant,
                error_code="recovery_required",
            )
        if not project.enabled:
            return VoteResult(
                VoteStatus.DISABLED, "Project is disabled", instant
            )
        known_eligibility = self._utc_eligibility(project.next_eligible_at)
        if known_eligibility is not None and known_eligibility > instant:
            return VoteResult(
                VoteStatus.NOT_DUE,
                "The site is not yet eligible for another vote",
                instant,
                next_eligible_at=known_eligibility,
            )
        if not force and (
            project.execution_state
            not in (ProjectExecutionState.READY, ProjectExecutionState.WAITING)
            or (
                project.next_attempt_at is not None
                and project.next_attempt_at > instant
            )
        ):
            return VoteResult(
                VoteStatus.NOT_DUE,
                (
                    "Project is paused after manual action was required; "
                    "address the reported issue, then use "
                    "vote PROJECT --force for one retry"
                    if project.execution_state
                    is ProjectExecutionState.MANUAL_ACTION_REQUIRED
                    else "Project is not scheduled for execution"
                ),
                instant,
                next_eligible_at=project.next_eligible_at,
                metadata={"execution_state": project.execution_state.value},
            )
        adapter = self.registry.get(project.adapter_id)
        route = Route(None, None)
        if self.proxies:
            try:
                route = PoolService(self.proxies.session).select(
                    project, instant
                )
            except NoRouteError as exc:
                row = self.projects.get(project.id)
                row.execution_state = (
                    ProjectExecutionState.WAITING.value
                    if exc.retry_at
                    else ProjectExecutionState.CONFIGURATION_REQUIRED.value
                )
                row.next_attempt_at = exc.retry_at
                self.projects.session.commit()
                return VoteResult(
                    VoteStatus.CONFIGURATION_ERROR,
                    "Pool unavailable; waiting for quarantine expiry"
                    if exc.retry_at
                    else "Pool is empty or disabled; "
                    "configure and re-enable the project",
                    instant,
                )
            except AvrError, ValueError:
                row = self.projects.get(project.id)
                row.execution_state = (
                    ProjectExecutionState.CONFIGURATION_REQUIRED.value
                )
                row.next_attempt_at = None
                self.projects.session.commit()
                return VoteResult(
                    VoteStatus.CONFIGURATION_ERROR,
                    (
                        "No usable proxy route; check profiles/po"
                        "ol and re-enable the project"
                    ),
                    instant,
                )
        browser = self.browser
        if isinstance(browser, PlaywrightTransport) and self.state_root:
            browser = browser.for_project(
                self.state_root, project.id, route.proxy_id
            )
        started_at = self.clock()
        timer_started = self.timer()
        try:
            execution_id = journal.begin(
                project.id, route.proxy_id, started_at
            )
        except RecoveryRequiredError:
            return VoteResult(
                VoteStatus.MANUAL_ACTION_REQUIRED,
                RECOVERY_MESSAGE,
                instant,
                error_code="recovery_required",
            )
        health = TransportHealth()
        try:
            result = await adapter.vote(
                VoteContext(
                    project,
                    started_at,
                    ObservedHttpTransport(self.http, health)
                    if self.http
                    else None,
                    ObservedBrowserTransport(browser, health)
                    if browser
                    else None,
                    route.url,
                    self.captcha,
                    self.retry_csrf,
                )
            )
        except Exception as exc:
            result = VoteResult(
                VoteStatus.SITE_ERROR,
                f"Unexpected adapter failure ({type(exc).__name__})",
                started_at,
                error_code="adapter_exception",
            )
        finished_at = self.clock()
        duration_ms = max(0, int((self.timer() - timer_started) * 1000))
        try:
            eligibility, attempt, state, failures = self._schedule(
                project, result, adapter, finished_at
            )
        except ValueError as exc:
            result = VoteResult(
                VoteStatus.SITE_ERROR,
                str(exc),
                started_at,
                error_code="invalid_eligibility",
            )
            eligibility = project.next_eligible_at
            attempt = project.next_eligible_at
            state = (
                ProjectExecutionState.WAITING
                if project.next_eligible_at is not None
                else ProjectExecutionState.RETRY_EXHAUSTED
            )
            failures = project.consecutive_failures
        uncertain = result.error_code in {
            "adapter_exception",
            "unconfirmed_submission",
            "invalid_eligibility",
        }
        if uncertain:
            state = ProjectExecutionState.RECOVERY_REQUIRED
            attempt = None
        result = replace(
            result,
            metadata={
                **result.metadata,
                "proxy_id": route.proxy_id,
                "execution_id": execution_id,
                "proxy_failure": health.proxy_failed,
            },
        )
        try:
            journal.finish(execution_id, finished_at, uncertain=uncertain)
            if (
                self.proxies
                and route.proxy_id
                and (
                    result.status is VoteStatus.SUCCESS or health.proxy_failed
                )
            ):
                PoolService(self.projects.session).health(
                    route.proxy_id,
                    result.status is VoteStatus.SUCCESS,
                    now=finished_at,
                    commit=False,
                )
            self.projects.record(
                project.id,
                result,
                started_at,
                finished_at,
                duration_ms,
                next_eligible_at=eligibility,
                next_attempt_at=attempt,
                execution_state=state,
                consecutive_failures=failures,
            )
        except Exception:
            # The committed intent remains open if outcome persistence fails.
            self.projects.session.rollback()
            raise
        return result

    def _schedule(
        self,
        project: ProjectData,
        result: VoteResult,
        adapter: SiteAdapter,
        now: datetime,
    ) -> tuple[datetime | None, datetime | None, ProjectExecutionState, int]:
        """Derive independent site eligibility and local execution
        scheduling.
        """
        known = self._utc_eligibility(project.next_eligible_at)
        provided = self._utc_eligibility(result.next_eligible_at)
        if provided is not None:
            provided = max(
                value for value in (known, provided) if value is not None
            )
        if provided is not None and provided > now:
            return (
                provided,
                provided,
                ProjectExecutionState.WAITING,
                0,
            )
        if result.status is VoteStatus.SUCCESS:
            calculated = self._utc_eligibility(
                adapter.calculate_next_vote(result, now=now)
            )
            next_eligible = max(
                value for value in (known, calculated) if value is not None
            )
            return (
                next_eligible,
                next_eligible,
                ProjectExecutionState.WAITING,
                0,
            )
        if result.status is VoteStatus.NETWORK_ERROR and result.retryable:
            failures = project.consecutive_failures + 1
            delay = self.retry.delay(result, failures)
            if delay is not None:
                return (
                    project.next_eligible_at,
                    now + timedelta(seconds=delay),
                    ProjectExecutionState.WAITING,
                    failures,
                )
            return (
                project.next_eligible_at,
                None,
                ProjectExecutionState.RETRY_EXHAUSTED,
                failures,
            )
        if result.status is VoteStatus.MANUAL_ACTION_REQUIRED:
            return (
                project.next_eligible_at,
                None,
                ProjectExecutionState.MANUAL_ACTION_REQUIRED,
                project.consecutive_failures,
            )
        if result.status in (
            VoteStatus.CONFIGURATION_ERROR,
            VoteStatus.SKIPPED,
        ):
            return (
                project.next_eligible_at,
                None,
                ProjectExecutionState.CONFIGURATION_REQUIRED,
                project.consecutive_failures,
            )
        return (
            project.next_eligible_at,
            None,
            ProjectExecutionState.RETRY_EXHAUSTED,
            project.consecutive_failures,
        )

    @staticmethod
    def _utc_eligibility(value: datetime | None) -> datetime | None:
        """Normalize an aware eligibility timestamp to UTC and reject
        naive values.
        """
        if value is None:
            return None
        if value.tzinfo is None or value.utcoffset() is None:
            raise ValueError(
                "adapter eligibility timestamps must be timezone-aware"
            )
        return value.astimezone(UTC)
