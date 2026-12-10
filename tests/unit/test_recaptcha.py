"""Checkbox v2 tasks, freshness and the same-page request gate."""

import pytest

from avr.browser.captcha import BrowserCaptchaBridge, CaptchaTarget
from avr.captcha.base import (
    CaptchaError,
    RecaptchaV2Challenge,
    TurnstileChallenge,
)
from avr.captcha.twocaptcha import task_payload
from tests.unit.test_browser_captcha import Page, Route, Solver
from tests.unit.test_captcha import Provider

PAGE = "https://serveur-minecraft.com/123"
CHALLENGE = RecaptchaV2Challenge(PAGE, "synthetic-sitekey", "Browser/1")


def bridge(*, inspection=False):
    page = Page()
    page.raw.update(url=PAGE, page=False, kind="recaptcha_v2")
    return page, BrowserCaptchaBridge(
        page,
        CaptchaTarget(
            PAGE,
            PAGE,
            'form[name="form"]',
            ("g-recaptcha-response",),
            "recaptcha_v2",
        ),
        inspection=inspection,
    )


@pytest.mark.parametrize(
    "case", ["new", "same", "used", "inspection", "not-sent", "stopped"]
)
async def test_csrf_renewal_requires_one_consumed_post_and_new_document(case):
    page, value = bridge()
    await value.solve(Solver(), proxy_url=None, page_challenge=False)
    value.allow_submit()
    if case != "not-sent":
        route = Route("POST", PAGE)
        await value.guard_request(route)
    if case != "same":
        page.raw["document"] = "new-document"
    if case == "used":
        page.raw["used"] = True
    if case == "inspection":
        value.inspection = True
    if case == "stopped":
        value.stop()
    assert await value.renew_rejected_form() is (case == "new")
    if case == "new":
        assert not value.submit_permits and not value.submission_granted
        assert not await value.renew_rejected_form()
        await value.solve(Solver(), proxy_url=None, page_challenge=False)
        value.allow_submit()
        await value.guard_request(Route("POST", PAGE))
        page.raw["document"] = "third-document"
        assert not await value.renew_rejected_form()


@pytest.mark.parametrize(
    "proxy,route",
    [
        (None, {"type": "RecaptchaV2TaskProxyless"}),
        (
            "http://user:p%40ss@proxy.example:8080",
            {
                "type": "RecaptchaV2Task",
                "proxyType": "http",
                "proxyAddress": "proxy.example",
                "proxyPort": 8080,
                "proxyLogin": "user",
                "proxyPassword": "p@ss",
            },
        ),
        (
            "socks5://proxy.example:1080",
            {
                "type": "RecaptchaV2Task",
                "proxyType": "socks5",
                "proxyAddress": "proxy.example",
                "proxyPort": 1080,
            },
        ),
    ],
)
def test_checkbox_task_uses_selected_route_without_exporting_cookies(
    proxy, route
):
    assert task_payload(CHALLENGE, proxy) == {
        **route,
        "websiteURL": PAGE,
        "websiteKey": "synthetic-sitekey",
        "isInvisible": False,
        "userAgent": "Browser/1",
    }
    assert "Browser/1" not in repr(CHALLENGE)


@pytest.mark.parametrize(
    "proxy", ["https://proxy.example:443", "socks4://proxy.example:80"]
)
async def test_unsupported_proxy_stops_before_task_creation(proxy):
    provider = Provider([])
    with pytest.raises(CaptchaError, match="HTTP or SOCKS5"):
        await provider.solver().solve(CHALLENGE, proxy_url=proxy)
    assert not provider.requests


@pytest.mark.parametrize(
    "fields",
    [
        {"gRecaptchaResponse": "synthetic-token"},
        {"token": "synthetic-token"},
        {"gRecaptchaResponse": "synthetic-token", "token": "synthetic-token"},
        {"gRecaptchaResponse": "x" * 8192},
    ],
)
async def test_provider_response_names_and_bounded_long_tokens(fields):
    provider = Provider(
        [
            {"errorId": 0, "taskId": 42},
            {"errorId": 0, "status": "ready", "solution": fields},
        ]
    )
    result = await provider.solver().solve(CHALLENGE, proxy_url=None)
    assert result.token == next(iter(fields.values()))
    assert len(provider.requests) == 2
    assert result.token not in repr(result)


