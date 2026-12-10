"""Cooldown utilities."""

from datetime import datetime, timedelta


def next_eligible(now: datetime, cooldown: timedelta) -> datetime:
    """Add a positive cooldown to an aware timestamp."""
    if now.tzinfo is None:
        raise ValueError("now must be timezone-aware")
    if cooldown <= timedelta(0):
        raise ValueError("cooldown must be positive")
    return now + cooldown
