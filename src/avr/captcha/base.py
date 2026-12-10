"""Provider-neutral contracts for browser CAPTCHA tasks."""

from dataclasses import dataclass, field
from typing import Protocol

from avr.domain.errors import AvrError


class CaptchaError(AvrError):
    """A sanitized provider failure that must not trigger automatic retries."""

    def __init__(self, code: str, message: str) -> None:
        super().__init__(message)
        self.code = code


@dataclass(frozen=True, slots=True)
class TurnstileChallenge:
    """Widget parameters scoped to one page and one provider task."""

    website_url: str
    sitekey: str
    action: str | None = None
    data: str | None = field(default=None, repr=False)
    pagedata: str | None = field(default=None, repr=False)
    user_agent: str | None = field(default=None, repr=False)


@dataclass(frozen=True, slots=True)
class MtCaptchaChallenge:
    """MTCaptcha parameters and the browser identity used for freshness."""

    website_url: str
    sitekey: str
    user_agent: str | None = field(default=None, repr=False)


@dataclass(frozen=True, slots=True)
class RecaptchaV2Challenge:
    """Standard checkbox reCAPTCHA v2 parameters for one native form."""

    website_url: str
    sitekey: str
    user_agent: str | None = field(default=None, repr=False)


type CaptchaChallenge = (
    TurnstileChallenge | MtCaptchaChallenge | RecaptchaV2Challenge
)


@dataclass(frozen=True, slots=True)
class CaptchaSolution:
    """Single-use solution retained only for the current execution."""

    token: str = field(repr=False)
    user_agent: str | None = field(default=None, repr=False)


class CaptchaSolver(Protocol):
    """Boundary for one explicitly requested, potentially billable task."""

    async def solve(
        self, challenge: CaptchaChallenge, *, proxy_url: str | None
    ) -> CaptchaSolution:
        """Create at most one task and poll it within a bounded deadline."""
        ...
