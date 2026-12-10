"""The identity comparison remains isolated, bounded and read-only."""

from types import SimpleNamespace
from unittest.mock import AsyncMock, Mock

import pytest

from avr.browser.client import BrowserEvidence
from avr.browser.errors import BrowserError
from avr.browser.selection import BrowserSelection
from tests.helpers import site_fixture
from tools import headless_identity_probe as probe

URL = "https://serveur-minecraft.com/123"
AGENT = "Mozilla/5.0 Chrome/153.0.0.0 Safari/537.36"


def route_for(page, method, url, *, navigation=False, iframe=False):
    request = SimpleNamespace(
        method=method,
        url=url,
        frame=object() if iframe else page.main_frame,
        headers={"user-agent": AGENT, "cookie": "private-cookie"},
        is_navigation_request=lambda: navigation,
    )
    return SimpleNamespace(
        request=request, abort=AsyncMock(), continue_=AsyncMock()
    )


@pytest.mark.parametrize(
    "method,url,navigation,iframe,allowed",
    [
        ("GET", URL, True, False, True),
        ("POST", URL, True, False, False),
        ("POST", URL, False, False, False),
        ("PUT", URL, False, False, False),
        ("POST", URL + "?vote=1", False, False, False),
        ("GET", URL + "/other", True, False, False),
        ("GET", "https://other.invalid/", True, False, False),
        ("GET", "https://other.invalid/image.png", False, False, True),
        (
            "POST",
            "https://serveur-minecraft.com/cdn-cgi/challenge-platform/test",
            False,
            False,
            True,
        ),
        (
            "POST",
            "https://www.google.com/recaptcha/api2/reload",
            False,
            False,
            True,
        ),
        (
            "GET",
            "https://www.google.com/recaptcha/api2/anchor",
            True,
            True,
            True,
        ),
        ("POST", "https://www.google.com/other", False, False, False),
        ("POST", "https://api.2captcha.com/createTask", False, False, False),
    ],
)
async def test_request_gate_blocks_votes_and_allows_verification_only(
    method, url, navigation, iframe, allowed
):
    page = SimpleNamespace(main_frame=object())
    gate = probe.ReadOnlyGate(page, URL)
    route = route_for(page, method, url, navigation=navigation, iframe=iframe)
    await gate.handle(route)
    assert route.continue_.await_count == int(allowed)
    assert route.abort.await_count == int(not allowed)
    assert gate.request_user_agent == (
        AGENT if allowed and navigation and not iframe else None
    )


def mock_browser(agent=AGENT):
    page = Mock()
    page.evaluate = AsyncMock(return_value=agent)
    context = Mock()
    context.route = AsyncMock()
    context.new_page = AsyncMock(return_value=page)
    context.close = AsyncMock()
    browser = Mock()
    browser.version = "153.0.0.0"
    browser.new_context = AsyncMock(return_value=context)
    browser.close = AsyncMock()
    return browser, context, page


@pytest.mark.parametrize(
    "agent", [AGENT, None, "private\nvalue", "HeadlessChrome/153"]
)
async def test_visible_sample_never_navigates_and_closes_on_invalid_identity(
    agent,
):
    browser, context, page = mock_browser(agent)
    api = SimpleNamespace(
        chromium=SimpleNamespace(launch=AsyncMock(return_value=browser))
    )
    if agent == AGENT:
        result = await probe.visible_identity(
            api, BrowserSelection("brave"), 1000
        )
        assert result == (AGENT, "153.0.0.0")
    else:
        with pytest.raises(ValueError):
            await probe.visible_identity(api, BrowserSelection("brave"), 1000)
    page.goto.assert_not_called()
    page.locator.assert_not_called()
    context.storage_state.assert_not_called()
    context.close.assert_awaited_once()
    browser.close.assert_awaited_once()
    route = route_for(page, "GET", URL)
    await context.route.call_args.args[1](route)
    route.abort.assert_awaited_once()


