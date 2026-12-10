"""The CSRF diagnostic blocks submissions and exports only comparisons."""

import json
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock, Mock

import pytest

from avr.browser.errors import BrowserError
from avr.browser.selection import BrowserSelection
from avr.captcha.base import (
    CaptchaError,
    RecaptchaV2Challenge,
    TurnstileChallenge,
)
from tools import csrf_session_probe as probe

URL = "https://serveur-minecraft.com/123"
TOKEN = "private-csrf"
COOKIE = "private-session"
AGENT = "Browser/1"
BODY = f"form%5B_token%5D={TOKEN}&form%5Busername%5D=private-player"
HEADERS = {
    "cookie": f"PHPSESSID={COOKIE}; other=private-other",
    "origin": "https://serveur-minecraft.com",
    "referer": URL,
}


@pytest.mark.parametrize(
    "body,headers,cookies,token_ok,cookie_ok",
    [
        (BODY, HEADERS, (COOKIE,), True, True),
        (
            BODY + "&form%5B_token%5D=duplicate",
            HEADERS,
            (COOKIE,),
            False,
            True,
        ),
        (None, {}, (), False, False),
        (BODY, HEADERS, (COOKIE, "duplicate"), True, False),
        (
            BODY,
            {**HEADERS, "cookie": "PHPSESSID=changed"},
            (COOKIE,),
            True,
            False,
        ),
        ("form%5B_token%5D=changed", HEADERS, (COOKIE,), False, True),
    ],
)
def test_summary_compares_without_exporting_values(
    body, headers, cookies, token_ok, cookie_ok
):
    result = probe.submission_summary(body, headers, URL, TOKEN, cookies)
    assert result["posted_csrf_matches_form"] is token_ok
    assert result["request_session_matches_context"] is cookie_ok
    assert "private" not in json.dumps(result)


def route_for(page, *, url=URL, method="POST", error=None):
    request = SimpleNamespace(
        method=method,
        url=url,
        post_data=BODY,
        all_headers=AsyncMock(return_value=HEADERS, side_effect=error),
        is_navigation_request=lambda: True,
        frame=page.main_frame,
        headers={},
    )
    return SimpleNamespace(
        request=request, abort=AsyncMock(), continue_=AsyncMock()
    )


@pytest.mark.parametrize(
    "error",
    [None, BrowserError("private-driver"), ValueError(), TimeoutError()],
)
async def test_native_post_is_aborted_even_when_comparison_fails(error):
    page = SimpleNamespace(main_frame=object())
    gate = probe.BlockedSubmissionGate(page, URL)
    gate.expected_token, gate.expected_cookies = TOKEN, (COOKIE,)
    for _ in range(2):
        route = route_for(page, error=error)
        await gate.handle(route)
        route.abort.assert_awaited_once()
        route.continue_.assert_not_called()
    assert gate.captured.result()["submission_intercepted"]
    assert "private" not in json.dumps(gate.captured.result())


@pytest.mark.parametrize("method", ["POST", "PUT", "GET"])
async def test_other_navigation_is_blocked(method):
    page = SimpleNamespace(main_frame=object())
    gate = probe.BlockedSubmissionGate(page, URL)
    route = route_for(page, method=method, url=URL + "/other")
    await gate.handle(route)
    route.abort.assert_awaited_once()
    route.continue_.assert_not_called()
    assert not gate.captured.done()


@pytest.mark.parametrize(
    "missing,changed", [(False, False), (False, True), (True, False)]
)
@pytest.mark.parametrize("simulate", [False, True])
async def test_session_probe_closes_without_saving_or_sending(
    monkeypatch, missing, changed, simulate
):
    page, repeat_page, context, browser = Mock(), Mock(), Mock(), Mock()
    page.context = repeat_page.context = context
    page.evaluate = AsyncMock(side_effect=[None if missing else TOKEN, TOKEN])
    repeat_page.evaluate = AsyncMock(
        return_value="new-private-token" if changed else TOKEN
    )
    # Model the reported failure deterministically: reusing the submission
    # page for another GET races its pending chrome-error navigation.
    page.goto = AsyncMock(
        side_effect=[
            SimpleNamespace(status=200),
            BrowserError("Navigation interrupted by chrome-error"),
        ]
    )
    page.close = AsyncMock()
    context.new_page = AsyncMock(side_effect=[page, repeat_page])
    context.route, context.close = AsyncMock(), AsyncMock()
    context.cookies = AsyncMock(
        return_value=[{"name": "PHPSESSID", "value": COOKIE}]
    )
    browser.new_context = AsyncMock(return_value=context)
    bridge = Mock(applied=1)

    async def install():
        await context.route("**/*", bridge.guard_request)

    bridge.install = AsyncMock(side_effect=install)
    bridge.solve = AsyncMock()
    factory = Mock(return_value=bridge)
    monkeypatch.setattr(probe, "BrowserCaptchaBridge", factory)
    page.locator.return_value.first.fill = AsyncMock()
    intercepted = []

    async def click(**kwargs):
        route = route_for(page)
        await context.route.call_args.args[1](route)
        route.abort.assert_awaited_once()
        route.continue_.assert_not_called()
        intercepted.append(route)

    async def repeat_get(*args, **kwargs):
        assert len(intercepted) == 1
        page.close.assert_awaited_once_with()
        # The existing blocker must follow the new main frame. In particular,
        # a redirect away from the selected page must still be rejected.
        handler = context.route.call_args.args[1]
        for url, allowed in [(URL, True), (URL + "/other", False)]:
            route = route_for(repeat_page, url=url, method="GET")
            await handler(route)
            assert route.continue_.await_count == int(allowed)
            assert route.abort.await_count == int(not allowed)
        return SimpleNamespace(status=200)

    repeat_page.goto = AsyncMock(side_effect=repeat_get)
    page.locator.return_value.click = AsyncMock(side_effect=click)
    storage = {"cookies": [], "origins": []}
    result = await probe.inspect_session(
        browser,
        URL,
        storage,
        AGENT,
        1000,
        0,
        simulate_form_captcha=simulate,
    )
    assert result["csrf_present"] is not missing
    if not missing:
        assert result["posted_csrf_matches_form"]
        assert result["request_session_matches_context"]
        assert result["csrf_unchanged_after_reload"] is not changed
    assert len(intercepted) == int(not missing)
    assert "private" not in json.dumps(result)
    page.goto.assert_awaited_once_with(URL, wait_until="domcontentloaded")
    if missing:
        page.close.assert_not_called()
        repeat_page.goto.assert_not_called()
    else:
        repeat_page.goto.assert_awaited_once_with(
            URL, wait_until="domcontentloaded"
        )
        repeat_page.set_default_timeout.assert_called_once_with(1000)
    assert context.new_page.await_count == (1 if missing else 2)
    assert context.route.await_count == (2 if simulate else 1)
    assert isinstance(
        context.route.call_args.args[1].__self__, probe.BlockedSubmissionGate
    )
    context.unroute.assert_not_called()
    browser.new_context.assert_awaited_once_with(
        user_agent=AGENT,
        storage_state=storage,
        service_workers="block",
        accept_downloads=False,
    )
    assert storage == {"cookies": [], "origins": []}
    context.storage_state.assert_not_called()
    context.close.assert_awaited_once()
    if simulate:
        bridge.install.assert_awaited_once()
        bridge.stop.assert_called_once()
        bridge.allow_submit.assert_not_called()
        assert bridge.solve.await_count == int(not missing)
        if not missing:
            assert result["simulated_captcha_applied"]
            page.locator.return_value.first.fill.assert_awaited_once_with(
                "AVRDiagnostic"
            )
            solver = bridge.solve.call_args.args[0]
            assert isinstance(solver, probe.DiagnosticSolver)
            assert solver.delay == 0
    else:
        factory.assert_not_called()


