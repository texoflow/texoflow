"""``texo export``: says what is left out, asks, and never replaces a file by accident."""

from __future__ import annotations

import ast
from pathlib import Path

import pytest

from tests.cli.conftest import Texo


@pytest.fixture
def hello(texo: Texo, workdir: Path) -> Path:
    assert texo("init").exit_code == 0
    return workdir / "hello_openai.py"


def test_nothing_is_written_without_a_yes(texo: Texo, hello: Path) -> None:
    done = texo("export", "hello")
    assert done.exit_code == 1
    assert "It leaves out" in done.stdout
    assert "Run history" in done.stdout
    assert "--accept-losses" in done.stderr
    assert not hello.exists()


def test_the_file_and_the_next_steps(texo: Texo, hello: Path) -> None:
    done = texo("export", "hello", "--to", "openai", "--accept-losses")
    assert done.exit_code == 0, done.stderr
    ast.parse(hello.read_text(encoding="utf-8"))
    assert "written" in done.stdout
    assert 'pip install "openai' in done.stdout
    assert "python hello_openai.py --text ..." in done.stdout


def test_a_file_that_is_there_stays(texo: Texo, hello: Path) -> None:
    texo("export", "hello", "--accept-losses")
    hello.write_text(hello.read_text(encoding="utf-8") + "# mine\n", encoding="utf-8")
    done = texo("export", "hello", "--accept-losses")
    assert done.exit_code == 1
    assert "--force" in done.stderr
    assert hello.read_text(encoding="utf-8").endswith("# mine\n")
    assert texo("export", "hello", "--accept-losses", "--force").exit_code == 0
    assert "# mine" not in hello.read_text(encoding="utf-8")


def test_another_place(texo: Texo, hello: Path) -> None:
    done = texo("export", "hello", "--accept-losses", "--out", "out/greeting.py")
    assert done.exit_code == 0, done.stderr
    assert (hello.parent / "out" / "greeting.py").is_file()
    assert "out/greeting.py" in done.stdout


def test_mistakes(texo: Texo, hello: Path) -> None:
    assert "no export target 'cobol'" in texo("export", "hello", "--to", "cobol").stderr
    assert "no workflow named 'nope'" in texo("export", "nope").stderr
    assert "ends in .py" in texo("export", "hello", "--out", "x.txt").stderr


@pytest.mark.parametrize("answer", [True, False])
def test_a_person_is_asked(
    answer: bool, texo: Texo, hello: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr("texoflow.cli.export._agreed", lambda: answer)
    done = texo("export", "hello")
    assert hello.exists() == answer
    assert done.exit_code == (0 if answer else 1)
