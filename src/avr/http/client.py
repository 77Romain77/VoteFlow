"""HTTP transport protocol."""

from collections.abc import Mapping
from contextlib import AbstractAsyncContextManager
from dataclasses import dataclass
from typing import Protocol


@dataclass(frozen=True, slots=True)
class HttpResponse:
    """Bounded HTTP response returned to adapters."""

    status_code: int
    text: str
    url: str
    headers: Mapping[str, str]


class HttpSession(Protocol):
    """Request boundary isolated to one adapter execution and static route."""

    async def request(
        self,
        method: str,
        url: str,
        *,
        data: Mapping[str, str] | None = None,
        headers: Mapping[str, str] | None = None,
        follow_redirects: bool | None = None,
    ) -> HttpResponse:
        """Send one request within this execution's cookie and proxy scope."""
        ...


class HttpTransport(Protocol):
    """Minimal HTTP boundary capable of creating isolated execution
    sessions.
    """

    def session(
        self, *, proxy_url: str | None = None
    ) -> AbstractAsyncContextManager[HttpSession]:
        """Create a cookie-preserving session for exactly one adapter
        execution.
        """
        ...

    async def request(
        self,
        method: str,
        url: str,
        *,
        data: Mapping[str, str] | None = None,
        proxy_url: str | None = None,
    ) -> HttpResponse:
        """Send one request without implicit unsafe retries."""
        ...
