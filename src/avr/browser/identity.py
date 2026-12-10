"""Browser-derived defaults and provider identity in isolated sessions."""

import re
from dataclasses import dataclass, field
from typing import TypeGuard

from playwright.async_api import Browser, CDPSession, Page

from avr.browser.errors import BrowserError
from avr.captcha.base import CaptchaError


def valid_user_agent(value: object) -> TypeGuard[str]:
    """Accept a bounded, nonempty ASCII HTTP User-Agent."""
    return (
        isinstance(value, str)
        and bool(value.strip())
        and len(value) <= 1024
        and all(32 <= ord(char) < 127 for char in value)
    )


async def headless_user_agent(browser: Browser) -> str | None:
    """Normalize only the running browser's HeadlessChrome product token.

    Read local browser metadata before creating a page or making requests.
    Preserve platform/version and leave ordinary User-Agents untouched.
    """
    connection = await browser.new_browser_cdp_session()
    try:
        version = await connection.send("Browser.getVersion")
    finally:
        await connection.detach()
    agent = version.get("userAgent")
    if not valid_user_agent(agent):
        raise BrowserError("The browser reported an invalid identity")
    if "HeadlessChrome" not in agent:
        return None
    normalized, count = re.subn(
        r"(?<!\S)HeadlessChrome/(?=\d+(?:\.\d+){3}(?:\s|$))",
        "Chrome/",
        agent,
    )
    if count != 1 or "HeadlessChrome" in normalized:
        raise BrowserError("The browser reported an unsupported identity")
    return normalized


@dataclass
class BrowserIdentity:
    """Retain a verified identity for the lifetime of a project session."""

    user_agent: str | None = field(default=None, repr=False)
    _cdp: CDPSession | None = field(default=None, init=False, repr=False)

    async def adopt(self, page: Page, user_agent: str | None) -> None:
        """Apply the provider's page-challenge identity before its callback."""
        if not valid_user_agent(user_agent):
            raise CaptchaError(
                "captcha_user_agent",
                "Page-challenge solution has no valid browser identity",
            )
        try:
            current = await page.evaluate("() => navigator.userAgent")
            if current != user_agent:
                self._cdp = await page.context.new_cdp_session(page)
                # Chromium changes both navigator.userAgent and network UA.
                # Do not invent client hints the provider did not send.
                await self._cdp.send(
                    "Emulation.setUserAgentOverride", {"userAgent": user_agent}
                )
                current = await page.evaluate("() => navigator.userAgent")
            if current != user_agent:
                raise CaptchaError(
                    "captcha_user_agent",
                    "Could not verify the page-challenge browser identity",
                )
        except BrowserError:
            raise CaptchaError(
                "captcha_user_agent",
                "Could not apply the page-challenge browser identity; "
                "no retry was made",
            ) from None
        self.user_agent = user_agent
