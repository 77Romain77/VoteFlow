"""Explicit billing opt-in and unchanged default/scheduler composition."""

import json
from pathlib import Path

import pytest
from rich.text import Text
from typer.testing import CliRunner

from avr.captcha.twocaptcha import TwoCaptchaSolver
from avr.cli.app import app, build_engine, build_inspection_service

PAGE = "https://top-serveurs.net/minecraft/vote/example"


@pytest.fixture
def runner(tmp_path, monkeypatch):
    monkeypatch.setenv("AVR_CONFIG", str(tmp_path / "config.toml"))
    monkeypatch.setenv("AVR_DATABASE_PATH", str(tmp_path / "state.sqlite"))
    value = CliRunner()
    assert value.invoke(app, ["init"]).exit_code == 0
    return value


def test_solver_is_command_scoped(session, monkeypatch):
    monkeypatch.setenv("AVR_CAPTCHA__PROVIDER", "2captcha")
    normal = build_engine(session)
    assert normal.captcha is None and not normal.browser.captcha_enabled
    assert build_inspection_service(session).captcha is None
    selected = build_engine(session, solve_captcha=True)
    assert isinstance(selected.captcha, TwoCaptchaSolver)
    assert selected.browser.captcha_enabled
    scoped = selected.browser.for_project(Path("unused"), "example", None)
    assert scoped.captcha_enabled
    inspection = build_inspection_service(session, solve_captcha=True)
    assert isinstance(inspection.captcha, TwoCaptchaSolver)
    assert inspection.browser.captcha_enabled
    assert not normal.retry_csrf and not selected.retry_csrf
    assert build_engine(
        session, solve_captcha=True, retry_csrf=True
    ).retry_csrf


@pytest.mark.parametrize("args", [["vote", "missing"], ["run", "--once"]])
def test_csrf_retry_requires_paid_opt_in(runner, args):
    result = runner.invoke(app, [*args, "--retry-csrf"])
    assert result.exit_code == 2
    output = Text.from_ansi(result.output).plain
    assert "--retry-csrf requires --solve-captcha" in output


@pytest.mark.parametrize(
    "command,budget,expected,posts",
    [
        ("vote", None, "success", 2),
        ("run", 1, "manual_action_required", 1),
        ("run", 2, "success", 2),
    ],
)
def test_csrf_retry_cli_preserves_budget_and_single_execution(
    runner, monkeypatch, command, budget, expected, posts
):
    import avr.cli.app as cli
    from avr.adapters.sites.priority import PRIORITY_ADAPTERS
    from tests.adapters.test_csrf_recovery import RecoveringBrowser
    from tests.unit.test_browser_captcha import Solver

    browser, solver = RecoveringBrowser(PRIORITY_ADAPTERS[2]), Solver()
    monkeypatch.setenv("AVR_CAPTCHA__PROVIDER", "2captcha")
    monkeypatch.setattr(cli, "PlaywrightTransport", lambda **_: browser)
    monkeypatch.setattr(cli, "TwoCaptchaSolver", lambda **_: solver)
    added = runner.invoke(
        app, ["--json", "projects", "add", browser.url, "--nickname", "Player"]
    )
    identifier = json.loads(added.stdout)["id"]
    args = ["--json", command]
    args += (
        [identifier]
        if command == "vote"
        else [
            "--once",
            "--project",
            identifier,
            "--max-captcha-tasks",
            str(budget),
        ]
    )
    result = runner.invoke(app, [*args, "--solve-captcha", "--retry-csrf"])
    value = json.loads(result.stdout)
    if command == "run":
        value = value[0]
    assert value["status"] == expected, result.exception
    assert browser.clicks == len(solver.calls) == posts
    history = json.loads(
        runner.invoke(app, ["--json", "history", identifier]).stdout
    )
    executions = json.loads(
        runner.invoke(app, ["--json", "executions", identifier]).stdout
    )
    assert len(history) == len(executions) == 1
    assert executions[0]["state"] == "completed"
    if expected == "success":
        again = runner.invoke(app, ["--json", "vote", identifier])
        assert json.loads(again.stdout)["status"] == "not_due"
        assert browser.clicks == posts


