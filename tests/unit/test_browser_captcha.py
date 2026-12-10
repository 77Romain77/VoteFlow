"""Offline capture validation, freshness, budgets and request gates."""

import asyncio
from copy import deepcopy
from types import SimpleNamespace

import pytest

from avr.browser.captcha import (
    BrowserCaptchaBridge,
    CaptchaTarget,
    parse_capture,
)
from avr.captcha.base import CaptchaError, CaptchaSolution

PAGE = "https://top-serveurs.net/minecraft/vote/example"
SUBMIT = "https://vote.top-serveurs.net/vote/minecraft/example"
RAW = {
    "document": "synthetic-document",
    "id": "synthetic-widget",
    "url": PAGE,
    "page": True,
    "used": False,
    "sitekey": "synthetic-sitekey",
    "action": "managed",
    "data": "synthetic-data",
    "pagedata": "synthetic-pagedata",
    "user_agent": "Synthetic Browser/1",
}


class Page:
    def __init__(self):
        self.raw = deepcopy(RAW)
        self.applications = []
        self.result = "applied"
        self.context = self
        self.scripts = []
        self.routes = []
        self.overrides = []
        self.identity_effect = None
        self.identity_error = None

    async def add_init_script(self, *, script):
        self.scripts.append(script)

    async def route(self, pattern, handler):
        self.routes.append((pattern, handler))

    async def new_cdp_session(self, page):
        assert page is self
        return self

    async def send(self, method, params):
        self.overrides.append((method, params))
        if self.identity_error:
            raise self.identity_error
        self.raw["user_agent"] = params["userAgent"]
        if self.identity_effect:
            self.identity_effect()

    async def evaluate(self, script, arg=None):
        if arg is None:
            assert script == "() => navigator.userAgent"
            return self.raw["user_agent"]
        if isinstance(arg, str):
            return deepcopy(self.raw)
        self.applications.append(arg)
        if isinstance(self.result, Exception):
            raise self.result
        return self.result


class Solver:
    def __init__(self, effect=None, ua="Synthetic Browser/1"):
        self.calls = []
        self.effect = effect
        self.ua = ua

    async def solve(self, challenge, *, proxy_url):
        self.calls.append((challenge, proxy_url))
        if self.effect:
            self.effect()
        return CaptchaSolution("synthetic-token", self.ua)


def bridge(*, inspection=False):
    page = Page()
    return page, BrowserCaptchaBridge(
        page,
        CaptchaTarget(
            PAGE,
            SUBMIT,
            "form#voteForm",
            ("cf-turnstile-response", "cloudflare-token-captcha"),
        ),
        inspection=inspection,
    )


@pytest.mark.parametrize(
    "change",
    [
        {"ambiguous": True},
        {"used": True},
        {"url": "https://other.example"},
        {"page": False},
        {"sitekey": None},
        {"sitekey": "x" * 257},
        {"document": ""},
        {"action": None},
        {"data": None},
        {"pagedata": None},
        {"pagedata": "x" * 32769},
        {"user_agent": "x\nsecret"},
        {"id": 123},
    ],
)
def test_invalid_capture_is_rejected_without_secret_echo(change):
    with pytest.raises(CaptchaError) as error:
        parse_capture(RAW | change, PAGE, page_challenge=True)
    assert "synthetic-data" not in str(error.value)


def test_form_capture_does_not_require_page_challenge_fields():
    value = RAW | {
        "page": False,
        "action": None,
        "data": None,
        "pagedata": None,
    }
    result = parse_capture(value, PAGE, page_challenge=False)
    assert result.challenge.pagedata is None
    assert "synthetic-pagedata" not in repr(
        parse_capture(RAW, PAGE, page_challenge=True)
    )


async def test_install_precedes_navigation_and_scopes_script():
    page, item = bridge()
    await item.install()
    assert len(page.scripts) == len(page.routes) == 1
    assert PAGE in page.scripts[0]
    assert "synthetic-token" not in page.scripts[0]


