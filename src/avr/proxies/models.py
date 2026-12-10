"""Proxy value objects."""

from dataclasses import dataclass
from datetime import datetime

from avr.domain.enums import HealthStatus, ProxyProtocol


@dataclass(frozen=True, slots=True)
class ProxyProfile:
    """Persistence-neutral static proxy profile."""

    id: str
    name: str
    protocol: ProxyProtocol
    host: str
    port: int
    username: str | None
    secret_reference: str | None
    enabled: bool
    health_status: HealthStatus
    last_health_check_at: datetime | None
