"""Every error says how to fix it, and only names commands and options that exist."""

from __future__ import annotations

import ast
import re
from collections.abc import Iterator
from pathlib import Path
from typing import Any

import pytest
import typer.main

from texoflow.cli import app
from texoflow.errors import RunError
from texoflow.workflow import RunResult

SOURCE = Path(__file__).parents[1] / "src" / "texoflow"
MAKERS = {  # what makes an error -> where its fix stands among the arguments
    **dict.fromkeys(
        ("TexoError", "RunError", "BudgetError", "ProviderError", "PermissionDenied"), 1
    ),
    **dict.fromkeys(("OutcomeUnknown", "ToolUnusable", "AnsweredWithError"), 1),
    **dict.fromkeys(("ConflictError", "NotFoundError", "ExprError", "Diagnostic", "denied"), 1),
    "report": 2,  # the compiler's: (code, message, fix, ...)
}
COMMANDS = "init|studio|run|lint|schema|test|export|doctor|templates|runs|agents|secrets|mcp"
COMMAND = re.compile(rf"texo ((?:{COMMANDS})\b[^'\"`),\[\n]*)")


def trees() -> Iterator[tuple[str, ast.Module]]:
    for path in sorted(SOURCE.rglob("*.py")):
        name = path.relative_to(SOURCE).as_posix()
        yield name, ast.parse(path.read_text(encoding="utf-8"))


def test_every_error_is_given_a_fix() -> None:
    checked, missing = 0, []
    for name, tree in trees():
        for call in ast.walk(tree):
            if not isinstance(call, ast.Call):
                continue
            maker = getattr(call.func, "id", getattr(call.func, "attr", ""))
            place = MAKERS.get(maker)
            if place is None or (maker == "report" and name != "compile/compiler.py"):
                continue
            named = {k.arg: k.value for k in call.keywords}
            if any(isinstance(arg, ast.Starred) for arg in call.args):
                continue  # (message, fix) from spec.explain, which has tests of its own
            fix = call.args[place] if len(call.args) > place else named.get("fix")
            checked += 1
            if fix is None or (isinstance(fix, ast.Constant) and not str(fix.value).strip()):
                missing.append(f"{name}:{call.lineno}")
    assert missing == []
    assert checked > 200  # the search itself still finds them


def _text(tree: ast.Module) -> Iterator[str]:
    """The texts in a module, with `` x`` for each value filled in."""
    for node in ast.walk(tree):
        if isinstance(node, ast.JoinedStr):
            yield "".join(
                str(v.value) if isinstance(v, ast.Constant) else " x" for v in node.values
            )
        elif isinstance(node, ast.Constant) and isinstance(node.value, str):
            yield node.value


def test_commands_named_in_texts_exist() -> None:
    root: Any = typer.main.get_command(app)
    seen, wrong = set(), []
    for name, tree in trees():
        for written in (m[1] for text in _text(tree) for m in COMMAND.finditer(text)):
            words = written.rstrip(".,;: ").split()
            command = root.commands[words[0]]
            if hasattr(command, "commands") and len(words) > 1:
                if words[1] not in command.commands:
                    wrong.append(f"{name}: texo {written}")
                    continue
                command = command.commands[words[1]]
            known = {o for p in command.params for o in (*p.opts, *p.secondary_opts)}
            options = set(re.findall(r"(?<!\S)--?[a-z][a-z-]*", written))
            wrong += [f"{name}: texo {written}: {o}" for o in sorted(options - known)]
            seen.add(words[0])
    assert wrong == []
    assert {"init", "run", "secrets", "agents"} <= seen


def failed(error: str | None) -> RunResult:
    return RunResult(run_id="0" * 32, status="failed", error=error)


@pytest.mark.parametrize(
    ("error", "shown"),
    [
        ("error: node 'a': It broke.\n  Fix: Mend it.", "error: node 'a': It broke.\n  Fix: Mend"),
        ("error: It broke.", "error: It broke.\n  Fix: See which step"),
        (None, "error: Run 000"),
    ],
)
def test_a_raised_result_reads_like_the_error_itself(error: str | None, shown: str) -> None:
    with pytest.raises(RunError) as caught:
        failed(error).raise_for_status()
    assert str(caught.value).startswith(shown)
    assert "error: error" not in str(caught.value)
    assert caught.value.fix
