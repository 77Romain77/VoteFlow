"""Structured adapter results."""

from collections.abc import Mapping
from dataclasses import dataclass, field
from datetime import datetime, timedelta
from typing import Any

from avr.domain.enums import InspectionStatus, VoteStatus


@dataclass(frozen=True, slots=True)
class InspectionResult:
    """A structured outcome that never represents a submitted vote."""

    status: InspectionStatus
    message: str
    timestamp: datetime
    metadata: Mapping[str, Any] = field(default_factory=dict)
    error_code: str | None = None


@dataclass(frozen=True, slots=True)
class VoteResult:
    """A complete, structured vote outcome."""

    status: VoteStatus
    message: str
    timestamp: datetime
    detected_cooldown: timedelta | None = None
    next_eligible_at: datetime | None = None
    metadata: Mapping[str, Any] = field(default_factory=dict)
    retryable: bool = False
    error_code: str | None = None
