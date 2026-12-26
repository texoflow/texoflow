"""An error reads the same in the CLI as everywhere else (``Diagnostic.render``).

The Studio shows the same ``Diagnostic`` objects; this test pins the CLI side, so the
wording a user learns in one place is the wording they see in the other.
"""

from __future__ import annotations

from pathlib import Path

import pytest

from tests.cli.conftest import Texo
from texoflow.compile import compile_document
from texoflow.errors import SpecError
from texoflow.project import Project
from texoflow.spec import load_flow

BROKEN = """\
version: 1
name: broken
nodes:
  a: {type: llm, model: fsat, prompt: Hello.}
  b: {type: llm, model: fast, prompt: Hi., input: $nobody.text}
edges:
  - [a, b]
"""


def test_lint_prints_each_diagnostic_exactly(texo: Texo, workdir: Path) -> None:
    texo("init", "--bare")
    path = workdir / "workflows" / "broken.flow.yaml"
    path.write_text(BROKEN, encoding="utf-8")
    expected = compile_document(load_flow(path), Project.load(workdir)).diagnostics
    assert len(expected) >= 2
    shown = texo("lint").stdout
    for d in expected:
        assert d.render() in shown, d.render()


def test_run_errors_use_the_same_wording(texo: Texo, workdir: Path) -> None:
    texo("init", "--bare")
    path = workdir / "workflows" / "broken.flow.yaml"
    path.write_text(BROKEN, encoding="utf-8")
    try:
        compile_document(load_flow(path), Project.load(workdir)).raise_for_errors()
    except SpecError as exc:
        expected = [d.render() for d in exc.diagnostics]
    result = texo("run", "broken")
    assert result.exit_code == 1
    for text in expected:
        assert text in result.stderr


def test_every_error_has_a_fix(texo: Texo, workdir: Path) -> None:
    texo("init", "--bare")
    (workdir / "workflows" / "broken.flow.yaml").write_text(BROKEN, encoding="utf-8")
    lines = texo("lint").stdout.splitlines()
    errors = [i for i, line in enumerate(lines) if "error:" in line]
    assert errors
    for index in errors:
        assert lines[index + 1].strip().startswith("Fix:"), lines[index]


def test_an_unexpected_error_never_shows_its_text(
    texo: Texo, workdir: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    # A traceback or message could hold a key.
    def boom(*_args: object, **_options: object) -> int:
        raise ValueError("leaked sk-proj-abcdefghijklmnopqrstuvwxyz0123")

    monkeypatch.setattr("texoflow.cli.commands.lint", boom)
    result = texo("lint")
    assert result.exit_code == 1
    assert "Unexpected error: ValueError at cli/__init__.py:" in result.stderr
    assert "sk-proj" not in result.stdout + result.stderr
    assert "Traceback" not in result.stdout + result.stderr
