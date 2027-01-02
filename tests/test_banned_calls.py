"""Guardrail: dangerous calls must never appear in the package source."""

from __future__ import annotations

import ast
from pathlib import Path

import pytest

SRC = Path(__file__).resolve().parents[1] / "src" / "texoflow"

BANNED_CALLS = {"eval", "exec", "compile", "__import__"}
TYPES_FROM_TEXT = {
    "create_model", "ForwardRef", "TypeAdapter", "get_type_hints", "evaluate_forward_ref",
}  # fmt: skip
"""Given the name of a type as text, these evaluate it as Python. In December 2026, Langflow was
attacked with a workflow file whose type names got that far (CVE-2026-19295)."""
BANNED_ATTR_CALLS = {
    ("os", "system"),
    ("os", "popen"),
    ("yaml", "load"),
    ("yaml", "unsafe_load"),
    ("yaml", "full_load"),
}
BANNED_MODULES = {"pickle", "cPickle", "dill", "marshal", "shelve", "yaml"}  # yaml = PyYAML


def _violations(path: Path) -> list[str]:
    tree = ast.parse(path.read_text(encoding="utf-8"), filename=str(path))
    found: list[str] = []
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            found += [f"import {a.name}" for a in node.names if a.name in BANNED_MODULES]
        elif isinstance(node, ast.ImportFrom) and node.module in BANNED_MODULES:
            found.append(f"from {node.module} import ...")
        elif isinstance(node, ast.Call):
            func = node.func
            if isinstance(func, ast.Name) and func.id in BANNED_CALLS:
                found.append(f"{func.id}()")
            name = func.id if isinstance(func, ast.Name) else getattr(func, "attr", "")
            if name in TYPES_FROM_TEXT:
                found.append(f"{name}()")
            if (
                isinstance(func, ast.Attribute)
                and isinstance(func.value, ast.Name)
                and (func.value.id, func.attr) in BANNED_ATTR_CALLS
            ):
                found.append(f"{func.value.id}.{func.attr}()")
            for kw in node.keywords:
                if kw.arg == "shell" and not (
                    isinstance(kw.value, ast.Constant) and kw.value.value is False
                ):
                    found.append("shell=True")
                if (
                    kw.arg == "typ"
                    and isinstance(kw.value, ast.Constant)
                    and kw.value.value in {"unsafe", "full"}
                ):
                    found.append(f"YAML(typ={kw.value.value!r})")
    return found


SOURCES = sorted(SRC.rglob("*.py"))


def test_sources_found() -> None:
    assert SOURCES, f"no Python files found under {SRC}"


@pytest.mark.parametrize("path", SOURCES, ids=lambda p: p.relative_to(SRC).as_posix())
def test_no_banned_calls(path: Path) -> None:
    assert _violations(path) == []


def test_scanner_catches_each_banned_pattern(tmp_path: Path) -> None:
    sample = tmp_path / "bad.py"
    sample.write_text(
        "import pickle\n"
        "import yaml\n"
        "import os, subprocess\n"
        "from ruamel.yaml import YAML\n"
        "eval('1')\n"
        "exec('x = 1')\n"
        "os.system('ls')\n"
        "subprocess.run('ls', shell=True)\n"
        "YAML(typ='unsafe')\n"
        "pydantic.create_model('M', x=(text, ...))\n"
        "TypeAdapter(text)\n",
        encoding="utf-8",
    )
    found = _violations(sample)
    for expected in [
        "import pickle",
        "import yaml",
        "eval()",
        "exec()",
        "os.system()",
        "shell=True",
        "create_model()",
        "TypeAdapter()",
    ]:
        assert expected in found
    assert "YAML(typ='unsafe')" in found


REDACTING_LOGGER = SRC / "security" / "redact.py"


@pytest.mark.parametrize("path", SOURCES, ids=lambda p: p.relative_to(SRC).as_posix())
def test_modules_log_through_the_redacting_logger(path: Path) -> None:
    """Logger filters skip child loggers, so only redact.py may create a logger."""
    if path == REDACTING_LOGGER:
        return
    tree = ast.parse(path.read_text(encoding="utf-8"), filename=str(path))
    calls = [
        node.lineno
        for node in ast.walk(tree)
        if isinstance(node, ast.Call)
        and isinstance(node.func, ast.Attribute)
        and node.func.attr == "getLogger"
    ]
    assert calls == [], "use 'from texoflow.security.redact import log' instead"