@pytest.mark.parametrize("command", ["inspect", "vote"])
def test_mutually_exclusive_modes(runner, command):
    result = runner.invoke(
        app, [command, "example", "--http", "--solve-captcha"]
    )
    assert result.exit_code == 2
    assert "cannot be combined" in result.output


@pytest.mark.parametrize("command", ["inspect", "vote"])
@pytest.mark.parametrize(
    "url",
    [
        "https://serveur-minecraft-vote.fr/serveur/123/voter",
        "https://top-games.net/minecraft/example",
    ],
)
def test_other_sites_are_rejected_before_execution(runner, command, url):
    added = runner.invoke(
        app, ["--json", "projects", "add", url, "--nickname", "Player"]
    )
    identifier = json.loads(added.stdout)["id"]
    result = runner.invoke(app, [command, identifier, "--solve-captcha"])
    assert result.exit_code == 2 and "currently supports" in result.output
    assert (
        json.loads(
            runner.invoke(app, ["--json", "executions", identifier]).stdout
        )
        == []
    )


@pytest.mark.parametrize(
    "url",
    [
        PAGE,
        "https://serveur-prive.net/minecraft/example/vote",
        "https://serveur-minecraft.com/123",
    ],
)
def test_provider_configuration_required(runner, monkeypatch, url):
    monkeypatch.delenv("AVR_CAPTCHA__PROVIDER", raising=False)
    added = runner.invoke(
        app, ["--json", "projects", "add", url, "--nickname", "Player"]
    )
    identifier = json.loads(added.stdout)["id"]
    result = runner.invoke(app, ["inspect", identifier, "--solve-captcha"])
    assert (
        result.exit_code == 2
        and "AVR_CAPTCHA__PROVIDER=2captcha" in result.output
    )


@pytest.mark.parametrize("index", [1, 2])
def test_provider_opt_in_and_persisted_cooldown(runner, monkeypatch, index):
    import avr.cli.app as cli
    from avr.adapters.sites.priority import PRIORITY_ADAPTERS
    from tests.adapters.test_serveur_minecraft_browser_captcha import (
        Browser as MinecraftBrowser,
    )
    from tests.adapters.test_serveur_prive_browser_captcha import (
        Browser as PriveBrowser,
    )

    browser = (PriveBrowser if index == 1 else MinecraftBrowser)(
        PRIORITY_ADAPTERS[index]
    )
    monkeypatch.setenv("AVR_CAPTCHA__PROVIDER", "2captcha")
    monkeypatch.setattr(cli, "PlaywrightTransport", lambda **_: browser)
    monkeypatch.setattr(cli, "TwoCaptchaSolver", lambda **_: object())
    added = runner.invoke(
        app,
        [
            "--json",
            "projects",
            "add",
            browser.url,
            "--nickname",
            "Player",
        ],
    )
    identifier = json.loads(added.stdout)["id"]
    inspected = runner.invoke(
        app,
        [
            "--json",
            "inspect",
            identifier,
            "--solve-captcha",
        ],
    )
    assert inspected.exit_code == 0, inspected.exception
    assert json.loads(inspected.stdout)["status"] == "completed"
    assert browser.events == ["inspect"]
    for expected in ("success", "not_due"):
        voted = runner.invoke(
            app,
            [
                "--json",
                "vote",
                identifier,
                "--solve-captcha",
            ],
        )
        assert voted.exit_code == 0, voted.exception
        assert json.loads(voted.stdout)["status"] == expected
    assert browser.events == ["inspect", "vote", "solve"]
    assert browser.clicks == 1
    history = runner.invoke(app, ["--json", "history", identifier])
    assert [row["Status"] for row in json.loads(history.stdout)] == ["success"]
    executions = runner.invoke(app, ["--json", "executions", identifier])
    assert [row["state"] for row in json.loads(executions.stdout)] == [
        "completed"
    ]


