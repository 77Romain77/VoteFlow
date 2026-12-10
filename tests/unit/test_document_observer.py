"""Headless response diagnostics are bounded and tied to the current page."""

from unittest.mock import AsyncMock, PropertyMock

import pytest

from avr.browser.document import DocumentObserver
from avr.browser.errors import BrowserError
from avr.browser.playwright_client import _PlaywrightSession
from tests.unit.test_submission_observer import page as page
from tests.unit.test_submission_observer import request_for, response_for

RAY = "0123456789abcdef-CDG"


def navigation(page, **changes):
    request = request_for(
        page,
        **{
            "resource_type": "document",
            "method": "GET",
            "url": page.url,
            **changes,
        },
    )
    request.is_navigation_request.return_value = True
    return request


def response(request, ray=RAY, status=403):
    result = response_for(request, status=status)
    result.headers["cf-ray"] = ray
    return result


@pytest.mark.parametrize(
    "ray,expected",
    [
        (RAY, RAY),
        ("0123456789ABCDEF", "0123456789ABCDEF"),
        ("", None),
        ("secret-value", None),
        ("0123456789abcdef-CDG\nsecret", None),
        ("0123456789abcdef-123", None),
        ("x" * 10000, None),
    ],
)
def test_only_status_and_valid_ray_are_exported(page, ray, expected):
    observer = DocumentObserver(page)
    observer.start()
    request = navigation(page)
    result = response(request, ray)
    page.emit("request", request)
    page.emit("response", result)
    assert observer.snapshot(page.url) == (403, expected)
    assert "secret" not in repr(observer.snapshot(page.url))
    result.body.assert_not_called()
    result.text.assert_not_called()
    result.json.assert_not_called()
    result.all_headers.assert_not_called()


@pytest.mark.parametrize(
    "kind", ["iframe", "fetch", "non_navigation", "worker"]
)
def test_unrelated_responses_cannot_replace_document_facts(page, kind):
    observer = DocumentObserver(page)
    observer.start()
    main = navigation(page)
    page.emit("request", main)
    page.emit("response", response(main))
    unrelated = navigation(page)
    if kind == "iframe":
        unrelated.frame = object()
    elif kind == "fetch":
        unrelated.resource_type = "fetch"
    elif kind == "non_navigation":
        unrelated.is_navigation_request.return_value = False
    else:
        type(unrelated).frame = PropertyMock(
            side_effect=BrowserError("private driver error")
        )
    page.emit("request", unrelated)
    page.emit("response", response(unrelated, status=200))
    assert observer.snapshot(page.url) == (403, RAY)


def test_new_navigation_clears_stale_diagnostics_and_ignores_late_response(
    page,
):
    observer = DocumentObserver(page)
    old = navigation(page)
    page.emit("request", old)
    observer.start()
    page.emit("response", response(old))
    assert observer.snapshot(page.url) == (None, None)
    page.emit("request", old)
    page.emit("response", response(old))
    assert observer.snapshot(page.url + "#section") == (403, RAY)
    assert observer.snapshot("about:blank") == (None, None)
    assert observer.snapshot(page.url + "-other") == (None, None)
    fresh = navigation(page)
    page.emit("request", fresh)
    page.emit("response", response(old))
    assert observer.snapshot(page.url) == (None, None)
    page.emit("response", response(fresh, "", status=200))
    assert observer.snapshot(page.url) == (200, None)


def test_redirect_reports_final_document_only(page):
    observer = DocumentObserver(page)
    observer.start()
    initial = navigation(page)
    final = navigation(page, url="https://fixture.invalid/final")
    page.emit("request", initial)
    page.emit("response", response(initial, status=302))
    page.emit("request", final)
    page.emit("response", response(final, "fedcba9876543210-LHR", status=200))
    assert observer.snapshot(page.url) == (None, None)
    assert observer.snapshot(final.url) == (200, "fedcba9876543210-LHR")


def test_unreadable_headers_do_not_break_inspection_or_expose_errors(page):
    observer = DocumentObserver(page)
    observer.start()
    request = navigation(page)
    result = response(request)
    type(result).headers = PropertyMock(
        side_effect=BrowserError("private driver error")
    )
    page.emit("request", request)
    page.emit("response", result)
    assert observer.snapshot(page.url) == (None, None)


def test_stop_detaches_listeners_and_freezes_debug_hold(page):
    observer = DocumentObserver(page)
    observer.start()
    observer.start()
    assert page.on.call_count == 2
    request = navigation(page)
    page.emit("request", request)
    page.emit("response", response(request))
    observer.stop()
    observer.stop()
    assert page.remove_listener.call_count == 2
    page.emit("request", navigation(page))
    page.emit("response", response(request, "", status=200))
    assert observer.snapshot(page.url) == (403, RAY)


async def test_transport_snapshot_includes_facts_without_extra_navigation(
    page,
):
    request = navigation(page)

    async def goto(*args, **kwargs):
        page.emit("request", request)
        page.emit("response", response(request))

    page.goto = AsyncMock(side_effect=goto)
    page.evaluate = AsyncMock(
        return_value={"url": page.url, "text": "Blocked", "html": "<body>"}
    )
    session = _PlaywrightSession(page, text_limit=100)
    evidence = await session.navigate(page.url)
    assert evidence.page_status_code == 403
    assert evidence.cloudflare_ray_id == RAY
    assert not evidence.action_performed and not evidence.post_submit_requests
    page.goto.assert_awaited_once_with(page.url, wait_until="domcontentloaded")
    page.locator.assert_not_called()
    session.stop_diagnostics()
    page.emit("request", navigation(page))
    assert (await session.snapshot()).cloudflare_ray_id == RAY
