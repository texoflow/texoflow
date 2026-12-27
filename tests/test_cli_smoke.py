import sys

import pytest
from typer.testing import CliRunner

import texoflow
from texoflow.cli import app, main

runner = CliRunner()

COMMANDS = [
    *("init", "studio", "run", "lint", "schema", "test"),
    *("doctor", "templates", "runs", "agents", "secrets"),
]


def test_version_matches_package() -> None:
    result = runner.invoke(app, ["--version"])
    assert result.exit_code == 0
    assert result.stdout.strip() == f"texo {texoflow.__version__}"


def test_help_lists_every_command() -> None:
    result = runner.invoke(app, ["--help"])
    assert result.exit_code == 0
    for command in COMMANDS:
        assert command in result.stdout


def test_subcommand_groups_list_their_commands() -> None:
    agents = runner.invoke(app, ["agents", "--help"])
    secrets = runner.invoke(app, ["secrets", "--help"])
    runs = runner.invoke(app, ["runs", "--help"])
    assert all(c in runs.stdout for c in ["list", "show", "rm"])
    assert all(c in agents.stdout for c in ["new", "list", "try"])
    assert all(c in secrets.stdout for c in ["set", "list", "rm"])


def test_main_entry_point(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(sys, "argv", ["texo", "--version"])
    with pytest.raises(SystemExit) as exc:
        main()
    assert exc.value.code == 0
