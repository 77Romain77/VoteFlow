"""Bounded browser challenge solving with no automatic provider retries."""

import asyncio
import json
from dataclasses import dataclass, field, replace
from time import monotonic
from typing import Literal, Protocol, runtime_checkable
from urllib.parse import urlsplit
from uuid import uuid4

from playwright.async_api import Page, Route

from avr.browser.captcha_script import CAPTURE_SCRIPT
from avr.browser.errors import BrowserError, browser_error_kind
from avr.browser.identity import BrowserIdentity
from avr.browser.mtcaptcha_script import MTCAPTCHA_SCRIPT
from avr.browser.recaptcha_script import RECAPTCHA_SCRIPT
from avr.captcha.base import (
    CaptchaChallenge,
    CaptchaError,
    CaptchaSolver,
    MtCaptchaChallenge,
    RecaptchaV2Challenge,
    TurnstileChallenge,
)

type CaptchaFormKind = Literal["turnstile", "mtcaptcha", "recaptcha_v2"]


@dataclass(frozen=True, slots=True)
class CaptchaTarget:
    """Adapter-owned page, form and token controls for one execution."""

    source_url: str
    submit_url: str
    form_selector: str
    token_fields: tuple[str, ...]
    form_kind: CaptchaFormKind = "turnstile"


@runtime_checkable
class CaptchaBrowserSession(Protocol):
    """Optional browser capability, enabled only by an explicit command."""

    async def enable_captcha(
        self, target: CaptchaTarget, *, inspection: bool
    ) -> None:
        """Install capture and prevent premature form submissions."""
        ...

    async def solve_captcha(
        self,
        solver: CaptchaSolver,
        *,
        proxy_url: str | None,
        page_challenge: bool,
    ) -> None:
        """Solve once; a replacement form needs explicit renewal."""
        ...


@dataclass(frozen=True, slots=True)
class CapturedChallenge:
    """One render call bound to its original document."""

    document: str
    widget: str
    challenge: CaptchaChallenge = field(repr=False)


@runtime_checkable
class RejectedFormRecovery(Protocol):
    """Optional renewal after an adapter proves an explicit CSRF rejection."""

    async def renew_rejected_form(self) -> bool:
        """Allow one new document's form challenge, never a blind replay."""
        ...


def parse_capture(
    raw: object,
    source_url: str,
    *,
    page_challenge: bool,
    form_kind: CaptchaFormKind = "turnstile",
) -> CapturedChallenge:
    """Validate bounded browser data before any provider charge."""
    field_form = not page_challenge and form_kind != "turnstile"
    if (
        not isinstance(raw, dict)
        or raw.get("ambiguous")
        or raw.get("used")
        or (field_form and raw.get("kind") != form_kind)
    ):
        raise CaptchaError(
            "captcha_capture",
            "No unique, unused CAPTCHA destination was captured",
        )
    if raw.get("url") != source_url or raw.get("page") is not page_challenge:
        raise CaptchaError(
            "captcha_capture",
            "The captured challenge does not match this page",
        )
    values: dict[str, str | None] = {}
    limits = {
        "document": 128,
        "id": 128,
        "sitekey": 256,
        "action": 256,
        "data": 4096,
        "pagedata": 32768,
        "user_agent": 1024,
    }
    required = {"document", "id", "sitekey", "user_agent"}
    if page_challenge:
        required.update(("action", "data", "pagedata"))
    for name, limit in limits.items():
        value = raw.get(name)
        if value is None and name not in required:
            values[name] = None
        elif (
            isinstance(value, str)
            and 0 < len(value) <= limit
            and not any(ord(c) < 32 for c in value)
        ):
            values[name] = value
        else:
            raise CaptchaError(
                "captcha_capture",
                "CAPTCHA parameters are missing or invalid",
            )
    challenge: CaptchaChallenge
    if field_form:
        form_type = (
            MtCaptchaChallenge
            if form_kind == "mtcaptcha"
            else RecaptchaV2Challenge
        )
        challenge = form_type(
            source_url, values["sitekey"] or "", values["user_agent"]
        )
    else:
        challenge = TurnstileChallenge(
            source_url,
            values["sitekey"] or "",
            values["action"],
            values["data"],
            values["pagedata"],
            values["user_agent"],
        )
    return CapturedChallenge(
        values["document"] or "", values["id"] or "", challenge
    )


