"""Persistent pool selection and route health tracking."""

from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from uuid import uuid4

from sqlalchemy import select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from avr.domain.enums import HealthStatus
from avr.domain.errors import AvrError, NotFoundError
from avr.domain.models import ProjectData
from avr.persistence.models import (
    PoolMemberRecord,
    ProjectRecord,
    ProxyPoolRecord,
    ProxyRecord,
)
from avr.persistence.repositories import ProjectRepository, aware
from avr.proxies.service import ProxyService


@dataclass(frozen=True, slots=True)
class Route:
    """One route selected before any remote action."""

    proxy_id: str | None
    url: str | None


class NoRouteError(AvrError):
    """A pool is unavailable, optionally until a known quarantine deadline."""

    def __init__(self, retry_at: datetime | None = None) -> None:
        super().__init__("pool has no available proxies")
        self.retry_at = retry_at


class PoolService:
    """Manage pools and choose one route per scheduled execution."""

    def __init__(self, session: Session) -> None:
        self.session = session
        self.proxies = ProxyService(session)

    def get(self, name: str) -> ProxyPoolRecord:
        """Resolve a pool name or UUID."""
        pool = self.session.scalar(
            select(ProxyPoolRecord).where(
                (ProxyPoolRecord.id == name) | (ProxyPoolRecord.name == name)
            )
        )
        if pool is None:
            raise NotFoundError(f"pool not found: {name}")
        return pool

    def create(self, name: str) -> str:
        """Create a uniquely named, initially empty pool."""
        if not name.strip():
            raise ValueError("pool name must not be blank")
        pool = ProxyPoolRecord(id=str(uuid4()), name=name.strip(), cursor=0)
        self.session.add(pool)
        try:
            self.session.commit()
        except IntegrityError as exc:
            self.session.rollback()
            raise AvrError("pool name already exists") from exc
        return pool.id

    def members(self, pool: str) -> list[ProxyRecord]:
        """List members in stable UUID order."""
        identifier = self.get(pool).id
        return list(
            self.session.scalars(
                select(ProxyRecord)
                .join(
                    PoolMemberRecord,
                    PoolMemberRecord.proxy_id == ProxyRecord.id,
                )
                .where(PoolMemberRecord.pool_id == identifier)
                .order_by(ProxyRecord.id)
            )
        )

    def add(self, pool: str, proxy: str) -> None:
        """Add an existing profile, idempotently."""
        pair = (self.get(pool).id, self.proxies.get(proxy).id)
        if self.session.get(PoolMemberRecord, pair) is None:
            self.session.add(
                PoolMemberRecord(pool_id=pair[0], proxy_id=pair[1])
            )
            self.session.commit()

    def remove_member(self, pool: str, proxy: str) -> None:
        """Remove one membership without deleting the proxy."""
        pair = (self.get(pool).id, self.proxies.get(proxy).id)
        row = self.session.get(PoolMemberRecord, pair)
        if row is not None:
            self.session.delete(row)
            self.session.commit()

    def assign(self, project: str, pool: str) -> None:
        """Assign a pool and replace any fixed proxy assignment."""
        row = ProjectRepository(self.session).get(project)
        row.proxy_pool_id = self.get(pool).id
        row.proxy_profile_id = None
        self.session.commit()

    def remove(self, pool: str) -> None:
        """Delete an unused pool; never change an assigned project to
        direct.
        """
        row = self.get(pool)
        if self.session.scalar(
            select(ProjectRecord.id)
            .where(ProjectRecord.proxy_pool_id == row.id)
            .limit(1)
        ):
            raise AvrError("pool is assigned; unassign its projects first")
        self.session.delete(row)
        self.session.commit()

    def select(
        self, project: ProjectData, now: datetime, *, advance: bool = True
    ) -> Route:
        """Choose an available route without changing project eligibility."""
        if project.proxy_profile_id:
            proxy = self.proxies.get(project.proxy_profile_id)
            if not proxy.enabled:
                raise AvrError("the assigned proxy is disabled")
            return Route(proxy.id, self.proxies.url(proxy.id))
        if not project.proxy_pool_id:
            return Route(None, None)
        pool = self.get(project.proxy_pool_id)
        candidates = [
            p
            for p in self.members(pool.id)
            if p.enabled
            and (
                p.quarantine_until is None
                or (aware(p.quarantine_until) or now) <= now
            )
        ]
        if not candidates:
            deadlines = [
                aware(p.quarantine_until)
                for p in self.members(pool.id)
                if p.enabled and p.quarantine_until is not None
            ]
            known = [value for value in deadlines if value is not None]
            raise NoRouteError(min(known) if known else None)
        chosen = candidates[pool.cursor % len(candidates)]
        # Resolve credentials before consuming the selection.
        route = Route(chosen.id, self.proxies.url(chosen.id))
        if advance:
            pool.cursor += 1
            self.session.commit()
        return route

    def health(
        self,
        proxy: str,
        healthy: bool,
        *,
        now: datetime | None = None,
        commit: bool = True,
    ) -> None:
        """Persist connectivity diagnostics and temporarily quarantine
        failures.
        """
        row = self.proxies.get(proxy)
        instant = now or datetime.now(UTC)
        row.last_health_check_at = instant
        row.health_status = (
            HealthStatus.HEALTHY if healthy else HealthStatus.UNHEALTHY
        ).value
        row.consecutive_failures = (
            0 if healthy else row.consecutive_failures + 1
        )
        row.quarantine_until = (
            None
            if healthy
            else instant
            + timedelta(
                seconds=min(
                    3600, 60 * 2 ** min(row.consecutive_failures - 1, 6)
                )
            )
        )
        if commit:
            self.session.commit()
