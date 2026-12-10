"""Compare CSRF sessions without sending votes or paid tasks."""

import argparse
import asyncio
import json
import sys
from contextlib import suppress
from dataclasses import dataclass
from http.cookies import CookieError, SimpleCookie
from urllib.parse import parse_qs, urlsplit
from uuid import UUID

from playwright.async_api import (
    Browser,
    Page,
    Route,
    StorageState,
    async_playwright,
)

from avr.browser.captcha import BrowserCaptchaBridge
from avr.browser.errors import BrowserError, browser_error_kind
from avr.browser.identity import headless_user_agent
from avr.browser.selection import BrowserSelection, resolve_browser
from avr.browser.state import load_browser_state, session_state_path
from avr.captcha.base import (
    CaptchaChallenge,
    CaptchaError,
    CaptchaSolution,
    RecaptchaV2Challenge,
)
from avr.config.loader import load_settings
from tools.headless_identity_probe import ADAPTER, ReadOnlyGate


@dataclass(frozen=True)
class DiagnosticSolver:
    """Return a delayed invalid placeholder without calling a provider."""

    delay: int

    async def solve(
        self, challenge: CaptchaChallenge, *, proxy_url: str | None
    ) -> CaptchaSolution:
        """Exercise only the standard form widget behind the POST blocker."""
        if not isinstance(challenge, RecaptchaV2Challenge) or proxy_url:
            raise CaptchaError("probe_configuration", "Unsupported simulation")
        await asyncio.sleep(self.delay)
        return CaptchaSolution("avr-diagnostic-invalid-token")


async def form_token(page: Page) -> str | None:
    """Read one enabled CSRF input; retain its value only in memory."""
    value = await page.evaluate("""() => {
        const forms = document.querySelectorAll('form[name="form"]');
        if (forms.length !== 1) return null;
        const fields = forms[0].querySelectorAll('[name="form[_token]"]');
        if (fields.length !== 1 || fields[0].disabled) return null;
        return fields[0].value;
    }""")
    return value if isinstance(value, str) and 0 < len(value) <= 4096 else None


async def session_cookies(page: Page, url: str) -> tuple[str, ...]:
    """Read applicable PHP session values without exporting them."""
    cookies = await page.context.cookies(url)
    return tuple(
        sorted(c["value"] for c in cookies if c["name"] == "PHPSESSID")
    )


def submission_summary(
    body: str | None,
    headers: dict[str, str],
    url: str,
    token: str,
    cookies: tuple[str, ...],
) -> dict[str, object]:
    """Compare private request data and return booleans/counts only."""
    fields = (
        parse_qs(body, keep_blank_values=True, max_num_fields=32)
        if body is not None and len(body) <= 32768
        else {}
    )
    posted = fields.get("form[_token]", [])
    cookie = SimpleCookie()
    with suppress(CookieError):
        cookie.load(headers.get("cookie", ""))
    session = cookie.get("PHPSESSID")
    origin = urlsplit(url)
    expected_origin = f"{origin.scheme}://{origin.netloc}"
    return {
        "submission_intercepted": True,
        "captcha_field_count": len(fields.get("g-recaptcha-response", [])),
        "captcha_field_populated": bool(
            fields.get("g-recaptcha-response", [""])[0]
        ),
        "csrf_field_count": len(posted),
        "posted_csrf_matches_form": posted == [token],
        "session_cookie_in_request": session is not None,
        "request_session_matches_context": (
            len(cookies) == 1
            and session is not None
            and session.value == cookies[0]
        ),
        "origin_matches_site": headers.get("origin") == expected_origin,
        "referer_matches_page": headers.get("referer") == url,
    }


class BlockedSubmissionGate(ReadOnlyGate):
    """Inspect the native POST privately, then abort it unconditionally."""

    def __init__(self, page: Page, source: str) -> None:
        super().__init__(page, source)
        self.expected_token: str | None = None
        self.expected_cookies: tuple[str, ...] = ()
        self.captured: asyncio.Future[dict[str, object]] = (
            asyncio.get_running_loop().create_future()
        )

    async def handle(self, route: Route) -> None:
        """Never grant a form POST, even if diagnostics fail."""
        request = route.request
        if request.method == "POST" and request.url == self.source:
            result: dict[str, object] = {"submission_intercepted": True}
            try:
                if self.expected_token is not None:
                    result = submission_summary(
                        request.post_data,
                        await asyncio.wait_for(request.all_headers(), 2),
                        self.source,
                        self.expected_token,
                        self.expected_cookies,
                    )
            except BrowserError, ValueError, TimeoutError:
                result["comparison_unavailable"] = True
            finally:
                await route.abort()
                if not self.captured.done():
                    self.captured.set_result(result)
            return
        await super().handle(route)