def challenge_request(
    url: str,
    source_url: str,
    *,
    mtcaptcha: bool = False,
    recaptcha: bool = False,
) -> bool:
    """Permit verification traffic without opening arbitrary POST routes."""
    target, source = urlsplit(url), urlsplit(source_url)
    return (
        target.scheme == "https"
        and not target.username
        and not target.password
        and target.port in (None, 443)
        and (
            target.hostname == "challenges.cloudflare.com"
            or (
                recaptcha
                and target.hostname in ("www.google.com", "www.recaptcha.net")
                and target.path.startswith("/recaptcha/api2/")
            )
            or (
                mtcaptcha
                and target.hostname
                in ("service.mtcaptcha.com", "service2.mtcaptcha.com")
                and target.path.startswith("/mtcv1/")
            )
            or (
                target.netloc == source.netloc
                and target.path.startswith("/cdn-cgi/challenge-platform/")
            )
        )
    )


class BrowserCaptchaBridge:
    """Bound tasks and POSTs; permit one explicit rejected-form renewal."""

    def __init__(
        self,
        page: Page,
        target: CaptchaTarget,
        *,
        inspection: bool,
        identity: BrowserIdentity | None = None,
    ) -> None:
        self.page = page
        self.target = target
        self.source_url = target.source_url
        self.submit_url = target.submit_url
        self.inspection = inspection
        self.identity = identity if identity is not None else BrowserIdentity()
        self.key = "__avr_" + uuid4().hex
        self.attempted: set[bool] = set()
        self.applied = 0
        self.active = True
        self.submit_permits = 0
        self.submission_granted = False
        self.form_document: str | None = None
        self.form_renewed = False

    async def install(self) -> None:
        """Capture before navigation and guard all pages in this context."""
        config = {
            "key": self.key,
            "source": self.source_url,
            "form": self.target.form_selector,
            "inspection": self.inspection
            or self.target.form_kind != "turnstile",
            "fields": self.target.token_fields,
        }
        await self.page.add_init_script(
            script=f"{CAPTURE_SCRIPT}({json.dumps(config)});"
        )
        if self.target.form_kind != "turnstile" and not self.inspection:
            form_config = {
                "key": self.key + "_form",
                "source": self.source_url,
                "submit": self.submit_url,
                "form": self.target.form_selector,
            }
            script = (
                MTCAPTCHA_SCRIPT
                if self.target.form_kind == "mtcaptcha"
                else RECAPTCHA_SCRIPT
            )
            await self.page.add_init_script(
                script=f"{script}({json.dumps(form_config)});"
            )
        await self.page.context.route("**/*", self.guard_request)

    async def guard_request(self, route: Route) -> None:
        """Block callback-triggered votes and duplicate submissions."""
        request = route.request
        same_page_read = (
            self.submit_url == self.source_url
            and request.method in ("GET", "HEAD", "OPTIONS")
        )
        if request.url == self.submit_url and not same_page_read:
            if (
                request.method == "POST"
                and self.submit_permits
                and self.active
            ):
                self.submit_permits -= 1
                await route.continue_()
            else:
                await route.abort()
        elif request.method in ("GET", "HEAD", "OPTIONS") or challenge_request(
            request.url,
            self.source_url,
            mtcaptcha=self.target.form_kind == "mtcaptcha",
            recaptcha=self.target.form_kind == "recaptcha_v2",
        ):
            await route.continue_()
        else:
            await route.abort()

    def allow_submit(self) -> None:
        """Grant the current attempt one exact form POST."""
        if self.inspection or not self.active or self.submission_granted:
            raise CaptchaError(
                "captcha_read_only", "Inspection cannot submit a vote"
            )
        self.submit_permits = 1
        self.submission_granted = True

    def stop(self) -> None:
        """Disable solving and submission while a debug page is retained."""
        self.active = False
        self.submit_permits = 0

    async def renew_rejected_form(self) -> bool:
        """Renew once after a consumed POST, only for a different v2 document.

        The adapter must first establish explicit rejection and a fresh native
        form. This does not grant a POST or spend a provider task.
        """
        if (
            not self.active
            or self.inspection
            or self.form_renewed
            or self.target.form_kind != "recaptcha_v2"
            or not self.submission_granted
            or self.submit_permits
            or False not in self.attempted
            or self.form_document is None
        ):
            return False
        deadline = monotonic() + 10
        raw = await self.read()
        while raw is None and monotonic() < deadline:
            await asyncio.sleep(0.1)
            raw = await self.read()
        try:
            captured = parse_capture(
                raw,
                self.source_url,
                page_challenge=False,
                form_kind="recaptcha_v2",
            )
        except CaptchaError:
            return False
        if captured.document == self.form_document:
            return False
        self.form_renewed = True
        self.attempted.remove(False)
        self.submission_granted = False
        return True

    def _capture_key(self, page_challenge: bool) -> str:
        return (
            self.key + "_form"
            if not page_challenge and self.target.form_kind != "turnstile"
            else self.key
        )

    async def read(self, *, page_challenge: bool = False) -> object:
        """Read bounded parameters without logging tokens or challenge data."""
        return await self.page.evaluate(
            "key => window[key]?.read() ?? null",
            self._capture_key(page_challenge),
        )

    async def solve(
        self,
        solver: CaptchaSolver,
        *,
        proxy_url: str | None,
        page_challenge: bool,
        capture_timeout: float = 10,
    ) -> None:
        """Apply once; stop on rejection or changed documents."""
        if not self.active or (self.inspection and not page_challenge):
            raise CaptchaError(
                "captcha_read_only", "Form solving is disabled in inspection"
            )
        if page_challenge in self.attempted:
            raise CaptchaError(
                "captcha_budget",
                "This challenge was already attempted; no paid retry was made",
            )
        deadline = monotonic() + capture_timeout
        raw = await self.read(page_challenge=page_challenge)
        while raw is None and monotonic() < deadline:
            await asyncio.sleep(0.1)
            raw = await self.read(page_challenge=page_challenge)
        captured = parse_capture(
            raw,
            self.source_url,
            page_challenge=page_challenge,
            form_kind=self.target.form_kind,
        )
        # Reserve before awaiting: a timeout, cancellation or provider error
        # must never cause another createTask in this execution.
        self.attempted.add(page_challenge)
        solution = await solver.solve(captured.challenge, proxy_url=proxy_url)
        if not self.active:
            raise CaptchaError(
                "captcha_stopped", "Browser solving has stopped"
            )
        current = parse_capture(
            await self.read(page_challenge=page_challenge),
            self.source_url,
            page_challenge=page_challenge,
            form_kind=self.target.form_kind,
        )
        if current != captured:
            raise CaptchaError(
                "captcha_stale",
                "The page changed while CAPTCHA was being solved",
            )
        if page_challenge:
            # 2Captcha requires using its returned UA, which may differ from
            # the capture. Keep the same document, callback and fixed route.
            await self.identity.adopt(self.page, solution.user_agent)
            if not self.active:
                raise CaptchaError(
                    "captcha_stopped", "Browser solving has stopped"
                )
            current = parse_capture(
                await self.read(page_challenge=True),
                self.source_url,
                page_challenge=True,
            )
            expected = replace(
                captured,
                challenge=replace(
                    captured.challenge, user_agent=solution.user_agent
                ),
            )
            if current != expected:
                raise CaptchaError(
                    "captcha_stale",
                    "The page changed while adopting CAPTCHA browser identity",
                )
        if not self.active:
            raise CaptchaError(
                "captcha_stopped", "Browser solving has stopped"
            )
        try:
            result = await self.page.evaluate(
                "args => window[args.key]?.apply("
                "args.document, args.id, args.token, args.user_agent) "
                "?? 'stale'",
                {
                    "key": self._capture_key(page_challenge),
                    "document": captured.document,
                    "id": captured.widget,
                    "token": solution.token,
                    "user_agent": current.challenge.user_agent,
                },
            )
        except BrowserError as exc:
            if browser_error_kind(exc) != "navigation_interrupted":
                raise
            # A page-challenge callback may immediately replace the document.
            # The adapter still needs fresh form/outcome evidence afterwards.
            if not page_challenge:
                raise CaptchaError(
                    "captcha_callback", "Form callback interrupted the page"
                ) from None
        else:
            if result != "applied":
                raise CaptchaError(
                    "captcha_callback",
                    "CAPTCHA token destination was unavailable or failed",
                )
        self.applied += 1
        if not page_challenge:
            self.form_document = captured.document
