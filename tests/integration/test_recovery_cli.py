"""Operator recovery is explicit, auditable, and excluded from vote counts."""

import json
from datetime import UTC, datetime, timedelta

import pytest
from sqlalchemy.orm import Session
from typer.testing import CliRunner

from avr.cli.app import app
from avr.cli.runtime import execution_lock
from avr.persistence.database import create_database
from avr.persistence.executions import ExecutionRepository


@pytest.fixture
def interrupted_project(tmp_path, monkeypatch):
    path = tmp_path / "state.sqlite"
    monkeypatch.setenv("AVR_DATABASE_PATH", str(path))
    monkeypatch.setenv("AVR_CONFIG", str(tmp_path / "config.toml"))
    runner = CliRunner()
    assert runner.invoke(app, ["init"]).exit_code == 0
    added = runner.invoke(
        app,
        ["--json", "projects", "add", "https://mock.avr.test/projects/cli"],
    )
    assert added.exit_code == 0
    identifier = json.loads(added.output)["id"]
    engine = create_database(path)
    with Session(engine) as session:
        ExecutionRepository(session).begin(identifier, None, datetime.now(UTC))
    engine.dispose()
    return runner, path, identifier


def test_recovery_cli_requires_decision_and_preserves_evidence(
    interrupted_project,
):
    runner, _, project = interrupted_project
    assert runner.invoke(app, ["projects", "enable", project]).exit_code == 2
    result = runner.invoke(app, ["--json", "vote", project, "--force"])
    assert result.exit_code == 1
    assert json.loads(result.output)["error_code"] == "recovery_required"
    assert runner.invoke(app, ["projects", "recover", project]).exit_code == 2
    assert (
        runner.invoke(
            app, ["projects", "recover", project, "--not-before", "bad"]
        ).exit_code
        == 2
    )
    assert (
        runner.invoke(
            app,
            [
                "projects",
                "recover",
                project,
                "--not-before",
                "2099-01-01T00:00:00",
            ],
        ).exit_code
        == 2
    )
    shown = runner.invoke(app, ["--json", "projects", "show", project])
    assert (
        json.loads(shown.output)["unresolved_execution"]["state"] == "started"
    )
    recovered = runner.invoke(
        app, ["--json", "projects", "recover", project, "--not-submitted"]
    )
    assert recovered.exit_code == 0, recovered.output
    records = runner.invoke(app, ["--json", "executions", project])
    entry = json.loads(records.output)[0]
    assert entry["state"] == "recovered"
    assert entry["resolution"] == "not_submitted"
    assert (
        json.loads(runner.invoke(app, ["--json", "history", project]).output)
        == []
    )


def test_recovery_cli_waits_for_reviewed_deadline(interrupted_project):
    runner, _, project = interrupted_project
    deadline = (datetime.now(UTC) + timedelta(hours=3)).isoformat()
    recovered = runner.invoke(
        app,
        ["--json", "projects", "recover", project, "--not-before", deadline],
    )
    assert recovered.exit_code == 0, recovered.output
    result = runner.invoke(app, ["--json", "vote", project, "--force"])
    assert result.exit_code == 0
    assert json.loads(result.output)["status"] == "not_due"


def test_recovery_cannot_clear_active_runner_guard(interrupted_project):
    runner, path, project = interrupted_project
    with execution_lock(path):
        result = runner.invoke(
            app, ["projects", "recover", project, "--not-submitted"]
        )
    assert result.exit_code == 2
    assert "another voter" in result.output
    records = runner.invoke(app, ["--json", "executions", project])
    assert json.loads(records.output)[0]["resolved_at"] is None
