"""Offline CLI configuration on both Windows and Linux."""

import json

from typer.testing import CliRunner

from avr.cli.app import app
from tests.adapters.test_priority import URLS


def test_cli_priority_project_and_pool_workflow(tmp_path, monkeypatch):
    monkeypatch.setenv("AVR_DATABASE_PATH", str(tmp_path / "state.sqlite"))
    monkeypatch.setenv("AVR_CONFIG", str(tmp_path / "config.toml"))
    runner = CliRunner()

    def run(*args):
        result = runner.invoke(app, ["--json", *args])
        assert result.exit_code == 0, (result.output, result.exception)
        return json.loads(result.stdout)

    run("init")
    projects = [
        run("projects", "add", url, "--nickname", "Player")["id"]
        for url in URLS
    ]
    duplicate = runner.invoke(
        app,
        [
            "projects",
            "add",
            URLS[3].removesuffix("/voter"),
            "--nickname",
            "Player",
        ],
    )
    assert duplicate.exit_code == 2
    assert "already exist" in duplicate.output
    assert len(run("projects", "list")) == 4
    run("proxies", "add", "fixed", "proxy.example", "8080")
    run("pools", "create", "main")
    run("pools", "add", "main", "fixed")
    run("pools", "assign", projects[0], "main")
    assert run("projects", "show", projects[0])["proxy_pool_id"]
    run("proxies", "assign", projects[0], "fixed")
    assert run("projects", "show", projects[0])["proxy_pool_id"] is None
    for project in projects:
        run("projects", "disable", project)
    assert run("run", "--once") == []
    assert run("history") == []
    run("status")
    assert len(run("sites", "catalog")) == 126


async def test_windows_signal_path_and_execution_lock(tmp_path):
    import asyncio
    import signal

    import pytest

    from avr.cli.runtime import execution_lock, shutdown_signals
    from avr.domain.errors import AvrError

    stop = asyncio.Event()
    previous = signal.getsignal(signal.SIGINT)
    with shutdown_signals(stop):
        signal.getsignal(signal.SIGINT)(signal.SIGINT, None)
        await asyncio.sleep(0)
        assert stop.is_set()
    assert signal.getsignal(signal.SIGINT) == previous
    with (
        execution_lock(tmp_path / "state.sqlite"),
        pytest.raises(AvrError, match="another voter"),
        execution_lock(tmp_path / "state.sqlite"),
    ):
        raise AssertionError("second voter acquired the lock")
