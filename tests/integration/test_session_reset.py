"""Session renewal is route-specific and preserves all voting persistence."""

import json
from datetime import UTC, datetime, timedelta
from pathlib import Path
from unittest.mock import Mock

import pytest
from sqlalchemy import select
from sqlalchemy.orm import Session
from typer.testing import CliRunner

from avr.browser.playwright_client import PlaywrightTransport
from avr.browser.state import session_state_path
from avr.cli.app import app
from avr.cli.runtime import execution_lock
from avr.domain.enums import ProxyProtocol
from avr.domain.errors import AvrError
from avr.persistence.database import create_database
from avr.persistence.executions import ExecutionRepository
from avr.persistence.models import Base
from avr.persistence.repositories import ProjectRepository
from avr.proxies.service import ProxyService
from avr.services import SessionStateService
from tests.unit.test_pools import configured


def snapshot(session):
    return {
        table.name: session.execute(select(table)).all()
        for table in Base.metadata.sorted_tables
    }


@pytest.mark.parametrize("route", ["direct", "fixed", "pool"])
def test_reset_preserves_database_and_other_project_route_sessions(
    session, tmp_path, monkeypatch, route
):
    pools, repo, identifier, members = configured(session)
    selected = members[0] if route != "direct" else None
    if route != "pool":
        repo.assign_proxy(identifier, selected)
    else:
        pools.get("pool").cursor = 7
    pools.health(members[0], False)
    ProxyService(session).get(members[0]).enabled = False
    row = repo.get(identifier)
    row.next_eligible_at = datetime.now(UTC) + timedelta(hours=3)
    row.next_attempt_at = row.next_eligible_at
    session.commit()
    ExecutionRepository(session).begin(identifier, selected, datetime.now(UTC))
    before = snapshot(session)
    credentials = Mock(side_effect=AssertionError("must not resolve secrets"))
    monkeypatch.setattr(ProxyService, "url", credentials)
    paths = {
        session_state_path(tmp_path, project, proxy)
        for project in (identifier, "other-project")
        for proxy in (None, *members)
    }
    for path in paths:
        path.write_bytes(b"original-session")
    result = SessionStateService(repo, tmp_path).reset(
        identifier, proxy="one" if route == "pool" else None
    )
    assert result.reset
    assert result.project_id == identifier
    assert result.proxy_id == selected
    assert (
        result.state_path
        == (
            PlaywrightTransport().for_project(tmp_path, identifier, selected)
        ).state_path
    )
    assert not result.state_path.exists()
    assert result.backup_path.read_bytes() == b"original-session"
    for path in paths - {result.state_path}:
        assert path.read_bytes() == b"original-session"
    assert snapshot(session) == before
    credentials.assert_not_called()


@pytest.mark.parametrize(
    "case", ["pool-missing", "pool-outsider", "fixed", "direct"]
)
def test_invalid_route_never_changes_session_files(session, tmp_path, case):
    _, repo, identifier, members = configured(session)
    outsider = ProxyService(session).add(
        "outsider", ProxyProtocol.HTTP, "outside.example", 8080
    )
    proxy = None if case == "pool-missing" else outsider.id
    if case in ("fixed", "direct"):
        repo.assign_proxy(identifier, members[0] if case == "fixed" else None)
    root = tmp_path / "sessions"
    root.mkdir()
    path = session_state_path(root, identifier, members[0])
    path.write_bytes(b"session")
    before = snapshot(session)
    with pytest.raises(AvrError):
        SessionStateService(repo, root).reset(identifier, proxy=proxy)
    assert list(root.iterdir()) == [path]
    assert path.read_bytes() == b"session"
    assert snapshot(session) == before


def test_fixed_route_can_be_named_and_missing_state_is_reported(
    session, tmp_path
):
    _, repo, identifier, members = configured(session)
    repo.assign_proxy(identifier, members[0])
    result = SessionStateService(repo, tmp_path).reset(identifier, proxy="one")
    assert not result.reset
    assert result.backup_path is None
    assert result.proxy_id == members[0]


@pytest.fixture
def project(tmp_path, monkeypatch):
    path = tmp_path / "state.sqlite"
    monkeypatch.setenv("AVR_DATABASE_PATH", str(path))
    monkeypatch.setenv("AVR_CONFIG", str(tmp_path / "config.toml"))
    runner = CliRunner()
    assert runner.invoke(app, ["init"]).exit_code == 0
    added = runner.invoke(
        app,
        ["--json", "projects", "add", "https://mock.avr.test/projects/reset"],
    )
    assert added.exit_code == 0
    identifier = json.loads(added.stdout)["id"]
    saved = session_state_path(tmp_path / "sessions", identifier, None)
    saved.parent.mkdir()
    saved.write_bytes(b"private-session-token")
    return runner, path, identifier, saved


@pytest.mark.parametrize("guard", ["cooldown", "unresolved", "blocked"])
def test_cli_reset_never_reactivates_or_bypasses_guards(project, guard):
    runner, path, identifier, saved = project
    database = create_database(path)
    with Session(database) as session:
        row = ProjectRepository(session).get(identifier)
        if guard == "unresolved":
            ExecutionRepository(session).begin(
                identifier, None, datetime.now(UTC)
            )
        elif guard == "cooldown":
            row.next_eligible_at = datetime.now(UTC) + timedelta(hours=3)
        else:
            row.execution_state = "manual_action_required"
        session.commit()
        before = snapshot(session)
    result = runner.invoke(
        app, ["--json", "projects", "reset-session", identifier]
    )
    assert result.exit_code == 0, result.output
    data = json.loads(result.stdout)
    assert data["reset"] is True
    assert Path(data["backup_path"]).read_bytes() == b"private-session-token"
    assert "private-session-token" not in result.output
    assert not saved.exists()
    args = ["--json", "vote", identifier]
    if guard != "blocked":
        args.append("--force")
    vote = runner.invoke(app, args)
    outcome = json.loads(vote.stdout)
    if guard == "unresolved":
        assert vote.exit_code == 1
        assert outcome["error_code"] == "recovery_required"
    else:
        assert vote.exit_code == 0
        assert outcome["status"] == "not_due"
    with Session(database) as session:
        assert snapshot(session) == before
    database.dispose()
    again = runner.invoke(
        app, ["--json", "projects", "reset-session", identifier]
    )
    assert again.exit_code == 0
    assert json.loads(again.stdout)["reset"] is False


@pytest.mark.parametrize("command", ["reset", "inspect", "fresh-inspect"])
def test_session_operations_reject_an_active_runner(project, command):
    runner, path, identifier, saved = project
    args = (
        ["projects", "reset-session", identifier]
        if command == "reset"
        else ["inspect", identifier]
    )
    if command == "fresh-inspect":
        args.append("--fresh-session")
    with execution_lock(path):
        result = runner.invoke(app, ["--json", *args])
    assert result.exit_code == 2
    assert "another voter" in json.loads(result.stderr)["error"]
    assert saved.read_bytes() == b"private-session-token"


def test_unknown_project_returns_json_error_without_touching_state(project):
    runner, _, _, saved = project
    result = runner.invoke(
        app, ["--json", "projects", "reset-session", "missing"]
    )
    assert result.exit_code == 2
    assert "project not found" in json.loads(result.stderr)["error"]
    assert saved.read_bytes() == b"private-session-token"