@pytest.mark.parametrize(
    "kind,proxy", [("v2", None), ("turnstile", None), ("v2", "proxy")]
)
async def test_simulation_solver_never_creates_a_provider_task(
    monkeypatch, kind, proxy
):
    wait = AsyncMock()
    monkeypatch.setattr(probe.asyncio, "sleep", wait)
    challenge = (RecaptchaV2Challenge if kind == "v2" else TurnstileChallenge)(
        URL, "key"
    )
    solver = probe.DiagnosticSolver(50)
    if kind == "v2" and proxy is None:
        solution = await solver.solve(challenge, proxy_url=proxy)
        assert solution.token == "avr-diagnostic-invalid-token"
        wait.assert_awaited_once_with(50)
    else:
        with pytest.raises(CaptchaError):
            await solver.solve(challenge, proxy_url=proxy)
        wait.assert_not_called()


async def test_navigation_failure_closes_context_without_saving():
    page, context, browser = Mock(), Mock(), Mock()
    page.goto = AsyncMock(side_effect=BrowserError("private-url"))
    context.new_page = AsyncMock(return_value=page)
    context.route, context.close = AsyncMock(), AsyncMock()
    browser.new_context = AsyncMock(return_value=context)
    with pytest.raises(BrowserError):
        await probe.inspect_session(browser, URL, None, AGENT, 1000, 0)
    context.storage_state.assert_not_called()
    context.close.assert_awaited_once()


@pytest.mark.parametrize("simulate", [False, True])
async def test_comparison_preserves_saved_identity_without_persisting(
    monkeypatch,
    simulate,
):
    browser, manager = Mock(), MagicMock()
    browser.close = AsyncMock()
    api = manager.__aenter__.return_value
    api.chromium.launch = AsyncMock(return_value=browser)
    monkeypatch.setattr(probe, "async_playwright", lambda: manager)
    monkeypatch.setattr(
        probe, "headless_user_agent", AsyncMock(return_value=AGENT)
    )
    inspect = AsyncMock(return_value={"csrf_present": True})
    monkeypatch.setattr(probe, "inspect_session", inspect)
    state = {"cookies": [], "origins": []}
    result = await probe.compare(
        URL,
        BrowserSelection("brave"),
        1000,
        state,
        "Saved/2",
        0,
        simulate_form_captcha=simulate,
    )
    calls = inspect.await_args_list
    assert [c.args[2] for c in calls] == [state, None]
    assert [c.args[3] for c in calls] == ["Saved/2", AGENT]
    assert all(c.kwargs["simulate_form_captcha"] is simulate for c in calls)
    assert result["simulate_form_captcha"] is simulate
    assert result["saved_state_found"] and result["saved_provider_identity"]
    api.chromium.launch.assert_awaited_once_with(
        headless=True, timeout=1000, channel=None
    )
    browser.close.assert_awaited_once()


@pytest.mark.parametrize(
    "args",
    [
        [URL, "00000000-0000-0000-0000-000000000001"],
        [URL, "invalid", "--direct"],
        [
            "https://other.invalid/123",
            "00000000-0000-0000-0000-000000000001",
            "--direct",
        ],
    ],
)
def test_invalid_input_stops_before_loading_state(monkeypatch, args):
    settings = Mock(side_effect=AssertionError("must validate first"))
    monkeypatch.setattr(probe, "load_settings", settings)
    monkeypatch.setattr("sys.argv", ["probe", *args])
    if "other.invalid" in args[0]:
        assert probe.main() == 1
    else:
        with pytest.raises(SystemExit):
            probe.main()
    settings.assert_not_called()
