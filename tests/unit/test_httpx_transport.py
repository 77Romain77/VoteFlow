import httpx
import pytest

from avr.domain.errors import ResponseTooLargeError, TransportError
from avr.http.httpx_client import HttpxTransport


@pytest.mark.asyncio
async def test_httpx_transport_maps_bounded_response() -> None:
    def handler(request: httpx.Request) -> httpx.Response:
        assert request.headers["user-agent"].startswith("Auto-Vote/")
        return httpx.Response(200, text="accepted", headers={"X-Test": "yes"})

    transport = HttpxTransport(transport=httpx.MockTransport(handler))
    response = await transport.request("GET", "https://fixture.invalid/path")
    assert response.status_code == 200
    assert response.text == "accepted"
    assert response.url == "https://fixture.invalid/path"


@pytest.mark.asyncio
async def test_httpx_transport_rejects_large_and_network_failures() -> None:
    large = HttpxTransport(
        max_response_bytes=2,
        transport=httpx.MockTransport(
            lambda _: httpx.Response(200, content=b"large")
        ),
    )
    with pytest.raises(ResponseTooLargeError):
        await large.request("GET", "https://fixture.invalid")

    def fail(request: httpx.Request) -> httpx.Response:
        raise httpx.ConnectError(
            "http://user:SECRET@proxy failed", request=request
        )

    broken = HttpxTransport(transport=httpx.MockTransport(fail))
    with pytest.raises(TransportError, match="ConnectError") as error:
        await broken.request("GET", "https://fixture.invalid")
    assert "SECRET" not in str(error.value)


@pytest.mark.asyncio
async def test_cookie_isolation_between_executions() -> None:
    post_cookies: list[str | None] = []

    def handler(request: httpx.Request) -> httpx.Response:
        if request.method == "GET":
            return httpx.Response(
                200, text="form", headers={"Set-Cookie": "session=abc; Path=/"}
            )
        post_cookies.append(request.headers.get("cookie"))
        return httpx.Response(200, text="accepted")

    transport = HttpxTransport(transport=httpx.MockTransport(handler))
    async with transport.session() as session:
        await session.request("GET", "https://fixture.invalid/form")
        await session.request(
            "POST", "https://fixture.invalid/vote", data={"player": "Ada"}
        )
    async with transport.session() as unrelated:
        await unrelated.request(
            "POST", "https://fixture.invalid/vote", data={"player": "Grace"}
        )
    assert post_cookies == ["session=abc", None]