async def inspect_session(
    browser: Browser,
    url: str,
    storage: StorageState | None,
    agent: str | None,
    timeout: int,
    delay: int,
    *,
    simulate_form_captcha: bool = False,
) -> dict[str, object]:
    """Read, wait, block the native submit, then compare a second page GET."""
    context = await browser.new_context(
        user_agent=agent,
        storage_state=storage,
        service_workers="block",
        accept_downloads=False,
    )
    bridge = None
    try:
        page = await context.new_page()
        page.set_default_timeout(timeout)
        if simulate_form_captcha:
            target = ADAPTER.browser_captcha_target(url)
            if target is None or target.form_kind != "recaptcha_v2":
                raise ValueError("Unsupported simulation target")
            bridge = BrowserCaptchaBridge(page, target, inspection=False)
            await bridge.install()
        gate = BlockedSubmissionGate(page, url)
        # Register last: this context-wide blocker takes precedence over the
        # production bridge's routing, including after replacing the tab.
        # Never grant the bridge a submission permit in this diagnostic.
        await context.route("**/*", gate.handle)
        response = await page.goto(url, wait_until="domcontentloaded")
        token = await form_token(page)
        initial_cookies = await session_cookies(page, url)
        result: dict[str, object] = {
            "page_status_code": response.status if response else None,
            "csrf_present": token is not None,
            "initial_session_cookie_count": len(initial_cookies),
        }
        if token is None:
            return result
        if bridge is not None:
            await page.locator(ADAPTER.recipe.nickname).first.fill(
                "AVRDiagnostic"
            )
            await bridge.solve(
                DiagnosticSolver(delay), proxy_url=None, page_challenge=False
            )
            result["simulated_captcha_applied"] = bridge.applied == 1
        else:
            await asyncio.sleep(delay)
        later_token = await form_token(page)
        later_cookies = await session_cookies(page, url)
        result.update(
            csrf_unchanged_during_wait=later_token == token,
            session_cookie_count_after_wait=len(later_cookies),
            session_unchanged_during_wait=later_cookies == initial_cookies,
        )
        if later_token is None:
            return result
        gate.expected_token = later_token
        gate.expected_cookies = later_cookies
        try:
            await page.locator(
                'form[name="form"] button[type="submit"]'
            ).click(no_wait_after=True)
        except BrowserError as exc:
            result["click_error"] = browser_error_kind(exc)
        try:
            result.update(await asyncio.wait_for(gate.captured, timeout=3))
        except TimeoutError:
            result["submission_intercepted"] = False
        # abort() does not await Chromium's error-page navigation. Retire that
        # page before the next GET, retaining cookies in this same context and
        # leaving the context-wide submission blocker installed throughout.
        await page.close()
        page = await context.new_page()
        page.set_default_timeout(timeout)
        gate.page = page
        response = await page.goto(url, wait_until="domcontentloaded")
        reloaded_token = await form_token(page)
        reloaded_cookies = await session_cookies(page, url)
        result.update(
            repeat_status_code=response.status if response else None,
            csrf_present_after_reload=reloaded_token is not None,
            csrf_unchanged_after_reload=reloaded_token == later_token,
            session_unchanged_after_reload=reloaded_cookies == later_cookies,
            session_cookie_count_after_reload=len(reloaded_cookies),
        )
        return result
    finally:
        if bridge is not None:
            bridge.stop()
        await context.close()


async def compare(
    url: str,
    selection: BrowserSelection,
    timeout: int,
    storage: StorageState | None,
    saved_agent: str | None,
    delay: int,
    *,
    simulate_form_captcha: bool = False,
) -> dict[str, object]:
    """Compare isolated copies concurrently; never persist either context."""
    async with async_playwright() as api:
        browser = await api.chromium.launch(
            **selection.launch_options(headless=True, timeout_ms=timeout)
        )
        try:
            default_agent = await headless_user_agent(browser)

            async def run_case(
                label: str, state: StorageState | None, agent: str | None
            ) -> dict[str, object]:
                try:
                    value = await inspect_session(
                        browser,
                        url,
                        state,
                        agent,
                        timeout,
                        delay,
                        simulate_form_captcha=simulate_form_captcha,
                    )
                except CaptchaError as exc:
                    value = {"error_code": exc.code}
                except BrowserError as exc:
                    value = {"error_code": browser_error_kind(exc)}
                return {"case": label, **value}

            cases = await asyncio.gather(
                run_case("saved_copy", storage, saved_agent or default_agent),
                run_case("fresh", None, default_agent),
            )
            return {
                "browser": selection.label,
                "headless": True,
                "direct": True,
                "saved_state_found": storage is not None,
                "saved_provider_identity": saved_agent is not None,
                "wait_seconds": delay,
                "simulate_form_captcha": simulate_form_captcha,
                "comparisons": cases,
            }
        finally:
            await browser.close()


def main() -> int:
    """Load only the selected direct session; emit no tokens or cookies."""
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("url")
    parser.add_argument("project", type=UUID)
    parser.add_argument("--channel")
    parser.add_argument("--direct", action="store_true", required=True)
    parser.add_argument(
        "--simulate-form-captcha",
        action="store_true",
        help="Prepare the form with a dummy token; block every vote POST.",
    )
    parser.add_argument(
        "--wait-seconds",
        type=int,
        choices=range(0, 61),
        default=50,
        metavar="0..60",
    )
    args = parser.parse_args()
    try:
        url = ADAPTER.parse_url(args.url).canonical_url
        settings = load_settings()
        selection = resolve_browser(
            args.channel or settings.browser_channel,
            settings.browser_executable_path,
        )
        path = session_state_path(
            settings.database_path.parent / "sessions", str(args.project), None
        )
        storage, saved_agent = load_browser_state(path)
        print(
            f"Comparing sessions with a {args.wait_seconds}s wait; "
            "all vote POSTs are blocked. No provider task or session save.",
            file=sys.stderr,
        )
        result = asyncio.run(
            compare(
                url,
                selection,
                max(1, int(settings.browser_timeout_seconds * 1000)),
                storage,
                saved_agent,
                args.wait_seconds,
                simulate_form_captcha=args.simulate_form_captcha,
            )
        )
    except BrowserError as exc:
        print(json.dumps({"error_code": browser_error_kind(exc)}))
        return 1
    except ValueError, OSError:
        print(json.dumps({"error_code": "probe_configuration"}))
        return 1
    print(json.dumps(result))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
