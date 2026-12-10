"""Proxy connectivity validation."""

from dataclasses import dataclass
from time import monotonic

from avr.domain.errors import ProxyTransportError, TransportError
from avr.http.client import HttpTransport


@dataclass(frozen=True, slots=True)
class ProxyCheck:
    """Connectivity diagnostic result."""

    healthy: bool
    latency_ms: int
    message: str
    proxy_failure: bool = False


async def validate_proxy(
    transport: HttpTransport,
    proxy_url: str,
    target: str = "https://example.com/",
) -> ProxyCheck:
    """Perform a harmless GET through one explicitly selected proxy."""
    started = monotonic()
    try:
        response = await transport.request("GET", target, proxy_url=proxy_url)
        return ProxyCheck(
            200 <= response.status_code < 400,
            int((monotonic() - started) * 1000),
            f"HTTP {response.status_code}",
            proxy_failure=response.status_code == 407,
        )
    except TransportError as exc:
        return ProxyCheck(
            False,
            int((monotonic() - started) * 1000),
            str(exc),
            proxy_failure=isinstance(exc, ProxyTransportError),
        )
