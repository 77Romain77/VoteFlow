"""Command-wide task reservations survive provider failures and overlap."""

import asyncio

import pytest

from avr.captcha.base import CaptchaError, CaptchaSolution, MtCaptchaChallenge
from avr.captcha.budget import BudgetedCaptchaSolver

CHALLENGE = MtCaptchaChallenge("https://site.example/vote", "fixture-key")


class Solver:
    def __init__(self, error=None):
        self.calls = []
        self.error = error

    async def solve(self, challenge, *, proxy_url):
        self.calls.append((challenge, proxy_url))
        if self.error:
            raise self.error
        return CaptchaSolution("synthetic-token")


@pytest.mark.parametrize("limit", [0, -1, True, 1.5])
def test_budget_requires_positive_integer(limit):
    with pytest.raises(ValueError):
        BudgetedCaptchaSolver(Solver(), max_tasks=limit)


async def test_exact_limit_and_fixed_route_are_preserved():
    provider = Solver()
    budget = BudgetedCaptchaSolver(provider, max_tasks=2)
    for _ in range(2):
        await budget.solve(CHALLENGE, proxy_url="http://proxy.example:80")
    with pytest.raises(CaptchaError) as error:
        await budget.solve(CHALLENGE, proxy_url=None)
    assert error.value.code == "captcha_budget"
    assert budget.exhausted and budget.used == budget.limit == 2
    assert provider.calls == [(CHALLENGE, "http://proxy.example:80")] * 2


@pytest.mark.parametrize(
    "error",
    [
        CaptchaError("captcha_network", "Connection lost"),
        asyncio.CancelledError(),
    ],
)
async def test_ambiguous_attempt_is_never_refunded(error):
    provider = Solver(error)
    budget = BudgetedCaptchaSolver(provider, max_tasks=1)
    with pytest.raises(type(error)):
        await budget.solve(CHALLENGE, proxy_url=None)
    with pytest.raises(CaptchaError, match="budget exhausted"):
        await budget.solve(CHALLENGE, proxy_url=None)
    assert len(provider.calls) == budget.used == 1


async def test_overlapping_requests_cannot_overspend():
    started, release = asyncio.Event(), asyncio.Event()

    class PendingSolver(Solver):
        async def solve(self, challenge, *, proxy_url):
            self.calls.append((challenge, proxy_url))
            started.set()
            await release.wait()
            return CaptchaSolution("synthetic-token")

    provider = PendingSolver()
    budget = BudgetedCaptchaSolver(provider, max_tasks=1)
    pending = asyncio.create_task(budget.solve(CHALLENGE, proxy_url=None))
    await started.wait()
    try:
        with pytest.raises(CaptchaError):
            await budget.solve(CHALLENGE, proxy_url=None)
    finally:
        release.set()
        await pending
    assert len(provider.calls) == budget.used == 1
