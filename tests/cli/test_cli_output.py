"""C-2: the SPEC palette through Rich on a terminal; plain text with NO_COLOR or when piped."""

from __future__ import annotations

from pathlib import Path

import pytest

from tests.cli.conftest import Texo
from texoflow.cli import output

ANSI = "\x1b["


def test_piped_output_is_plain(texo: Texo) -> None:
    result = texo("templates")  # CliRunner's stdout is not a terminal
    assert ANSI not in result.stdout
    assert "─" not in result.stdout  # no box drawing
    assert result.stdout.splitlines()[0].split() == ["name", "description"]


def test_no_color_is_plain_even_on_a_terminal(texo: Texo, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr("sys.stdout.isatty", lambda: True, raising=False)
    monkeypatch.setenv("NO_COLOR", "1")
    assert output.plain()
    assert ANSI not in texo("templates").stdout


def test_a_terminal_gets_colour(texo: Texo, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(output, "plain", lambda: False)
    result = texo("templates")
    assert ANSI in result.stdout
    assert "─" in result.stdout  # a Rich table


def test_status_words_carry_the_meaning(texo: Texo, workdir: Path) -> None:
    """Colour is never alone: the word says it too."""
    texo("init")
    result = texo("lint")
    assert result.stdout.startswith("ok  ")


def test_theme_uses_the_spec_palette_tones() -> None:
    assert set(output.THEME) >= {"accent", "running", "error", "blocked", "ok", "muted"}
    assert all("#" in style for style in output.THEME.values() if style != "bold")


def test_markup_in_names_is_shown_as_text(texo: Texo, workdir: Path) -> None:
    texo("init", "--bare")
    (workdir / "workflows" / "x.flow.yaml").write_text(
        "version: 1\nname: x\nnodes:\n  a: {type: llm, model: '[bold]nope[/bold]', prompt: p}\n",
        encoding="utf-8",
    )
    assert "[bold]nope[/bold]" in texo("lint").stdout
