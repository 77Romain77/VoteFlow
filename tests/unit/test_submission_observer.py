"""Submission diagnostics are passive, bounded and credential-free."""

from contextlib import asynccontextmanager
from dataclasses import asdict
from unittest.mock import AsyncMock, Mock, PropertyMock

import pytest
from playwright.async_api import Page, Request, Response

from avr.browser.captcha import BrowserCaptchaBridge
from avr.browser.errors import BrowserError
from avr.browser.playwright_client import _PlaywrightSession
from avr.browser.requests import SubmissionObserver


@pytest.fixture
def page():
    page = Mock(spec=Page)
    page.url = "https://fixture.invalid/form?token=page-secret"
    page.main_frame = object()
    handlers = {}
    page.on.side_effect = lambda event, handler: handlers.setdefault(
        event, []
    ).append(handler)
    page.remove_listener.side_effect = lambda event, handler: handlers[
        event
    ].remove(handler)

    def emit(event, value):
        for handler in list(handlers.get(event, [])):
            handler(value)

    page.emit = emit
    return page


def request_for(page, **changes):
    request = Mock(spec=Request)
    request.url = "https://fixture.invalid/vote?token=request-secret"
    request.method = "POST"
    request.resource_type = "fetch"
    request.frame = page.main_frame
    for key, value in changes.items():
        setattr(request, key, value)
    return request


def response_for(
    request, *, status=403, content_type="text/html", challenge="challenge"
):
    response = Mock(spec=Response)
    response.request = request
    response.status = status
    response.headers = {
        "content-type": content_type,
        "cf-mitigated": challenge,
        "set-cookie": "session=secret",
        "x-private": "header-secret",
    }
    return response


def test_no_capture_before_click_and_no_attribution_to_old_requests(page):
    observer = SubmissionObserver(page)
    request = request_for(page)
    page.emit("request", request)
    observer.start()
    page.emit("response", response_for(request))
    assert observer.snapshot() == ()


@pytest.mark.parametrize(
    "changes",
    [
        {"url": "https://third-party.invalid/vote"},
        {"url": "http://fixture.invalid/vote"},
        {"url": "https://fixture.invalid:444/vote"},
        {"url": "https://fixture.invalid:bad/vote"},
        {"frame": object()},
        {"method": "GET"},
        {"resource_type": "image"},
    ],
)
def test_excludes_unrelated_requests(page, changes):
    observer = SubmissionObserver(page)
    observer.start()
    request = request_for(page, **changes)
    page.emit("request", request)
    page.emit("response", response_for(request))
    assert observer.snapshot() == ()


def test_service_worker_without_frame_is_ignored(page):
    observer = SubmissionObserver(page)
    observer.start()
    request = request_for(page)
    type(request).frame = PropertyMock(side_effect=BrowserError("private log"))
    page.emit("request", request)
    assert observer.snapshot() == ()


@pytest.mark.parametrize(
    ("status", "content_type", "challenge", "expected_format", "challenged"),
    [
        (403, "text/html; charset=utf-8", "challenge", "html", True),
        (500, "application/json", "", "json", False),
        (200, "application/problem+json", "", "json", False),
        (502, "text/plain; secret-parameter=value", "", "other", False),
    ],
)
def test_summaries_keep_only_allowlisted_metadata(
    page, status, content_type, challenge, expected_format, challenged
):
    observer = SubmissionObserver(page)
    observer.start()
    request = request_for(page, url="https://fixture.invalid:443/vote?secret")
    page.emit("request", request)
    pending = observer.snapshot()
    assert pending[0].status_code is None
    response = response_for(
        request, status=status, content_type=content_type, challenge=challenge
    )
    page.emit("response", response)
    assert asdict(observer.snapshot()[0]) == {
        "method": "POST",
        "resource_type": "fetch",
        "status_code": status,
        "response_format": expected_format,
        "cloudflare_challenge": challenged,
        "failed": False,
    }
    assert pending[0].status_code is None  # Previous evidence is immutable.
    assert "secret" not in repr(observer.snapshot())
    response.body.assert_not_called()
    response.json.assert_not_called()
    response.text.assert_not_called()
    response.all_headers.assert_not_called()


def test_request_failures_and_limit_do_not_expose_error_details(page):
    observer = SubmissionObserver(page)
    observer.start()
    requests = [request_for(page) for _ in range(10)]
    for request in requests:
        request.failure = "net::ERR_SECRET_PRIVATE"
        page.emit("request", request)
    page.emit("requestfailed", requests[0])
    page.emit("response", response_for(requests[-1]))
    assert len(observer.snapshot()) == 8
    assert observer.truncated
    assert observer.snapshot()[0].failed
    assert observer.snapshot()[0].status_code is None
    assert "PRIVATE" not in repr(observer.snapshot())


def test_stopping_detaches_and_freezes_observation(page):
    observer = SubmissionObserver(page)
    observer.start()
    observer.start()
    assert page.on.call_count == 3
    request = request_for(page)
    page.emit("request", request)
    before = observer.snapshot()
    observer.stop()
    observer.stop()
    assert page.remove_listener.call_count == 3
    page.emit("response", response_for(request))
    page.emit("requestfailed", request)
    page.emit("request", request_for(page))
    assert observer.snapshot() == before


