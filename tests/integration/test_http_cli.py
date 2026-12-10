"""CLI opt-in and local-only credential setup."""

import json

import pytest
from typer.testing import CliRunner

from avr.adapters.sites.top_games_http import TopGamesHttpAdapter
from avr.captcha.twocaptcha import TwoCaptchaSolver
from avr.cli.app import app, build_engine, build_inspection_service
from avr.logging import configure_logging
from tests.adapters.test_top_games_http import PAGE, Site


@pytest.fixture
def runner(tmp_path, monkeypatch):
    monkeypatch.setenv("AVR_CONFIG", str(tmp_path / "config.toml"))
    monkeypatch.setenv("AVR_DATABASE_PATH", str(tmp_path / "state.sqlite"))
    runner = CliRunner()
    assert runner.invoke(app, ["init"]).exit_code == 0
    return runner


def test_provider_never_enabled_in_default_engine(session, monkeypatch):
    monkeypatch.setenv("AVR_CAPTCHA__PROVIDER", "2captcha")
    normal = build_engine(session)
    assert normal.captcha is None
    assert normal.browser is not None
    selected = build_engine(session, http_mode=True)
    assert isinstance(selected.captcha, TwoCaptchaSolver)
    assert isinstance(
        selected.registry.get("top-games-net"), TopGamesHttpAdapter
    )
    assert selected.browser is None
    assert build_inspection_service(session, http_mode=True).browser is None


def test_inspect_http_does_not_require_key_or_alter_vote_history(
    runner, monkeypatch
):
    import avr.cli.app as cli

    site = Site()
    monkeypatch.setattr(cli, "HttpxTransport", lambda *_: site)

    def unexpected(*_, **__):
        raise AssertionError("Inspection must not access paid provider")

    monkeypatch.setattr("keyring.get_password", unexpected)
    monkeypatch.setattr(cli, "TwoCaptchaSolver", unexpected)
    added = runner.invoke(
        app, ["--json", "projects", "add", PAGE, "--nickname", "Player"]
    )
    assert added.exit_code == 0, added.output
    identifier = json.loads(added.stdout)["id"]
    inspected = runner.invoke(app, ["--json", "inspect", identifier, "--http"])
    assert inspected.exit_code == 0, inspected.exception
    assert json.loads(inspected.stdout)["status"] == "completed"
    for command in ("history", "executions"):
        result = runner.invoke(app, ["--json", command, identifier])
        assert json.loads(result.stdout) == []


def test_unsupported_project_is_rejected_before_execution(runner):
    added = runner.invoke(
        app,
        [
            "--json",
            "projects",
            "add",
            "https://serveur-minecraft.com/123",
            "--nickname",
            "Player",
        ],
    )
    identifier = json.loads(added.stdout)["id"]
    for command in ("inspect", "vote"):
        result = runner.invoke(app, ["--json", command, identifier, "--http"])
        assert result.exit_code == 2
        assert "only top-serveurs.net" in result.output
    assert (
        json.loads(
            runner.invoke(app, ["--json", "executions", identifier]).stdout
        )
        == []
    )


@pytest.mark.parametrize("command", ["inspect", "vote"])
def test_http_rejects_browser_observation_option(runner, command):
    result = runner.invoke(
        app, [command, "example", "--http", "--keep-browser-open"]
    )
    assert result.exit_code == 2
    assert "cannot be combined" in result.output


def test_key_prompt_status_delete_never_echo_secret(runner, monkeypatch):
    values = {}
    monkeypatch.setattr(
        "keyring.set_password",
        lambda service, ref, value: values.__setitem__(ref, value),
    )
    monkeypatch.setattr(
        "keyring.get_password", lambda service, ref: values.get(ref)
    )
    monkeypatch.setattr(
        "keyring.delete_password", lambda service, ref: values.pop(ref, None)
    )
    result = runner.invoke(
        app, ["--json", "captcha", "set-key"], input="synthetic-secret\n"
    )
    assert result.exit_code == 0
    assert "synthetic-secret" not in result.output
    assert (
        json.loads(runner.invoke(app, ["--json", "captcha", "status"]).stdout)[
            "configured"
        ]
        is True
    )
    deleted = runner.invoke(app, ["--json", "captcha", "delete-key"])
    assert deleted.exit_code == 0
    assert not values


def test_debug_logging_does_not_enable_http_header_logging():
    import logging

    configure_logging("DEBUG")
    for name in ("httpx", "httpcore"):
        assert not logging.getLogger(name).isEnabledFor(logging.DEBUG)
