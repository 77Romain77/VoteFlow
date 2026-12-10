"""Application service composition."""

from collections.abc import Callable
from dataclasses import dataclass
from datetime import UTC, datetime
from pathlib import Path

from sqlalchemy.orm import Session

from avr.adapters.registry import AdapterRegistry
from avr.browser.client import BrowserTransport
from avr.browser.playwright_client import PlaywrightTransport
from avr.browser.state import archive_session_state, session_state_path
from avr.captcha.base import CaptchaSolver
from avr.domain.errors import AvrError
from avr.domain.models import ProjectData, VoteContext
from avr.domain.results import InspectionResult
from avr.http.client import HttpTransport
from avr.persistence.repositories import ProjectRepository, project_data
from avr.proxies.pools import PoolService
from avr.proxies.service import ProxyService


@dataclass(slots=True)
class InspectionService:
    """Run a read-only adapter diagnostic without touching voting
    persistence.
    """

    registry: AdapterRegistry
    projects: ProjectRepository
    proxies: ProxyService
    http: HttpTransport
    browser: BrowserTransport | None
    clock: Callable[[], datetime] = lambda: datetime.now(UTC)
    state_root: Path | None = None
    captcha: CaptchaSolver | None = None

    async def inspect(self, identifier: str) -> InspectionResult:
        """Resolve a configured project and dispatch only its adapter
        inspection.
        """
        project = self.projects.get(identifier)
        data = project_data(project)
        proxy_url = None
        if data.proxy_pool_id:
            proxy_url = (
                PoolService(self.proxies.session)
                .select(data, self.clock(), advance=False)
                .url
            )
        elif data.proxy_profile_id:
            proxy_url = self.proxies.url(data.proxy_profile_id)
        browser = self.browser
        if isinstance(browser, PlaywrightTransport) and self.state_root:
            route_id = data.proxy_profile_id
            if data.proxy_pool_id:
                route_id = (
                    PoolService(self.proxies.session)
                    .select(data, self.clock(), advance=False)
                    .proxy_id
                )
            browser = browser.for_project(self.state_root, data.id, route_id)
        adapter = self.registry.get(data.adapter_id)
        return await adapter.inspect(
            VoteContext(
                data,
                self.clock(),
                http=self.http,
                browser=browser,
                proxy_url=proxy_url,
                captcha=self.captcha,
            )
        )


@dataclass(slots=True)
class ProjectService:
    """Application operations for project configuration."""

    registry: AdapterRegistry
    repository: ProjectRepository

    def add(
        self, url: str, *, nickname: str | None = None, priority: int = 100
    ) -> ProjectData:
        """Recognize, validate, and persist a project."""
        adapter, parsed_object = self.registry.recognize(url)
        if adapter.metadata.capabilities.nickname_required and not nickname:
            raise ValueError(f"{adapter.metadata.name} requires --nickname")
        return self.repository.add(
            adapter.metadata.identifier,
            parsed_object,
            nickname=nickname,
            priority=priority,
        )


@dataclass(frozen=True, slots=True)
class SessionResetResult:
    """Session renewal paths without any cookie or credential contents."""

    project_id: str
    proxy_id: str | None
    reset: bool
    state_path: Path
    backup_path: Path | None


@dataclass(slots=True)
class SessionStateService:
    """Renew one explicitly identified browser session without DB writes."""

    projects: ProjectRepository
    state_root: Path

    def reset(
        self, identifier: str, *, proxy: str | None = None
    ) -> SessionResetResult:
        """Archive one session; the caller must hold the execution lock.

        Pool members must be named explicitly. No pool selection, credential
        lookup, health change, execution recovery or reactivation occurs.
        """
        project = project_data(self.projects.get(identifier))
        route = project.proxy_profile_id
        if project.proxy_pool_id:
            if proxy is None:
                raise AvrError(
                    "pool projects require --proxy with a pool member's "
                    "name or UUID"
                )
            route = ProxyService(self.projects.session).get(proxy).id
            members = PoolService(self.projects.session).members(
                project.proxy_pool_id
            )
            if route not in {member.id for member in members}:
                raise AvrError("proxy is not a member of this project's pool")
        elif proxy is not None:
            selected = ProxyService(self.projects.session).get(proxy).id
            if selected != route:
                raise AvrError("proxy does not match this project's route")
        path = session_state_path(self.state_root, project.id, route)
        backup = archive_session_state(path)
        return SessionResetResult(
            project.id, route, backup is not None, path, backup
        )


@dataclass(slots=True)
class Application:
    """Short-lived CLI application container."""

    session: Session
    registry: AdapterRegistry
    projects: ProjectRepository
    project_service: ProjectService
