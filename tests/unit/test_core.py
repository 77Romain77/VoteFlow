from datetime import UTC, datetime, timedelta

import pytest

from avr.domain.enums import VoteStatus
from avr.domain.results import VoteResult
from avr.engine.cooldown import next_eligible
from avr.engine.retry import RetryPolicy

NOW = datetime(2026, 1, 1, tzinfo=UTC)


def test_cooldown_requires_aware_positive_time() -> None:
    assert next_eligible(NOW, timedelta(hours=1)) == NOW + timedelta(hours=1)
    with pytest.raises(ValueError):
        next_eligible(NOW.replace(tzinfo=None), timedelta(hours=1))
    with pytest.raises(ValueError):
        next_eligible(NOW, timedelta(0))


def test_retry_is_bounded_exponential() -> None:
    policy = RetryPolicy(3, 2, 3)
    transient = VoteResult(VoteStatus.NETWORK_ERROR, "x", NOW, retryable=True)
    assert policy.delay(transient, 1) == 2
    assert policy.delay(transient, 2) == 3
    assert policy.delay(transient, 3) is None
    assert policy.delay(VoteResult(VoteStatus.SITE_ERROR, "x", NOW), 1) is None