def test_paid_inspection_preserves_project_history_and_journal(
    runner, monkeypatch
):
    import avr.cli.app as cli
    from avr.adapters.sites.priority import PRIORITY_ADAPTERS
    from tests.adapters.test_top_browser_captcha import Browser

    class InspectionBrowser(Browser):
        async def solve_captcha(self, solver, *, proxy_url, page_challenge):
            assert page_challenge is True and proxy_url is None
            self.solves.append(page_challenge)
            self.phase = "widget"

    browser = InspectionBrowser(PRIORITY_ADAPTERS[0])
    monkeypatch.setenv("AVR_CAPTCHA__PROVIDER", "2captcha")
    monkeypatch.setattr(cli, "PlaywrightTransport", lambda **_: browser)
    monkeypatch.setattr(cli, "TwoCaptchaSolver", lambda **_: object())
    added = runner.invoke(
        app, ["--json", "projects", "add", PAGE, "--nickname", "Player"]
    )
    identifier = json.loads(added.stdout)["id"]
    before = runner.invoke(
        app, ["--json", "projects", "show", identifier]
    ).stdout
    inspected = runner.invoke(
        app, ["--json", "inspect", identifier, "--solve-captcha"]
    )
    assert inspected.exit_code == 0, inspected.exception
    assert json.loads(inspected.stdout)["status"] == "completed"
    assert (
        browser.solves == [True] and not browser.clicks and not browser.fills
    )
    assert (
        runner.invoke(app, ["--json", "projects", "show", identifier]).stdout
        == before
    )
    for command in ("history", "executions"):
        assert (
            json.loads(
                runner.invoke(app, ["--json", command, identifier]).stdout
            )
            == []
        )


def test_minecraft_scheduler_uses_shared_budget_and_saved_cooldown(
    runner, monkeypatch
):
    import avr.cli.app as cli
    from avr.adapters.sites.priority import PRIORITY_ADAPTERS
    from avr.captcha.base import RecaptchaV2Challenge
    from tests.adapters.test_serveur_minecraft_browser_captcha import Browser
    from tests.unit.test_captcha_budget import Solver

    class PaidBrowser(Browser):
        async def solve_captcha(self, solver, *, proxy_url, page_challenge):
            await solver.solve(
                RecaptchaV2Challenge(self.url, "fixture-key"),
                proxy_url=proxy_url,
            )
            await super().solve_captcha(
                solver, proxy_url=proxy_url, page_challenge=page_challenge
            )

    browser, provider = PaidBrowser(PRIORITY_ADAPTERS[2]), Solver()
    monkeypatch.setenv("AVR_CAPTCHA__PROVIDER", "2captcha")
    monkeypatch.setattr(cli, "PlaywrightTransport", lambda **_: browser)
    monkeypatch.setattr(cli, "TwoCaptchaSolver", lambda **_: provider)
    added = runner.invoke(
        app, ["--json", "projects", "add", browser.url, "--nickname", "Player"]
    )
    identifier = json.loads(added.stdout)["id"]
    args = [
        "--json",
        "run",
        "--once",
        "--project",
        identifier,
        "--solve-captcha",
        "--max-captcha-tasks",
        "1",
    ]
    first = runner.invoke(app, args)
    assert first.exit_code == 0, first.exception
    assert [r["status"] for r in json.loads(first.stdout)] == ["success"]
    assert "CAPTCHA task attempts: 1/1" in first.stderr
    assert len(provider.calls) == 1
    assert isinstance(provider.calls[0][0], RecaptchaV2Challenge)
    second = runner.invoke(app, args)
    assert second.exit_code == 0 and json.loads(second.stdout) == []
    assert "CAPTCHA task attempts: 0/1" in second.stderr
    assert len(provider.calls) == browser.clicks == 1
    history = runner.invoke(app, ["--json", "history", identifier])
    assert [r["Status"] for r in json.loads(history.stdout)] == ["success"]