@pytest.mark.parametrize("cross_origin", [False, True])
async def test_click_observation_does_not_add_requests_or_retry(
    page, cross_origin
):
    target = "https://vote.fixture.invalid/vote/example"
    request = request_for(
        page,
        **(
            {"url": target, "resource_type": "document"}
            if cross_origin
            else {}
        ),
    )

    async def click(**kwargs):
        page.emit("request", request)
        page.emit("response", response_for(request))

    page.locator.return_value.first.click = AsyncMock(side_effect=click)
    page.evaluate = AsyncMock(
        return_value={
            "url": page.url,
            "text": "Internal error",
            "html": "<body>Error</body>",
        }
    )
    browser = _PlaywrightSession(page, text_limit=100)
    assert (await browser.snapshot()).post_submit_requests == ()
    await browser.click(
        "#vote", document_post_urls=(target,) if cross_origin else ()
    )
    evidence = await browser.snapshot()
    assert evidence.action_performed
    assert evidence.post_submit_requests[0].cloudflare_challenge is True
    assert evidence.post_submit_requests[0].status_code == 403
    with pytest.raises(RuntimeError, match="already attempted"):
        await browser.click("#vote")
    page.locator.return_value.first.click.assert_awaited_once()
    browser.stop_diagnostics()
    page.remove_listener.assert_called()


def test_cross_origin_form_post_captures_redirect_without_private_data(page):
    target = "https://vote.fixture.invalid/vote/example"
    observer = SubmissionObserver(page)
    observer.start(document_post_urls=(target,))
    request = request_for(page, url=target, resource_type="document")
    page.emit("request", request)
    response = response_for(request, status=302, challenge="")
    response.headers["location"] = target + "/success?private"
    page.emit("response", response)
    assert [asdict(item) for item in observer.snapshot()] == [
        {
            "method": "POST",
            "resource_type": "document",
            "status_code": 302,
            "response_format": "html",
            "cloudflare_challenge": False,
            "failed": False,
        }
    ]
    assert "private" not in repr(observer.snapshot())
    assert "fixture.invalid" not in repr(observer.snapshot())
    response.body.assert_not_called()
    response.text.assert_not_called()


@pytest.mark.parametrize(
    "changes",
    [
        {"resource_type": "fetch"},
        {"resource_type": "xhr"},
        {"method": "GET"},
        {"method": "PUT"},
        {"frame": object()},
        {"url": "https://vote.fixture.invalid/vote/other"},
        {"url": "https://vote.fixture.invalid/vote/example?private"},
        {"url": "https://vote.fixture.invalid/vote/example/success"},
        {"url": "http://vote.fixture.invalid/vote/example"},
        {"url": "https://vote.fixture.invalid:444/vote/example"},
        {"url": "https://vote.fixture.invalid.evil/vote/example"},
        {"url": "https://private@vote.fixture.invalid/vote/example"},
    ],
)
def test_form_destination_does_not_widen_other_traffic_capture(page, changes):
    target = "https://vote.fixture.invalid/vote/example"
    observer = SubmissionObserver(page)
    observer.start(document_post_urls=(target,))
    properties = {"url": target, "resource_type": "document", **changes}
    request = request_for(page, **properties)
    page.emit("request", request)
    page.emit("response", response_for(request))
    assert not observer.snapshot()


def test_cross_origin_capture_remains_bounded_and_stops_with_the_session(page):
    target = "https://vote.fixture.invalid/vote/example"
    observer = SubmissionObserver(page)
    observer.start(document_post_urls=(target,))
    for _ in range(9):
        request = request_for(page, url=target, resource_type="document")
        page.emit("request", request)
        page.emit("requestfailed", request)
    assert len(observer.snapshot()) == 8
    assert observer.truncated
    assert all(item.failed for item in observer.snapshot())
    before = observer.snapshot()
    observer.stop()
    page.emit(
        "request", request_for(page, url=target, resource_type="document")
    )
    assert observer.snapshot() == before


@pytest.mark.parametrize("navigation_fails", [False, True])
async def test_recovery_waits_for_new_document_and_never_replays(
    page, navigation_fails
):
    events = []

    @asynccontextmanager
    async def navigation(**kwargs):
        assert kwargs == {"wait_until": "domcontentloaded"}
        events.append("waiting")
        yield
        if navigation_fails:
            raise BrowserError("Navigation timed out")
        events.append("new-document")

    async def click(**kwargs):
        events.append("click")

    page.expect_navigation.side_effect = navigation
    page.locator.return_value.first.click = AsyncMock(side_effect=click)
    browser = _PlaywrightSession(page, text_limit=100)
    bridge = Mock(spec=BrowserCaptchaBridge)
    bridge.renew_rejected_form = AsyncMock(return_value=True)
    browser._captcha = bridge
    browser._action_performed = True
    assert await browser.renew_rejected_form()
    if navigation_fails:
        with pytest.raises(BrowserError, match="Navigation timed out"):
            await browser.click("#vote")
    else:
        await browser.click("#vote")
    assert events == ["waiting", "click"] + (
        [] if navigation_fails else ["new-document"]
    )
    with pytest.raises(RuntimeError, match="already attempted"):
        await browser.click("#vote")
    page.locator.return_value.first.click.assert_awaited_once()
    bridge.allow_submit.assert_called_once()
