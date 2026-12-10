"""Turnstile observations are passive, bounded and exclude raw logs."""

from unittest.mock import AsyncMock, Mock, PropertyMock

import pytest
from playwright.async_api import ConsoleMessage, Error, Page

from avr.browser.playwright_client import _PlaywrightSession
from avr.browser.turnstile import TurnstileObserver

SOURCE = "https://challenges.cloudflare.com/turnstile/v0/api.js"


@pytest.fixture
def page():
    page = Mock(spec=Page)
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


def console_message(*, code="600010", url=SOURCE, kind="warning", text=None):
    message = Mock(spec=ConsoleMessage)
    message.type = kind
    message.location = {"url": url, "lineNumber": 1, "columnNumber": 2}
    message.text = text or f"[Cloudflare Turnstile] Error: {code}."
    type(message).args = PropertyMock(
        side_effect=AssertionError("Do not read console arguments")
    )
    return message


def page_error(*, code="300010", name="TurnstileError", message=None):
    error = Mock(spec=Error)
    error.name = name
    error.message = message or f"[Cloudflare Turnstile] Error: {code}."
    type(error).stack = PropertyMock(
        side_effect=AssertionError("Do not read exception stacks")
    )
    return error


@pytest.mark.parametrize("kind", ["warning", "error"])
@pytest.mark.parametrize(
    "url",
    [
        SOURCE + "?render=explicit&private=secret",
        "https://challenges.cloudflare.com:443/cdn-cgi/challenge-platform/test",
    ],
)
def test_console_capture_keeps_only_codes(page, kind, url):
    observer = TurnstileObserver(page)
    page.emit("console", console_message(kind=kind, url=url))
    assert observer.snapshot() == ()
    observer.start()
    page.emit("console", console_message(kind=kind, url=url))
    assert observer.snapshot() == ("600010",)
    assert "secret" not in repr(observer.snapshot())
    assert not observer.truncated


@pytest.mark.parametrize(
    "changes",
    [
        {"kind": "log"},
        {"url": "https://fixture.invalid/app.js"},
        {"url": "https://challenges.cloudflare.com.evil.invalid/turnstile/a"},
        {"url": "http://challenges.cloudflare.com/turnstile/a"},
        {"url": "https://challenges.cloudflare.com:444/turnstile/a"},
        {"url": "https://challenges.cloudflare.com:bad/turnstile/a"},
        {"url": "https://secret@challenges.cloudflare.com/turnstile/a"},
        {"url": "https://challenges.cloudflare.com/unrelated.js"},
        {"url": "https://[broken"},
        {"text": "Failed to load resource: 401 Unauthorized"},
        {"text": "[Cloudflare Turnstile] Error: 600010. token=private"},
        {"text": "[Cloudflare Turnstile] Error: 600010123456."},
        {"text": "[Cloudflare Turnstile] Error: " + "private" * 100},
    ],
)
def test_unrelated_or_sensitive_console_messages_are_ignored(page, changes):
    observer = TurnstileObserver(page)
    observer.start()
    page.emit("console", console_message(**changes))
    assert observer.snapshot() == ()


def test_unhandled_turnstile_errors_require_name_and_narrow_message(page):
    observer = TurnstileObserver(page)
    observer.start()
    page.emit("pageerror", page_error(name="Error"))
    page.emit("pageerror", page_error(message="secret session details"))
    assert observer.snapshot() == ()
    page.emit("pageerror", page_error())
    page.emit(
        "pageerror",
        page_error(message="[Cloudflare Turnstile] Error: 110600"),
    )
    assert observer.snapshot() == ("300010", "110600")


@pytest.mark.parametrize("name", [None, "", "Error", "TurnstileError"])
def test_opaque_script_errors_do_not_invent_codes(page, name):
    observer = TurnstileObserver(page)
    observer.start()
    page.emit("pageerror", page_error(name=name, message="Script error."))
    assert observer.snapshot() == ()
    assert not observer.truncated


def test_duplicate_codes_do_not_consume_buffer_and_snapshots_are_immutable(
    page,
):
    observer = TurnstileObserver(page)
    observer.start()
    page.emit("pageerror", page_error(code="600010"))
    before = observer.snapshot()
    for _ in range(20):
        page.emit("console", console_message())
    assert observer.snapshot() == before
    assert not observer.truncated
    for code in range(600011, 600018):
        page.emit("console", console_message(code=str(code)))
    assert len(observer.snapshot()) == 8
    assert not observer.truncated
    page.emit("console", console_message(code="600018"))
    assert observer.truncated
    assert "600018" not in observer.snapshot()
    assert before == ("600010",)


def test_stop_detaches_callbacks_and_freezes_even_queued_events(page):
    observer = TurnstileObserver(page)
    observer.start()
    observer.start()
    assert page.on.call_count == 2
    queued = {call.args[0]: call.args[1] for call in page.on.call_args_list}
    page.emit("console", console_message())
    observer.stop()
    observer.stop()
    assert page.remove_listener.call_count == 2
    page.emit("pageerror", page_error())
    queued["pageerror"](page_error())
    queued["console"](console_message(code="110600"))
    assert observer.snapshot() == ("600010",)


async def test_transport_observes_before_navigation_and_stops_before_hold(
    page,
):
    async def navigate(*args, **kwargs):
        page.emit("console", console_message())

    page.goto = AsyncMock(side_effect=navigate)
    page.evaluate = AsyncMock(
        return_value={
            "url": "https://fixture.invalid/form",
            "text": "Verification required",
            "html": "<body>Verification required</body>",
        }
    )
    session = _PlaywrightSession(page, text_limit=100)
    evidence = await session.navigate("https://fixture.invalid/form")
    assert evidence.turnstile_error_codes == ("600010",)
    assert not evidence.turnstile_errors_truncated
    assert not evidence.action_performed
    assert evidence.post_submit_requests == ()
    page.locator.assert_not_called()
    page.route.assert_not_called()
    page.add_init_script.assert_not_called()
    session.stop_diagnostics()
    page.emit("pageerror", page_error())
    assert (await session.snapshot()).turnstile_error_codes == ("600010",)
