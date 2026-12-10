"""MTCaptcha provider selection, billing boundary and fixed request gate."""

import pytest

from avr.browser.captcha import BrowserCaptchaBridge, CaptchaTarget
from avr.captcha.base import (
    CaptchaError,
    MtCaptchaChallenge,
    TurnstileChallenge,
)
from tests.unit.test_browser_captcha import Page, Route, Solver
from tests.unit.test_captcha import Provider

PAGE = "https://serveur-prive.net/minecraft/example/vote"
SUBMIT = PAGE + "/form/ajax"


def bridge(*, inspection=False):
    page = Page()
    page.raw.update(
        url=PAGE,
        page=False,
        kind="mtcaptcha",
        action=None,
        data=None,
        pagedata=None,
    )
    item = BrowserCaptchaBridge(
        page,
        CaptchaTarget(
            PAGE,
            SUBMIT,
            "form#voteForm",
            ("mtcaptcha-verifiedtoken",),
            "mtcaptcha",
        ),
        inspection=inspection,
    )
    return page, item


async def test_mtcaptcha_task_accepts_token_without_solver_identity():
    provider = Provider(
        [
            {"errorId": 0, "taskId": 42},
            {
                "errorId": 0,
                "status": "ready",
                "solution": {"token": "mt-token"},
            },
        ]
    )
    page, item = bridge()
    await item.solve(provider.solver(), proxy_url=None, page_challenge=False)
    task = provider.requests[0][1]["task"]
    assert task == {
        "type": "MtCaptchaTaskProxyless",
        "websiteURL": PAGE,
        "websiteKey": "synthetic-sitekey",
    }
    assert len(provider.requests) == 2
    assert page.applications[0]["key"] == item.key + "_form"
    assert page.applications[0]["token"] == "mt-token"


async def test_form_and_page_select_different_contracts():
    page, item = bridge()
    solver = Solver()
    await item.solve(
        solver, proxy_url="http://proxy.example:80", page_challenge=False
    )
    assert isinstance(solver.calls[0][0], MtCaptchaChallenge)
    assert solver.calls[0][1] == "http://proxy.example:80"
    with pytest.raises(CaptchaError, match="already attempted"):
        await item.solve(solver, proxy_url=None, page_challenge=False)
    page.raw.update(
        page=True, action="managed", data="context", pagedata="page"
    )
    await item.solve(solver, proxy_url=None, page_challenge=True)
    assert isinstance(solver.calls[1][0], TurnstileChallenge)
    assert page.applications[1]["key"] == item.key


@pytest.mark.parametrize(
    "change",
    [
        {"kind": "turnstile"},
        {"id": "reset-widget"},
        {"document": "new-page"},
        {"sitekey": "changed-key"},
        {"used": True},
        {"ambiguous": True},
    ],
)
async def test_changed_form_discards_paid_solution(change):
    page, item = bridge()
    solver = Solver(lambda: page.raw.update(change))
    with pytest.raises(CaptchaError):
        await item.solve(solver, proxy_url=None, page_challenge=False)
    assert len(solver.calls) == 1 and not page.applications


async def test_inspection_never_installs_mtcaptcha_form_bridge():
    page, item = bridge(inspection=True)
    await item.install()
    assert len(page.scripts) == 1
    assert '"inspection": true' in page.scripts[0]
    with pytest.raises(CaptchaError):
        await item.solve(Solver(), proxy_url=None, page_challenge=False)
    with pytest.raises(CaptchaError):
        item.allow_submit()


@pytest.mark.parametrize(
    "url,allowed",
    [
        ("https://service.mtcaptcha.com/mtcv1/api/getchallenge.json", True),
        ("https://service2.mtcaptcha.com/mtcv1/api/getchallenge.json", True),
        ("https://service.mtcaptcha.com/other", False),
        ("http://service.mtcaptcha.com/mtcv1/api/test", False),
        ("https://service.mtcaptcha.com.evil.example/mtcv1/test", False),
        (SUBMIT, False),
        (PAGE, False),
    ],
)
async def test_mtcaptcha_request_gate_is_scoped(url, allowed):
    _, item = bridge()
    route = Route("POST", url)
    await item.guard_request(route)
    assert route.allowed is allowed


async def test_ajax_submission_permit_is_consumed_once():
    _, item = bridge()
    item.allow_submit()
    first, duplicate = Route("POST", SUBMIT), Route("POST", SUBMIT)
    await item.guard_request(first)
    await item.guard_request(duplicate)
    assert first.allowed and not duplicate.allowed
