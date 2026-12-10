"""Doctor diagnoses the selected browser without contacting voting sites."""

import json
from unittest.mock import MagicMock

import pytest
from playwright.sync_api import Error as BrowserError
from typer.testing import CliRunner

from avr.cli.app import app


@pytest.fixture(autouse=True)
def doctor_environment(tmp_path, monkeypatch):
    config = tmp_path / "config.toml"
    monkeypatch.setenv("AVR_CONFIG", str(config))
    monkeypatch.setenv("AVR_DATABASE_PATH", str(tmp_path / "state.sqlite"))
    monkeypatch.setenv("AVR_BROWSER_CHANNEL", "msedge")
    monkeypatch.delenv("AVR_BROWSER_EXECUTABLE_PATH", raising=False)
    result = CliRunner().invoke(app, ["init", "--config", str(config)])
    assert result.exit_code == 0, result.output


@pytest.mark.parametrize("headless", [False, True])
def test_doctor_uses_configured_browser_mode(monkeypatch, headless):
    monkeypatch.setenv("AVR_BROWSER_HEADLESS", str(headless).lower())
    monkeypatch.setenv("AVR_BROWSER_TIMEOUT_SECONDS", "7")
    manager = MagicMock()
    api = manager.__enter__.return_value
    api.chromium.launch.return_value.version = "130.0.0.0"
    monkeypatch.setattr("playwright.sync_api.sync_playwright", lambda: manager)

    result = CliRunner().invoke(app, ["--json", "doctor"])

    assert result.exit_code == 0, result.output
    api.chromium.launch.assert_called_once_with(
        headless=headless, channel="msedge", timeout=7000
    )
    api.chromium.launch.return_value.close.assert_called_once()
    row = next(r for r in json.loads(result.stdout) if r["Check"] == "Browser")
    assert row["Channel"] == "msedge"
    assert row["Mode"] == ("headless" if headless else "headed")
    assert row["Version"] == "130.0.0.0"
    assert row["Error code"] is None


def test_doctor_edge_failure_does_not_recommend_chromium(monkeypatch):
    manager = MagicMock()
    api = manager.__enter__.return_value
    api.chromium.launch.side_effect = BrowserError(
        "Chromium distribution 'msedge' is not found at C:/private/browser.exe"
    )
    monkeypatch.setattr("playwright.sync_api.sync_playwright", lambda: manager)

    result = CliRunner().invoke(app, ["--json", "doctor"])

    assert result.exit_code == 1
    row = next(r for r in json.loads(result.stdout) if r["Check"] == "Browser")
    assert row["Result"] == "FAIL"
    assert row["Channel"] == "msedge"
    assert row["Error code"] == "executable_missing"
    assert "Microsoft Edge" in row["Detail"]
    assert "install chromium" not in result.output
    assert "private" not in result.output
    api.chromium.launch.assert_called_once()


def test_doctor_custom_executable_reaches_shared_launcher(
    tmp_path, monkeypatch
):
    executable = tmp_path / "Brave Browser/brave.exe"
    executable.parent.mkdir()
    executable.touch()
    monkeypatch.setenv("AVR_BROWSER_CHANNEL", "brave")
    monkeypatch.setenv("AVR_BROWSER_EXECUTABLE_PATH", str(executable))
    manager = MagicMock()
    api = manager.__enter__.return_value
    api.chromium.launch.return_value.version = "130.0"
    monkeypatch.setattr("playwright.sync_api.sync_playwright", lambda: manager)
    result = CliRunner().invoke(app, ["--json", "doctor"])
    assert result.exit_code == 0, result.output
    assert (
        api.chromium.launch.call_args.kwargs["executable_path"] == executable
    )
    assert "channel" not in api.chromium.launch.call_args.kwargs
    row = next(r for r in json.loads(result.stdout) if r["Check"] == "Browser")
    assert row["Channel"] == "brave"
    assert row["Result"] == "OK"
    assert str(executable) not in row["Detail"]
