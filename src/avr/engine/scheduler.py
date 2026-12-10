"""Persistent, site-independent scheduling."""

import asyncio
from collections.abc import Callable
from contextlib import suppress
from datetime import UTC, datetime

from avr.domain.results import VoteResult
from avr.engine.voting import VotingEngine
from avr.persistence.repositories import ProjectRepository


class Scheduler:
    """Processes persistently due projects without busy-looping."""

    def __init__(
        self,
        projects: ProjectRepository,
        engine: VotingEngine,
        *,
        poll_interval: float = 30,
        project_ids: frozenset[str] | None = None,
        stop_requested: Callable[[], bool] | None = None,
    ) -> None:
        self.projects = projects
        self.engine = engine
        self.poll_interval = poll_interval
        self.project_ids = project_ids
        self.stop_requested = stop_requested or (lambda: False)

    async def run_once(self, now: datetime | None = None) -> list[VoteResult]:
        """Process the due snapshot in deterministic repository order."""
        instant = now or datetime.now(UTC)
        results = []
        for project in self.projects.due(instant):
            if self.stop_requested():
                break
            if (
                self.project_ids is not None
                and project.id not in self.project_ids
            ):
                continue
            results.append(await self.engine.execute(project, now=instant))
        return results

    async def run(self, stop: asyncio.Event) -> None:
        """Poll until signalled, always sleeping between snapshots."""
        while not stop.is_set() and not self.stop_requested():
            await self.run_once()
            if stop.is_set() or self.stop_requested():
                return
            with suppress(TimeoutError):
                await asyncio.wait_for(stop.wait(), timeout=self.poll_interval)
