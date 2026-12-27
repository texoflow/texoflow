"""Run ``texo`` commands in a fresh folder, the way a user would."""

from __future__ import annotations

from collections.abc import Callable
from pathlib import Path

import pytest
from click.testing import Result
from typer.testing import CliRunner

from texoflow.cli import app
from texoflow.cli.servers import Server

Texo = Callable[..., Result]


@pytest.fixture
def workdir(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    folder = tmp_path / "work"
    folder.mkdir()
    monkeypatch.chdir(folder)
    monkeypatch.delenv("NO_COLOR", raising=False)
    return folder


@pytest.fixture(autouse=True)
def ollama_is_ready(monkeypatch: pytest.MonkeyPatch) -> None:
    """``texo doctor`` finds Ollama with the templates' model, whatever runs on this computer."""

    async def ask(server: str) -> Server:
        return Server(running=True, is_ollama=True, pulled=frozenset({"llama3.2:latest"}))

    monkeypatch.setattr("texoflow.cli.servers.ask", ask)


@pytest.fixture
def texo(workdir: Path) -> Texo:
    """``texo("run", "--demo")`` -> the click Result (stdout, stderr, exit_code)."""
    runner = CliRunner()

    def invoke(*args: str) -> Result:
        return runner.invoke(app, list(args), catch_exceptions=False)

    return invoke
