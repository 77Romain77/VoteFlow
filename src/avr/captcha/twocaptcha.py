"""Bounded 2Captcha API v2 client for supported browser verification."""

import asyncio
import json
from collections.abc import Awaitable, Callable
from time import monotonic
from urllib.parse import unquote, urlsplit

import httpx

from avr.captcha.base import (
    CaptchaChallenge,
    CaptchaError,
    CaptchaSolution,
    RecaptchaV2Challenge,
    TurnstileChallenge,
)
from avr.captcha.credentials import read_key
from avr.domain.errors import CredentialError

ENDPOINT = "https://api.2captcha.com/"


def task_payload(
    challenge: CaptchaChallenge, proxy_url: str | None
) -> dict[str, object]:
    """Map the selected route without downgrading unsupported proxy types."""
    kind = (
        "TurnstileTask"
        if isinstance(challenge, TurnstileChallenge)
        else "RecaptchaV2Task"
        if isinstance(challenge, RecaptchaV2Challenge)
        else "MtCaptchaTask"
    )
    task: dict[str, object] = {
        "type": kind + "Proxyless",
        "websiteURL": challenge.website_url,
        "websiteKey": challenge.sitekey,
    }
    if isinstance(challenge, TurnstileChallenge):
        if challenge.action is not None:
            task["action"] = challenge.action
        if challenge.data is not None:
            task["data"] = challenge.data
        if challenge.pagedata is not None:
            task["pagedata"] = challenge.pagedata
        if challenge.user_agent is not None:
            task["userAgent"] = challenge.user_agent
    elif isinstance(challenge, RecaptchaV2Challenge):
        task["isInvisible"] = False
        if challenge.user_agent is not None:
            task["userAgent"] = challenge.user_agent
    if proxy_url is None:
        return task
    try:
        proxy = urlsplit(proxy_url)
        port = proxy.port
        if (
            proxy.scheme not in ("http", "socks5")
            or not proxy.hostname
            or port is None
            or proxy.path not in ("", "/")
            or proxy.query
            or proxy.fragment
        ):
            raise ValueError
    except ValueError:
        raise CaptchaError(
            "captcha_proxy_unsupported",
            "2Captcha requires an HTTP or SOCKS5 proxy with a port",
        ) from None
    task.update(
        type=kind,
        proxyType=proxy.scheme,
        proxyAddress=proxy.hostname,
        proxyPort=port,
    )
    if proxy.username is not None:
        task["proxyLogin"] = unquote(proxy.username)
    if proxy.password is not None:
        task["proxyPassword"] = unquote(proxy.password)
    return task


