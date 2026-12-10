"""Paid scheduler opt-in, fixed scope, cooldowns and hard limits."""

import json

import pytest
from typer.testing import CliRunner

import avr.cli.app as cli
from avr.adapters.sites.priority import PriorityAdapter
from avr.captcha.base import CaptchaError, MtCaptchaChallenge
from avr.domain.enums import VoteStatus
from avr.domain.models import ParsedProject
from avr.domain.results import VoteResult
from tests.unit.test_captcha_budget import Solver


@pytest.fixture
def runner(tmp_path, monkeypatch):
    monkeypatch.setenv("AVR_CONFIG", str(tmp_path / "config.toml"))
    monkeypatch.setenv("AVR_DATABASE_PATH", str(tmp_path / "state.sqlite"))
    monkeypatch.setenv("AVR_CAPTCHA__PROVIDER", "2captcha")
    value = CliRunner()
    assert value.invoke(cli.app, ["init"]).exit_code == 0
    return value


def add(runner, name, priority=100, *, unsupported=False):
    url = (
        "https://serveur-minecraft-vote.fr/serveur/123/voter"
        if unsupported
        else f"https://serveur-prive.net/minecraft/{name}/vote"
    )
    result = runner.invoke(
        cli.app,
        [
            "--json",
            "projects",
            "add",
            url,
            "--nickname",
            "Player",
            "--priority",
            str(priority),
        ],
    )
    assert result.exit_code == 0, result.exception
    return json.loads(result.stdout)["id"]


def report(runner, command, identifier):
    result = runner.invoke(cli.app, ["--json", command, identifier])
    assert result.exit_code == 0, result.exception
    return json.loads(result.stdout)


@pytest.fixture
def provider(monkeypatch):
    value = Solver()
    monkeypatch.setattr(cli, "TwoCaptchaSolver", lambda **_: value)

    async def vote(self, context):
        if context.captcha is not None:
            try:
                for _ in range(
                    2 if "two-tasks" in context.project.source_url else 1
                ):
                    await context.captcha.solve(
                        MtCaptchaChallenge(
                            context.project.source_url, "fixture-key"
                        ),
                        proxy_url=context.proxy_url,
                    )
            except CaptchaError as exc:
                return VoteResult(
                    VoteStatus.MANUAL_ACTION_REQUIRED,
                    str(exc),
                    context.now,
                    error_code=exc.code,
                )
        return VoteResult(
            VoteStatus.SUCCESS, "Synthetic site confirmation", context.now
        )

    monkeypatch.setattr(PriorityAdapter, "vote", vote)
    return value


@pytest.mark.parametrize(
    "args",
    [
        ["--solve-captcha"],
        ["--max-captcha-tasks", "1"],
        ["--solve-captcha", "--max-captcha-tasks", "0"],
    ],
)
def test_budget_flags_are_required_together(runner, args):
    result = runner.invoke(cli.app, ["run", "--once", *args])
    assert result.exit_code == 2


@pytest.mark.parametrize("missing_provider", [True, False])
def test_preflight_stops_before_execution(
    runner, monkeypatch, missing_provider
):
    identifier = add(runner, "first", unsupported=not missing_provider)
    if missing_provider:
        monkeypatch.delenv("AVR_CAPTCHA__PROVIDER")
    result = runner.invoke(
        cli.app,
        [
            "run",
            "--once",
            "--solve-captcha",
            "--max-captcha-tasks",
            "1",
        ],
    )
    assert result.exit_code == 2
    assert not report(runner, "executions", identifier)
    assert not report(runner, "history", identifier)


@pytest.mark.parametrize("once", [True, False])
def test_budget_stops_before_next_project_and_keeps_cooldown(
    runner, provider, once
):
    first, second = add(runner, "first", 10), add(runner, "second", 20)
    add(runner, "unselected", unsupported=True)
    args = [
        "--json",
        "run",
        "--solve-captcha",
        "--max-captcha-tasks",
        "1",
        "--project",
        first,
        "--project",
        second,
        "--project",
        first,
    ]
    if once:
        args.append("--once")
    result = runner.invoke(cli.app, args)
    assert result.exit_code == 0, result.exception
    assert "Budget exhausted; scheduler stopped" in result.stderr
    assert len(provider.calls) == 1
    assert len(report(runner, "history", first)) == 1
    assert not report(runner, "executions", second)
    assert not report(runner, "history", second)
    repeated = runner.invoke(
        cli.app,
        [
            "--json",
            "run",
            "--once",
            "--solve-captcha",
            "--max-captcha-tasks",
            "1",
            "--project",
            first,
        ],
    )
    assert repeated.exit_code == 0, repeated.exception
    assert json.loads(repeated.stdout) == []
    assert "0/1" in repeated.stderr and len(provider.calls) == 1


def test_budget_can_stop_mid_execution_without_paid_retry(runner, provider):
    first, second = add(runner, "two-tasks", 10), add(runner, "second", 20)
    result = runner.invoke(
        cli.app,
        [
            "--json",
            "run",
            "--once",
            "--solve-captcha",
            "--max-captcha-tasks",
            "1",
        ],
    )
    assert result.exit_code == 0, result.exception
    assert json.loads(result.stdout)[0]["error_code"] == "captcha_budget"
    assert len(provider.calls) == 1
    assert (
        report(runner, "history", first)[0]["Status"]
        == "manual_action_required"
    )
    assert not report(runner, "executions", second)
    repeated = runner.invoke(
        cli.app,
        [
            "--json",
            "run",
            "--once",
            "--solve-captcha",
            "--max-captcha-tasks",
            "2",
            "--project",
            first,
        ],
    )
    assert repeated.exit_code == 0, repeated.exception
    assert json.loads(repeated.stdout) == [] and len(provider.calls) == 1


def test_configured_provider_does_not_enable_default_scheduler(
    runner, provider
):
    first = add(runner, "first")
    result = runner.invoke(
        cli.app, ["--json", "run", "--once", "--project", first]
    )
    assert result.exit_code == 0, result.exception
    assert json.loads(result.stdout)[0]["status"] == "success"
    assert not provider.calls


def test_paid_scope_is_frozen_at_startup(runner, provider, monkeypatch):
    first = add(runner, "first")
    original = cli.Scheduler
    added = []

    class ObservedScheduler(original):
        async def run_once(self, now=None):
            added.append(
                self.projects.add(
                    "serveur-prive-net",
                    ParsedProject(
                        "minecraft/later",
                        "https://serveur-prive.net/minecraft/later/vote",
                    ),
                    nickname="Player",
                    priority=10,
                ).id
            )
            return await super().run_once(now)

    monkeypatch.setattr(cli, "Scheduler", ObservedScheduler)
    result = runner.invoke(
        cli.app,
        [
            "run",
            "--once",
            "--solve-captcha",
            "--max-captcha-tasks",
            "2",
        ],
    )
    assert result.exit_code == 0, result.exception
    assert len(provider.calls) == 1
    assert len(report(runner, "history", first)) == 1
    assert not report(runner, "executions", added[0])


def test_empty_paid_scope_fails_before_creating_provider(runner, provider):
    result = runner.invoke(
        cli.app,
        [
            "run",
            "--once",
            "--solve-captcha",
            "--max-captcha-tasks",
            "1",
        ],
    )
    assert result.exit_code == 2
    assert "No projects selected" in result.output and not provider.calls