@pytest.mark.parametrize(
    "fields",
    [
        {"gRecaptchaResponse": ""},
        {"gRecaptchaResponse": None},
        {"gRecaptchaResponse": "x" * 8193},
        {"gRecaptchaResponse": "with whitespace"},
        {
            "gRecaptchaResponse": "first-private-token",
            "token": "other-private-token",
        },
    ],
)
async def test_invalid_or_conflicting_solution_stops_without_retry(fields):
    provider = Provider(
        [
            {"errorId": 0, "taskId": 42},
            {"errorId": 0, "status": "ready", "solution": fields},
        ]
    )
    with pytest.raises(CaptchaError) as error:
        await provider.solver().solve(CHALLENGE, proxy_url=None)
    assert error.value.code == "captcha_protocol"
    assert "private-token" not in str(error.value)
    assert len(provider.requests) == 2


async def test_form_solution_does_not_change_browser_identity_or_retry():
    page, item = bridge()
    solver = Solver(ua="Different provider browser")
    await item.solve(solver, proxy_url=None, page_challenge=False)
    assert isinstance(solver.calls[0][0], RecaptchaV2Challenge)
    assert page.applications[0]["key"] == item.key + "_form"
    assert not page.overrides
    with pytest.raises(CaptchaError, match="already attempted"):
        await item.solve(solver, proxy_url=None, page_challenge=False)
    assert len(solver.calls) == 1


async def test_page_challenge_keeps_its_separate_turnstile_contract():
    page, item = bridge()
    solver = Solver()
    page.raw["page"] = True
    await item.solve(solver, proxy_url=None, page_challenge=True)
    assert isinstance(solver.calls[0][0], TurnstileChallenge)
    assert page.applications[0]["key"] == item.key
    page.raw["page"] = False
    await item.solve(solver, proxy_url=None, page_challenge=False)
    assert isinstance(solver.calls[1][0], RecaptchaV2Challenge)
    assert page.applications[1]["key"] == item.key + "_form"


@pytest.mark.parametrize(
    "change",
    [
        {"kind": "mtcaptcha"},
        {"id": "reset-widget"},
        {"document": "changed-document"},
        {"sitekey": "changed-key"},
        {"used": True},
        {"ambiguous": True},
    ],
)
async def test_changed_capture_discards_pending_solution(change):
    page, item = bridge()
    solver = Solver(lambda: page.raw.update(change))
    with pytest.raises(CaptchaError):
        await item.solve(solver, proxy_url=None, page_challenge=False)
    assert len(solver.calls) == 1 and not page.applications


async def test_inspection_does_not_install_form_bridge_or_submit():
    page, item = bridge(inspection=True)
    await item.install()
    assert len(page.scripts) == 1
    with pytest.raises(CaptchaError):
        await item.solve(Solver(), proxy_url=None, page_challenge=False)
    route = Route("POST", PAGE)
    await item.guard_request(route)
    assert not route.allowed


@pytest.mark.parametrize(
    "method,url,allowed",
    [
        ("GET", PAGE, True),
        ("HEAD", PAGE, True),
        ("POST", PAGE, False),
        ("PUT", PAGE, False),
        ("POST", PAGE + "/other", False),
        (
            "POST",
            "https://www.google.com/recaptcha/api2/reload?k=public",
            True,
        ),
        ("POST", "https://www.recaptcha.net/recaptcha/api2/userverify", True),
        ("POST", "https://www.google.com/recaptcha/enterprise/reload", False),
        ("POST", "https://www.google.com/other", False),
        ("POST", "http://www.google.com/recaptcha/api2/reload", False),
        (
            "POST",
            "https://www.google.com.evil.example/recaptcha/api2/reload",
            False,
        ),
        ("POST", "https://user@www.google.com/recaptcha/api2/reload", False),
        ("POST", "https://www.google.com:8443/recaptcha/api2/reload", False),
    ],
)
async def test_same_page_navigation_and_scoped_verification_traffic(
    method, url, allowed
):
    _, item = bridge()
    route = Route(method, url)
    await item.guard_request(route)
    assert route.allowed is allowed


async def test_same_url_get_does_not_consume_the_single_post_permit():
    _, item = bridge()
    item.allow_submit()
    routes = [Route(method, PAGE) for method in ("GET", "POST", "GET", "POST")]
    for route in routes:
        await item.guard_request(route)
    assert [r.allowed for r in routes] == [True, True, True, False]