@pytest.mark.parametrize("failure", [False, True])
async def test_probe_inspection_uses_read_only_snapshot_and_closes(
    monkeypatch, failure
):
    browser, context, _page = mock_browser()
    session = Mock()
    session.navigate = AsyncMock(
        return_value=BrowserEvidence(
            URL,
            "",
            (),
            False,
            site_fixture("serveur-minecraft-com", "provider-form.html"),
            page_status_code=200,
        ),
        side_effect=BrowserError("private driver error") if failure else None,
    )
    monkeypatch.setattr(probe, "_PlaywrightSession", lambda *a, **kw: session)
    if failure:
        with pytest.raises(BrowserError):
            await probe.inspect_case(browser, URL, AGENT, 1000)
    else:
        result = await probe.inspect_case(browser, URL, AGENT, 1000)
        assert result["headless"]
        assert result["page_status_code"] == 200
        assert result["assessment"] == "manual"
        assert result["verification_kind"] == "site_captcha"
        assert result["nickname_found"] and result["submit_found"]
        assert not result["user_agent_has_headless"]
        assert "private" not in repr(result) and AGENT not in repr(result)
    browser.new_context.assert_awaited_once_with(
        service_workers="block", user_agent=AGENT, accept_downloads=False
    )
    session.navigate.assert_awaited_once_with(URL)
    session.fill.assert_not_called()
    session.click.assert_not_called()
    session.stop_diagnostics.assert_called_once()
    context.storage_state.assert_not_called()
    context.close.assert_awaited_once()


@pytest.mark.parametrize("case_error", [False, True])
async def test_comparison_has_one_headless_process_and_repeat_control(
    monkeypatch, case_error
):
    browser, _, _ = mock_browser()
    api = SimpleNamespace(
        chromium=SimpleNamespace(launch=AsyncMock(return_value=browser))
    )
    manager = Mock()
    manager.__aenter__ = AsyncMock(return_value=api)
    manager.__aexit__ = AsyncMock(return_value=None)
    monkeypatch.setattr(probe, "async_playwright", lambda: manager)
    sample = AsyncMock(return_value=(AGENT, browser.version))
    monkeypatch.setattr(probe, "visible_identity", sample)
    visit = AsyncMock(
        side_effect=BrowserError("Target closed: private secret")
        if case_error
        else None,
        return_value={"assessment": "blocked"},
    )
    monkeypatch.setattr(probe, "inspect_case", visit)
    selection = BrowserSelection("chromium", channel="chromium")
    result = await probe.compare(URL, selection, 1000)
    api.chromium.launch.assert_awaited_once_with(
        channel="chromium", headless=True, timeout=1000
    )
    assert [c.args[2] for c in visit.await_args_list] == [None, AGENT, None]
    assert len(result["comparisons"]) == 3
    assert "private" not in repr(result)
    if case_error:
        assert all(c["error_code"] == "closed" for c in result["comparisons"])
    sample.assert_awaited_once_with(api, selection, 1000)
    browser.close.assert_awaited_once()


@pytest.mark.parametrize(
    "args",
    [
        [URL],
        ["https://other.invalid/123", "--direct"],
        ["https://user:secret@serveur-minecraft.com/123", "--direct"],
    ],
)
def test_probe_requires_explicit_direct_route_and_validates_before_launch(
    monkeypatch, args, capsys
):
    settings = Mock(
        side_effect=AssertionError("Must validate before settings")
    )
    monkeypatch.setattr(probe, "load_settings", settings)
    monkeypatch.setattr("sys.argv", ["headless_identity_probe.py", *args])
    if "--direct" not in args:
        with pytest.raises(SystemExit) as exc:
            probe.main()
        assert exc.value.code == 2
    else:
        assert probe.main() == 1
        assert "probe_configuration" in capsys.readouterr().out
    settings.assert_not_called()
