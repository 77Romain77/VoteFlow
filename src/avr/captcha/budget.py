"""A command-owned ceiling on provider task attempts across executions."""

from avr.captcha.base import (
    CaptchaChallenge,
    CaptchaError,
    CaptchaSolution,
    CaptchaSolver,
)


class BudgetedCaptchaSolver:
    """Reserve before awaiting; never refund an ambiguous provider attempt."""

    def __init__(self, solver: CaptchaSolver, *, max_tasks: int) -> None:
        if type(max_tasks) is not int or max_tasks < 1:
            raise ValueError("CAPTCHA task budget must be a positive integer")
        self._solver = solver
        self._limit = max_tasks
        self._used = 0

    @property
    def limit(self) -> int:
        """Return the explicit ceiling for this invocation."""
        return self._limit

    @property
    def used(self) -> int:
        """Return reserved attempts, including failures and cancellations."""
        return self._used

    @property
    def exhausted(self) -> bool:
        """Report whether another provider task is forbidden."""
        return self._used >= self._limit

    async def solve(
        self, challenge: CaptchaChallenge, *, proxy_url: str | None
    ) -> CaptchaSolution:
        """Delegate at most one task for each reserved slot."""
        if self.exhausted:
            raise CaptchaError(
                "captcha_budget",
                "Scheduler CAPTCHA task budget exhausted; "
                "no additional paid task was requested",
            )
        self._used += 1
        return await self._solver.solve(challenge, proxy_url=proxy_url)
