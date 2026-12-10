"""Selection and stop predicates remain independent of adapter technology."""

import asyncio
from types import SimpleNamespace

from avr.captcha.budget import BudgetedCaptchaSolver
from avr.engine.scheduler import Scheduler
from tests.unit.test_captcha_budget import CHALLENGE, Solver


class Projects:
    def due(self, now):
        return [SimpleNamespace(id="a"), SimpleNamespace(id="b")]


class Engine:
    def __init__(self, budget=None):
        self.calls = []
        self.budget = budget

    async def execute(self, project, *, now):
        self.calls.append(project.id)
        if self.budget:
            await self.budget.solve(CHALLENGE, proxy_url=None)
        return project.id


async def test_scope_does_not_change_due_order_or_include_other_projects():
    engine = Engine()
    scheduler = Scheduler(Projects(), engine, project_ids=frozenset({"b"}))
    assert await scheduler.run_once() == ["b"]
    assert engine.calls == ["b"]
    scheduler.project_ids = frozenset()
    assert await scheduler.run_once() == []
    assert engine.calls == ["b"]


async def test_stop_before_first_project_keeps_it_untouched():
    engine = Engine()
    scheduler = Scheduler(Projects(), engine, stop_requested=lambda: True)
    assert await scheduler.run_once() == []
    assert not engine.calls


async def test_continuous_run_stops_between_projects_without_poll_sleep():
    budget = BudgetedCaptchaSolver(Solver(), max_tasks=1)
    engine = Engine(budget)
    scheduler = Scheduler(
        Projects(),
        engine,
        poll_interval=60,
        stop_requested=lambda: budget.exhausted,
    )
    await asyncio.wait_for(scheduler.run(asyncio.Event()), timeout=1)
    assert engine.calls == ["a"]


async def test_one_budget_is_shared_across_poll_cycles():
    budget = BudgetedCaptchaSolver(Solver(), max_tasks=3)
    engine = Engine(budget)
    scheduler = Scheduler(
        Projects(),
        engine,
        poll_interval=0,
        stop_requested=lambda: budget.exhausted,
    )
    await asyncio.wait_for(scheduler.run(asyncio.Event()), timeout=1)
    assert engine.calls == ["a", "b", "a"]
    assert budget.used == 3
