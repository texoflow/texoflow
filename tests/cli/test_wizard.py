"""The wizard in the terminal: ``texo init --wizard``."""

from __future__ import annotations

from pathlib import Path

import pytest
from typer.testing import CliRunner

from texoflow.cli import app


def wizard(typed: str, *more: str) -> tuple[int, str]:
    result = CliRunner().invoke(app, ["init", "--wizard", *more], input=typed)
    return result.exit_code, result.output


def test_three_answers_add_the_recommended_template(workdir: Path) -> None:
    code, shown = wizard("3\n1\n1\ny\n")
    assert code == 0, shown
    assert "Review loop, with the template Writer and critic" in shown
    assert "ollama pull llama3.2" in shown
    assert "texo run --demo review_loop" in shown
    assert (workdir / "workflows" / "review_loop.flow.yaml").is_file()


def test_a_wrong_answer_is_asked_again(workdir: Path) -> None:
    code, shown = wizard("9\nnine\n1\n1\n1\ny\n")
    assert code == 0, shown
    assert shown.count("Type a number from 1 to 6.") == 2
    assert (workdir / "workflows" / "support_triage.flow.yaml").is_file()


@pytest.mark.parametrize("typed", ["1\n1\n1\nn\n", "1\n"])
def test_saying_no_or_stopping_writes_nothing(workdir: Path, typed: str) -> None:
    wizard(typed)
    assert list(workdir.iterdir()) == []


@pytest.mark.parametrize("more", [["--bare"], ["--template", "folder_qa"]])
def test_it_cannot_be_combined_with_a_chosen_template(workdir: Path, more: list[str]) -> None:
    code, shown = wizard("", *more)
    assert code == 1
    assert "cannot be combined" in shown
    assert list(workdir.iterdir()) == []
