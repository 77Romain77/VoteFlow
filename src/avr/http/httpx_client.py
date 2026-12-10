"""HTTPX transport implementation."""

from collections.abc import AsyncIterator, Mapping
from contextlib import asynccontextmanager
from typing import Final

import httpx

from avr.domain.errors import (
    ProxyTransportError,
    ResponseTooLargeError,
    TransportError,
)
from avr.http.client import HttpResponse, HttpSession


class _HttpxSession:
    def __init__(
        self,
        client: httpx.AsyncClient,
        max_response_bytes: int,
        *,
        proxy_in_use: bool = False,
    ) -> None:
        self.client = client
        self.max_response_bytes = max_response_bytes
        self.proxy_in_use = proxy_in_use

    async def request(
        self,
        method: str,
        url: str,
        *,
        data: Mapping[str, str] | None = None,
        headers: Mapping[str, str] | None = None,
        follow_redirects: bool | None = None,
    ) -> HttpResponse:
        """Send one bounded request while retaining this client's
        ordinary cookies.
        """
        try:
            async with self.client.stream(
                method,
                url,
                data=data,
                headers=headers,
                follow_redirects=(
                    self.client.follow_redirects
                    if follow_redirects is None
                    else follow_redirects
                ),
            ) as response:
                if self.proxy_in_use and response.status_code == 407:
                    raise ProxyTransportError("Proxy authentication failed")
                body = bytearray()
                async for chunk in response.aiter_bytes():
                    body.extend(chunk)
                    if len(body) > self.max_response_bytes:
                        raise ResponseTooLargeError(
                            "response exceeded configured size"
                        )
                return HttpResponse(
                    response.status_code,
                    body.decode(
                        response.encoding or "utf-8", errors="replace"
                    ),
                    str(response.url),
                    dict(response.headers),
                )
        except ResponseTooLargeError:
            raise
        except httpx.ProxyError as exc:
            # CONNECT 4xx/5xx can describe target policy or an upstream outage.
            # Only 407 specifically identifies proxy authentication failure.
            status = str(exc).partition(" ")[0]
            if status.isdigit() and status != "407":
                raise TransportError(
                    "Proxy tunnel or target unavailable"
                ) from exc
            raise ProxyTransportError("Proxy connection failed") from exc
        except httpx.HTTPError as exc:
            raise TransportError(
                f"HTTP transport failed ({type(exc).__name__})"
            ) from exc


class HttpxTransport:
    """Explicitly timed, redirected, response-bounded HTTP transport."""

    USER_AGENT: Final = "Auto-Vote/0.1 (+https://github.com/Ciross/auto-vote)"

    def __init__(
        self,
        timeout: float = 20.0,
        max_response_bytes: int = 2_000_000,
        transport: httpx.AsyncBaseTransport | None = None,
    ) -> None:
        self.timeout, self.max_response_bytes = timeout, max_response_bytes
        self.transport = transport

    async def request(
        self,
        method: str,
        url: str,
        *,
        data: Mapping[str, str] | None = None,
        proxy_url: str | None = None,
    ) -> HttpResponse:
        """Send one bounded request, optionally through a static proxy."""
        async with self.session(proxy_url=proxy_url) as session:
            return await session.request(method, url, data=data)

    @asynccontextmanager
    async def session(
        self, *, proxy_url: str | None = None
    ) -> AsyncIterator[HttpSession]:
        """Yield one AsyncClient whose cookies and proxy live for one
        execution only.
        """
        async with httpx.AsyncClient(
            timeout=self.timeout,
            follow_redirects=True,
            trust_env=False,
            proxy=proxy_url,
            transport=self.transport,
            headers={"User-Agent": self.USER_AGENT},
        ) as client:
            yield _HttpxSession(
                client,
                self.max_response_bytes,
                proxy_in_use=proxy_url is not None,
            )
