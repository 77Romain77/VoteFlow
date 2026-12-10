"""Offline provider contract, bounded billing and credential handling."""

import asyncio
import json

import httpx
import pytest
from keyring.errors import KeyringError, PasswordDeleteError

from avr.captcha import credentials
from avr.captcha.base import (
    CaptchaError,
    MtCaptchaChallenge,
    TurnstileChallenge,
)
from avr.captcha.twocaptcha import TwoCaptchaSolver, task_payload
from avr.config.loader import load_settings
from avr.config.models import CaptchaSettings
from avr.domain.errors import CredentialError

CHALLENGE = TurnstileChallenge(
    "https://site.example/vote", "synthetic-key", "vote", "context"
)


@pytest.mark.parametrize(
    "proxy,expected",
    [
        (None, {"type": "TurnstileTaskProxyless"}),
        (
            "http://name:p%40ss@proxy.example:8080",
            {
                "type": "TurnstileTask",
                "proxyType": "http",
                "proxyAddress": "proxy.example",
                "proxyPort": 8080,
                "proxyLogin": "name",
                "proxyPassword": "p@ss",
            },
        ),
        (
            "socks5://proxy.example:1080",
            {
                "type": "TurnstileTask",
                "proxyType": "socks5",
                "proxyAddress": "proxy.example",
                "proxyPort": 1080,
            },
        ),
    ],
)
@pytest.mark.parametrize("mtcaptcha", [False, True])
def test_task_route_mapping(proxy, expected, mtcaptcha):
    if mtcaptcha:
        challenge = MtCaptchaChallenge(
            CHALLENGE.website_url, CHALLENGE.sitekey, "Synthetic Browser/1"
        )
        expected = expected | {
            "type": expected["type"].replace("Turnstile", "MtCaptcha")
        }
    else:
        challenge = CHALLENGE
    task = task_payload(challenge, proxy)
    assert task == {
        "websiteURL": CHALLENGE.website_url,
        "websiteKey": CHALLENGE.sitekey,
        **({} if mtcaptcha else {"action": "vote", "data": "context"}),
        **expected,
    }


@pytest.mark.parametrize(
    "proxy",
    [
        "https://proxy.example:443",
        "http://proxy.example",
        "http://proxy.example:invalid",
        "http://proxy.example:80/path",
        "http://proxy.example:80?secret",
        "socks4://proxy.example:80",
    ],
)
def test_unsupported_route_is_not_silently_replaced(proxy):
    with pytest.raises(CaptchaError, match="requires an HTTP or SOCKS5"):
        task_payload(CHALLENGE, proxy)


class Provider:
    def __init__(self, responses):
        self.responses = iter(responses)
        self.requests = []
        self.sleeps = []
        self.elapsed = 0

    def handle(self, request):
        self.requests.append((str(request.url), json.loads(request.content)))
        response = next(self.responses)
        if isinstance(response, Exception):
            raise response
        if isinstance(response, httpx.Response):
            return response
        return httpx.Response(200, json=response)

    async def sleep(self, seconds):
        self.sleeps.append(seconds)
        self.elapsed += seconds

    def solver(self, **kwargs):
        return TwoCaptchaSolver(
            key_reader=lambda: "synthetic-api-key",
            transport=httpx.MockTransport(self.handle),
            sleep=self.sleep,
            clock=lambda: self.elapsed,
            **kwargs,
        )


async def test_create_once_and_poll_with_minimum_interval():
    provider = Provider(
        [
            {"errorId": 0, "taskId": 42},
            {"errorId": 0, "status": "processing"},
            {
                "errorId": 0,
                "status": "ready",
                "solution": {
                    "token": "synthetic-token",
                    "userAgent": "unused",
                },
            },
        ]
    )
    result = await provider.solver().solve(CHALLENGE, proxy_url=None)
    assert result.token == "synthetic-token"
    assert "synthetic-token" not in repr(result)
    assert "context" not in repr(CHALLENGE)
    assert provider.sleeps == [5, 5]
    assert [url.rsplit("/", 1)[1] for url, _ in provider.requests] == [
        "createTask",
        "getTaskResult",
        "getTaskResult",
    ]
    assert provider.requests[-1][1] == {
        "clientKey": "synthetic-api-key",
        "taskId": 42,
    }


@pytest.mark.parametrize(
    "response",
    [
        httpx.ReadTimeout("sensitive payload"),
        httpx.Response(302, headers={"Location": "https://other.example"}),
        httpx.Response(500, text="sensitive payload"),
        httpx.Response(200, text="sensitive payload"),
        httpx.Response(200, content=b"s" * 32769),
        [],
        {},
        {"errorId": False},
        {"errorId": 0, "taskId": True},
        {"errorId": 0, "taskId": -1},
        {
            "errorId": 1,
            "errorCode": "sensitive payload",
            "errorDescription": "sensitive payload",
        },
        {"errorId": 1, "errorCode": "ERROR_ZERO_BALANCE"},
    ],
)
async def test_creation_errors_never_retry_or_echo_payload(response):
    provider = Provider([response])
    with pytest.raises(CaptchaError) as error:
        await provider.solver().solve(CHALLENGE, proxy_url=None)
    assert "sensitive payload" not in str(error.value)
    assert len(provider.requests) == 1
    assert provider.sleeps == []