async def test_one_task_per_kind_and_fixed_route():
    page, item = bridge()
    solver = Solver()
    await item.solve(
        solver, proxy_url="http://proxy.example:80", page_challenge=True
    )
    assert len(solver.calls) == len(page.applications) == item.applied == 1
    assert solver.calls[0][1] == "http://proxy.example:80"
    with pytest.raises(CaptchaError, match="already attempted"):
        await item.solve(solver, proxy_url=None, page_challenge=True)
    page.raw = RAW | {"document": "form-document", "page": False}
    await item.solve(
        solver, proxy_url="http://proxy.example:80", page_challenge=False
    )
    assert len(solver.calls) == 2
    assert item.applied == 2
    with pytest.raises(CaptchaError, match="already attempted"):
        await item.solve(solver, proxy_url=None, page_challenge=False)


@pytest.mark.parametrize(
    "change",
    [
        {"document": "new-document"},
        {"id": "new-widget"},
        {"data": "new-context"},
        {"user_agent": "Changed Browser/2"},
        {"used": True},
        {"ambiguous": True},
    ],
)
async def test_changed_page_never_receives_solution(change):
    page, item = bridge()
    solver = Solver(lambda: page.raw.update(change))
    with pytest.raises(CaptchaError):
        await item.solve(solver, proxy_url=None, page_challenge=True)
    assert len(solver.calls) == 1 and not page.applications


@pytest.mark.parametrize(
    "ua", [None, "", " ", "x\nsecret", "x" * 1025, "x\x7f"]
)
async def test_page_challenge_identity_stops_without_injection_or_retry(ua):
    page, item = bridge()
    solver = Solver(ua=ua)
    with pytest.raises(CaptchaError) as error:
        await item.solve(solver, proxy_url=None, page_challenge=True)
    assert error.value.code == "captcha_user_agent"
    with pytest.raises(CaptchaError, match="already attempted"):
        await item.solve(solver, proxy_url=None, page_challenge=True)
    assert len(solver.calls) == 1
    assert item.applied == item.submit_permits == 0
    assert not page.applications


async def test_page_identity_is_adopted_before_callback_without_another_task():
    page, item = bridge(inspection=True)
    solver = Solver(ua="Provider Browser/2")
    await item.solve(solver, proxy_url=None, page_challenge=True)
    assert page.overrides == [
        ("Emulation.setUserAgentOverride", {"userAgent": "Provider Browser/2"})
    ]
    assert page.applications[0]["user_agent"] == "Provider Browser/2"
    assert item.identity.user_agent == "Provider Browser/2"
    assert len(solver.calls) == item.applied == 1
    assert item.submit_permits == 0


@pytest.mark.parametrize("changed", ["document", "id", "data", "user_agent"])
async def test_identity_handoff_still_rejects_changed_capture(changed):
    page, item = bridge()
    page.identity_effect = lambda: page.raw.update({changed: "changed"})
    with pytest.raises(CaptchaError):
        await item.solve(
            Solver(ua="Provider Browser/2"),
            proxy_url=None,
            page_challenge=True,
        )
    assert not page.applications and item.applied == 0


async def test_failed_identity_change_never_injects_or_retries():
    from avr.browser.errors import BrowserError

    page, item = bridge()
    page.identity_error = BrowserError("private-provider-value")
    solver = Solver(ua="Provider Browser/2")
    with pytest.raises(CaptchaError) as error:
        await item.solve(solver, proxy_url=None, page_challenge=True)
    assert error.value.code == "captcha_user_agent"
    assert "private-provider-value" not in str(error.value)
    with pytest.raises(CaptchaError, match="already attempted"):
        await item.solve(solver, proxy_url=None, page_challenge=True)
    assert len(solver.calls) == 1 and not page.applications
    assert item.identity.user_agent is None


async def test_stop_during_identity_handoff_never_injects():
    page, item = bridge()
    page.identity_effect = item.stop
    with pytest.raises(CaptchaError, match="stopped"):
        await item.solve(
            Solver(ua="Provider Browser/2"),
            proxy_url=None,
            page_challenge=True,
        )
    assert not page.applications