class TwoCaptchaSolver:
    """Create one task; never retry ambiguous creation or expose responses."""

    def __init__(
        self,
        *,
        timeout_seconds: float = 180,
        poll_interval_seconds: float = 5,
        key_reader: Callable[[], str | None] = read_key,
        transport: httpx.AsyncBaseTransport | None = None,
        sleep: Callable[[float], Awaitable[None]] = asyncio.sleep,
        clock: Callable[[], float] = monotonic,
    ) -> None:
        if not 10 <= timeout_seconds <= 240 or poll_interval_seconds < 5:
            raise ValueError("Invalid CAPTCHA deadline or polling interval")
        self.timeout_seconds = timeout_seconds
        self.poll_interval_seconds = poll_interval_seconds
        self.key_reader = key_reader
        self.transport = transport
        self.sleep = sleep
        self.clock = clock

    async def solve(
        self, challenge: CaptchaChallenge, *, proxy_url: str | None
    ) -> CaptchaSolution:
        """Submit at most one billable task, using a fixed target proxy."""
        task = task_payload(challenge, proxy_url)
        try:
            key = self.key_reader()
        except CredentialError:
            raise CaptchaError(
                "captcha_credentials",
                "Could not read the CAPTCHA keyring entry",
            ) from None
        if not key:
            raise CaptchaError(
                "captcha_credentials",
                "Set the provider key with auto-vote captcha set-key",
            )
        deadline = self.clock() + self.timeout_seconds
        # Provider control traffic is separate from the project's fixed route.
        async with httpx.AsyncClient(
            timeout=20,
            trust_env=False,
            follow_redirects=False,
            transport=self.transport,
        ) as client:
            try:
                async with asyncio.timeout(self.timeout_seconds):
                    created = await self._request(
                        client, "createTask", {"clientKey": key, "task": task}
                    )
                    task_id = created.get("taskId")
                    if type(task_id) is not int or task_id <= 0:
                        raise CaptchaError(
                            "captcha_protocol",
                            "Provider returned no valid task ID",
                        )
                    while True:
                        if (
                            self.clock() + self.poll_interval_seconds
                            >= deadline
                        ):
                            raise TimeoutError
                        await self.sleep(self.poll_interval_seconds)
                        result = await self._request(
                            client,
                            "getTaskResult",
                            {"clientKey": key, "taskId": task_id},
                        )
                        if result.get("status") == "processing":
                            continue
                        solution = result.get("solution")
                        if result.get("status") == "ready" and isinstance(
                            solution, dict
                        ):
                            token = solution.get("token")
                            recaptcha = isinstance(
                                challenge, RecaptchaV2Challenge
                            )
                            if recaptcha and "gRecaptchaResponse" in solution:
                                response_token = solution["gRecaptchaResponse"]
                                if (
                                    token is not None
                                    and token != response_token
                                ):
                                    raise CaptchaError(
                                        "captcha_protocol",
                                        "Provider returned conflicting tokens",
                                    )
                                token = response_token
                            if (
                                isinstance(token, str)
                                and 0
                                < len(token)
                                <= (8192 if recaptcha else 2048)
                                and not any(c.isspace() for c in token)
                            ):
                                user_agent = solution.get("userAgent")
                                if user_agent is not None and (
                                    not isinstance(user_agent, str)
                                    or not 1 <= len(user_agent) <= 1024
                                    or any(ord(c) < 32 for c in user_agent)
                                ):
                                    raise CaptchaError(
                                        "captcha_protocol",
                                        "Provider returned an invalid "
                                        "browser identity",
                                    )
                                return CaptchaSolution(token, user_agent)
                        raise CaptchaError(
                            "captcha_protocol",
                            "Provider returned an invalid solution",
                        )
            except TimeoutError:
                raise CaptchaError(
                    "captcha_timeout",
                    (
                        "CAPTCHA deadline reached; a submitted task may still "
                        "be charged. "
                        "No retry was made"
                    ),
                ) from None

    @staticmethod
    async def _request(
        client: httpx.AsyncClient, method: str, payload: dict[str, object]
    ) -> dict[str, object]:
        try:
            async with client.stream(
                "POST", ENDPOINT + method, json=payload
            ) as response:
                if response.status_code != 200:
                    raise CaptchaError(
                        "captcha_http",
                        "Provider request failed; no retry was made",
                    )
                body = bytearray()
                async for chunk in response.aiter_bytes():
                    body.extend(chunk)
                    if len(body) > 32_768:
                        raise CaptchaError(
                            "captcha_protocol",
                            "Provider response exceeded its size limit",
                        )
            result = json.loads(body)
        except httpx.HTTPError:
            raise CaptchaError(
                "captcha_network",
                (
                    "Provider connection failed; task creation may have "
                    "been charged. "
                    "No retry was made"
                ),
            ) from None
        except ValueError:
            raise CaptchaError(
                "captcha_protocol", "Provider returned invalid JSON"
            ) from None
        if (
            not isinstance(result, dict)
            or type(result.get("errorId")) is not int
        ):
            raise CaptchaError(
                "captcha_protocol", "Provider returned an invalid response"
            )
        if result["errorId"] != 0:
            # Never retain untrusted descriptions, task IDs or error codes.
            messages = {
                "ERROR_KEY_DOES_NOT_EXIST": "Provider rejected the API key",
                "ERROR_ZERO_BALANCE": "Provider balance is insufficient",
                "ERROR_CAPTCHA_UNSOLVABLE": "Provider could not solve CAPTCHA",
                "ERROR_BAD_PROXY": "Provider could not use the selected proxy",
                "ERROR_IP_NOT_ALLOWED": "Provider rejected this API client IP",
            }
            code = result.get("errorCode")
            message = (
                messages.get(code, "Provider rejected the task")
                if isinstance(code, str)
                else "Provider rejected the task"
            )
            raise CaptchaError("captcha_rejected", message)
        return result
