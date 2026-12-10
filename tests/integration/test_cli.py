from pathlib import Path

from typer.testing import CliRunner

from avr.cli.app import app


def test_cli_help_init_and_errors(tmp_path: Path) -> None:
    """Exercise the CLI's happy and expected-error paths."""
    runner = CliRunner()
    assert runner.invoke(app, ["--help"]).exit_code == 0
    config = tmp_path / "config.toml"
    assert runner.invoke(app, ["init", "--config", str(config)]).exit_code == 0
    sites = runner.invoke(app, ["sites", "list"], env={"COLUMNS": "160"})
    assert sites.exit_code == 0
    assert "mcserver-list-eu" in sites.output
    assert "executable" in sites.output
    details = runner.invoke(app, ["sites", "show", "mcserver-list-eu"])
    assert details.exit_code == 0
    assert '"nickname_required": true' in details.output
    result = runner.invoke(app, ["sites", "show", "missing"])
    assert result.exit_code == 2
    assert "unknown site" in result.output
