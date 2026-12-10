"""Central bounded retry policy."""

from dataclasses import dataclass

from avr.domain.results import VoteResult


@dataclass(frozen=True, slots=True)
class RetryPolicy:
    """Bounded exponential delays for transient results."""

    maximum_attempts: int = 3
    base_delay_seconds: float = 2
    maximum_delay_seconds: float = 60

    def delay(
        self, result: VoteResult, completed_attempts: int
    ) -> float | None:
        """Return the next delay, or none when execution must stop."""
        if not result.retryable or completed_attempts >= self.maximum_attempts:
            return None
        return float(
            min(
                self.maximum_delay_seconds,
                self.base_delay_seconds * 2 ** (completed_attempts - 1),
            )
        )