@pytest.mark.parametrize(
    "solution",
    [
        None,
        {},
        {"token": ""},
        {"token": "x" * 2049},
        {"token": "contains space"},
        {"token": 17},
    ],
)
async def test_invalid_solution_is_not_used(solution):
    provider = Provider(
        [
            {"errorId": 0, "taskId": 42},
            {"errorId": 0, "status": "ready", "solution": solution},
        ]
    )
    with pytest.raises(CaptchaError, match="invalid solution"):
        await provider.solver().solve(CHALLENGE, proxy_url=None)
    assert len(provider.requests) == 2


async def test_processing_deadline_does_not_create_another_task():
    provider = Provider(
        [{"errorId": 0, "taskId": 42}, {"errorId": 0, "status": "processing"}]
    )
    with pytest.raises(CaptchaError, match="may still be charged"):
        await provider.solver(timeout_seconds=10).solve(
            CHALLENGE, proxy_url=None
        )
    assert len(provider.requests) == 2


async def test_cancellation_propagates_without_retry():
    provider = Provider([{"errorId": 0, "taskId": 42}])

    async def cancel(_):
        raise asyncio.CancelledError

    solver = provider.solver()
    solver.sleep = cancel
    with pytest.raises(asyncio.CancelledError):
        await solver.solve(CHALLENGE, proxy_url=None)
    assert len(provider.requests) == 1


@pytest.mark.parametrize("failure", [None, CredentialError("private detail")])
async def test_missing_key_or_keyring_failure_never_calls_provider(failure):
    def read():
        if failure:
            raise failure
        return None

    solver = TwoCaptchaSolver(key_reader=read)
    with pytest.raises(CaptchaError) as error:
        await solver.solve(CHALLENGE, proxy_url=None)
    assert error.value.code == "captcha_credentials"
    assert "private detail" not in str(error.value)


def test_keyring_roundtrip_and_safe_errors(monkeypatch):
    values = {}
    monkeypatch.setattr(
        "keyring.set_password",
        lambda service, ref, value: values.__setitem__((service, ref), value),
    )
    monkeypatch.setattr(
        "keyring.get_password", lambda service, ref: values.get((service, ref))
    )
    monkeypatch.setattr(
        "keyring.delete_password",
        lambda service, ref: values.pop((service, ref), None),
    )
    credentials.store_key("synthetic-api-key")
    assert credentials.read_key() == "synthetic-api-key"
    credentials.delete_key()
    assert credentials.read_key() is None

    def unavailable(*_):
        raise KeyringError("private detail")

    for name, call in [
        ("get_password", credentials.read_key),
        ("set_password", lambda: credentials.store_key("key")),
        ("delete_password", credentials.delete_key),
    ]:
        with monkeypatch.context() as patch:
            patch.setattr("keyring." + name, unavailable)
            with pytest.raises(CredentialError) as error:
                call()
            assert "private detail" not in str(error.value)


def test_delete_missing_and_failed_key(monkeypatch):
    def absent(*_):
        raise PasswordDeleteError("private detail")

    monkeypatch.setattr("keyring.delete_password", absent)
    monkeypatch.setattr("keyring.get_password", lambda *_: None)
    credentials.delete_key()
    monkeypatch.setattr("keyring.get_password", lambda *_: "still-present")
    with pytest.raises(CredentialError, match="Could not delete"):
        credentials.delete_key()


@pytest.mark.parametrize("value", ["", " ", "key with spaces", "x" * 513])
def test_invalid_key_rejected_before_keyring(value):
    with pytest.raises(CredentialError):
        credentials.store_key(value)


def test_nested_settings_and_no_credential_field(tmp_path, monkeypatch):
    path = tmp_path / "config.toml"
    path.write_text('[captcha]\nprovider="2captcha"\ntimeout_seconds=120\n')
    monkeypatch.setenv("AVR_CAPTCHA__POLL_INTERVAL_SECONDS", "7")
    settings = load_settings(path).captcha
    assert settings.provider == "2captcha"
    assert settings.timeout_seconds == 120
    assert settings.poll_interval_seconds == 7
    with pytest.raises(ValueError):
        CaptchaSettings.model_validate({"api_key": "not-allowed"})
    assert CaptchaSettings().provider is None


async def test_browser_parameters_and_returned_identity_roundtrip():
    challenge = TurnstileChallenge(
        "https://example.test/page",
        "synthetic-sitekey",
        "managed",
        "synthetic-data",
        "synthetic-pagedata",
        "Synthetic Browser/1",
    )
    provider = Provider(
        [
            {"errorId": 0, "taskId": 42},
            {
                "errorId": 0,
                "status": "ready",
                "solution": {
                    "token": "synthetic-token",
                    "userAgent": "Synthetic Browser/1",
                },
            },
        ]
    )
    result = await provider.solver().solve(challenge, proxy_url=None)
    task = provider.requests[0][1]["task"]
    assert task["pagedata"] == "synthetic-pagedata"
    assert task["userAgent"] == result.user_agent == "Synthetic Browser/1"
    assert "synthetic-pagedata" not in repr(challenge)
    assert "Synthetic Browser/1" not in repr(result)


@pytest.mark.parametrize("identity", ["", 1, "x\nheader", "x" * 1025])
async def test_invalid_provider_identity_is_sanitized(identity):
    provider = Provider(
        [
            {"errorId": 0, "taskId": 42},
            {
                "errorId": 0,
                "status": "ready",
                "solution": {
                    "token": "synthetic-token",
                    "userAgent": identity,
                },
            },
        ]
    )
    with pytest.raises(CaptchaError) as error:
        await provider.solver().solve(CHALLENGE, proxy_url=None)
    assert error.value.code == "captcha_protocol"
    assert "header" not in str(error.value)