@pytest.mark.parametrize(
    "ua", [None, "Synthetic Browser/1", "Different Browser/2"]
)
async def test_form_solution_identity_does_not_block_callback(ua):
    page, item = bridge()
    page.raw.update(page=False, action=None, data=None, pagedata=None)
    solver = Solver(ua=ua)
    await item.solve(solver, proxy_url=None, page_challenge=False)
    assert len(solver.calls) == item.applied == 1
    assert page.applications == [
        {
            "key": item.key,
            "document": RAW["document"],
            "id": RAW["id"],
            "token": "synthetic-token",
            "user_agent": RAW["user_agent"],
        }
    ]
    assert page.raw["user_agent"] == RAW["user_agent"]
    assert not page.overrides and item.identity.user_agent is None
    assert item.submit_permits == 0
    with pytest.raises(CaptchaError, match="already attempted"):
        await item.solve(solver, proxy_url=None, page_challenge=False)
    assert len(solver.calls) == len(page.applications) == 1


@pytest.mark.parametrize(
    "error",
    [CaptchaError("captcha_timeout", "Deadline"), asyncio.CancelledError()],
)
async def test_provider_failure_or_cancellation_never_recreates_task(error):
    page, item = bridge()

    def fail():
        raise error

    solver = Solver(fail)
    with pytest.raises(type(error)):
        await item.solve(solver, proxy_url=None, page_challenge=True)
    with pytest.raises(CaptchaError, match="already attempted"):
        await item.solve(solver, proxy_url=None, page_challenge=True)
    assert len(solver.calls) == 1 and not page.applications


async def test_missing_capture_never_charges():
    page, item = bridge()
    page.raw = None
    solver = Solver()
    with pytest.raises(CaptchaError):
        await item.solve(
            solver, proxy_url=None, page_challenge=True, capture_timeout=0
        )
    assert not solver.calls


async def test_inspection_never_solves_form_or_grants_submission():
    _page, item = bridge(inspection=True)
    solver = Solver()
    with pytest.raises(CaptchaError):
        await item.solve(solver, proxy_url=None, page_challenge=False)
    with pytest.raises(CaptchaError):
        item.allow_submit()
    assert not solver.calls
    await item.solve(solver, proxy_url=None, page_challenge=True)
    assert item.applied == 1


@pytest.mark.parametrize("result", ["stale", "callback_failed"])
async def test_callback_failure_has_no_retry(result):
    page, item = bridge()
    page.result = result
    solver = Solver()
    with pytest.raises(CaptchaError) as error:
        await item.solve(solver, proxy_url=None, page_challenge=True)
    assert error.value.code == "captcha_callback"
    assert item.applied == 0
    assert len(page.applications) == 1


async def test_stopping_during_solve_discards_solution():
    page, item = bridge()
    with pytest.raises(CaptchaError, match="stopped"):
        await item.solve(
            Solver(item.stop), proxy_url=None, page_challenge=True
        )
    assert not page.applications


class Route:
    def __init__(self, method, url):
        self.request = SimpleNamespace(method=method, url=url)
        self.allowed = None

    async def continue_(self):
        self.allowed = True

    async def abort(self):
        self.allowed = False


@pytest.mark.parametrize(
    "method,url,allowed",
    [
        ("GET", PAGE, True),
        ("POST", PAGE, False),
        ("GET", SUBMIT, False),
        ("POST", SUBMIT, False),
        ("POST", "https://challenges.cloudflare.com/turnstile/v0/test", True),
        (
            "POST",
            "https://top-serveurs.net/cdn-cgi/challenge-platform/test",
            True,
        ),
        (
            "POST",
            "https://other.example/cdn-cgi/challenge-platform/test",
            False,
        ),
        ("POST", "https://challenges.cloudflare.com.evil.example/test", False),
        ("POST", "http://challenges.cloudflare.com/test", False),
    ],
)
async def test_verification_guard_allows_only_expected_traffic(
    method, url, allowed
):
    _, item = bridge(inspection=True)
    route = Route(method, url)
    await item.guard_request(route)
    assert route.allowed is allowed


async def test_click_permit_allows_one_exact_post_and_freezes_on_stop():
    _, item = bridge()
    item.allow_submit()
    routes = [Route("POST", SUBMIT) for _ in range(3)]
    for route in routes[:2]:
        await item.guard_request(route)
    with pytest.raises(CaptchaError):
        item.allow_submit()
    item.stop()
    with pytest.raises(CaptchaError):
        item.allow_submit()
    await item.guard_request(routes[2])
    assert [r.allowed for r in routes] == [True, False, False]
