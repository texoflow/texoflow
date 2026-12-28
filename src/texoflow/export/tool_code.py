"""Where the functions behind a workflow's tools come from.

Texo Flow only calls functions that the project wrote itself, unless a person has allowed an
installed package. It checks that when it imports them. An export imports nothing: it reads the
project's files, and refuses what it cannot follow, because the exported file has no such check.
"""

from __future__ import annotations

import ast
import keyword
from collections.abc import Iterator
from dataclasses import dataclass
from importlib.util import find_spec
from pathlib import Path

from texoflow.project import PYTHON_MODULES, Project, ToolConfig
from texoflow.runtime.context import CONTEXT_PARAMETER

Definition = ast.FunctionDef | ast.AsyncFunctionDef | ast.ClassDef
_MOST_STEPS = 20
"""From how many modules a function may be passed on until it is found."""


@dataclass(frozen=True)
class Refused:
    """Why a function cannot be used, and what to do about it."""

    reason: str
    fix: str


def why_refused(project: Project, tool: ToolConfig) -> Refused | None:
    """Why an exported file may not import this tool's function, if it may not."""
    module, name = tool.function.split(":", 1)
    if not tool.function.isascii():
        # Python reads a wide "o" (U+FF4F) in an import as "o": such a module could be "os".
        return Refused(
            f"'{tool.function}' has letters that Python may read as others.",
            "Use only plain letters, digits and '_' in the names of modules and functions.",
        )
    if odd := [part for part in module.split(".") if keyword.iskeyword(part)]:
        return Refused(
            f"'{odd[0]}' is a word of Python's own, so no file can import a module of that name.",
            "Rename the module, and change the tool's function in texo.toml.",
        )
    found = _definition(project, tool, module, name)[0]
    if isinstance(found, Refused):
        return found
    if not isinstance(found, ast.ClassDef) and CONTEXT_PARAMETER in _parameters(found):
        return Refused(
            f"it takes a '{CONTEXT_PARAMETER}' parameter, which only exists inside Texo Flow.",
            "Give the file a function without it: one that makes its requests itself, registered "
            "as another tool. Texo Flow can go on using this one.",
        )
    return None


def own_modules(project: Project, tool: ToolConfig) -> dict[str, str]:
    """The project's modules through which Python gets this function, with the file of each.

    Python may find something else under such a name: an installed package, or a ``tools.pyd``
    next to ``tools.py``. Only when the file runs is it certain, so the file checks these.
    """
    seen = _definition(project, tool, *tool.function.split(":", 1))[1]
    root = project.root.resolve()
    files = {module: project.module_file(module) for module in seen}
    return {
        module: file.resolve().relative_to(root).as_posix()
        for module, file in files.items()
        if file is not None
    }


def _definition(
    project: Project, tool: ToolConfig, module: str, name: str
) -> tuple[Definition | Refused, list[str]]:
    """The place where a function is written, and the modules that it was followed through."""
    seen: list[str] = []
    return _follow(project, tool, module, name, seen), seen


def _follow(  # noqa: PLR0911 - one return per reason
    project: Project, tool: ToolConfig, module: str, name: str, seen: list[str]
) -> Definition | Refused:
    """Go through the imports until the function itself is found, or a reason to refuse it.

    ``seen`` collects the modules on the way.
    """
    write_it = f"Write a function of your own in {_shown(module)} that does this."
    for _ in range(_MOST_STEPS):
        top = module.partition(".")[0]
        if top in PYTHON_MODULES:
            return Refused(
                f"it is {module}.{name}, which is part of Python itself and could run any code.",
                write_it,
            )
        seen.append(module)
        path = project.module_file(module) or (_installed(module) if tool.installed else None)
        if path is None:
            return Refused(
                f"its module '{module}' is not a file of this project.",
                "Correct the name in texo.toml, or write the function in a file of the project.",
            )
        try:
            tree = ast.parse(path.read_bytes())
        except (OSError, ValueError, SyntaxError, RecursionError):
            return Refused(f"{path.name} cannot be read as Python.", f"Correct {path.name}.")
        found = list(_bindings(tree.body, name))
        if not found:
            return Refused(
                f"{path.name} has no function '{name}'.",
                "Correct the name in texo.toml, or write the function.",
            )
        last = found[-1]
        if isinstance(last, Definition) and len(found) == 1:
            return last
        if not isinstance(last, ast.ImportFrom) or len(found) > 1:
            return Refused(
                f"{path.name} does not say plainly what '{name}' is.",
                f"Write it as one function: def {name}(...).",
            )
        module, name = _imported(last, name, module, is_package=path.name == "__init__.py")
    return Refused("its module passes it on without end.", write_it)


def _bindings(body: list[ast.stmt], name: str) -> Iterator[ast.stmt]:
    """All statements at the top of a module that give ``name`` a meaning."""
    for statement in body:
        if isinstance(statement, Definition):
            if statement.name == name:
                yield statement
        elif isinstance(statement, ast.ImportFrom | ast.Import):
            for alias in statement.names:
                if name == (alias.asname or alias.name.partition(".")[0]) or alias.name == "*":
                    yield statement
        else:
            targets = (n for n in ast.walk(statement) if isinstance(n, ast.Name))
            if any(n.id == name and isinstance(n.ctx, ast.Store) for n in targets):
                yield statement
            for field in ("body", "orelse", "finalbody", "handlers"):
                inner = getattr(statement, field, [])
                for part in inner if isinstance(inner, list) else []:
                    yield from _bindings(
                        part.body if isinstance(part, ast.ExceptHandler) else [part], name
                    )


def _imported(
    statement: ast.ImportFrom, name: str, module: str, *, is_package: bool
) -> tuple[str, str]:
    """The module and the name there that ``from ... import name`` stands for."""
    there = next((a.name for a in statement.names if (a.asname or a.name) == name), name)
    if not statement.level:
        return statement.module or "", there
    package = module.split(".")
    up = statement.level - (1 if is_package else 0)
    parts = package[: len(package) - up] if up else package
    return ".".join([*parts, *([statement.module] if statement.module else [])]), there


def _installed(module: str) -> Path | None:
    """The file of an installed module, found without running any of its code."""
    top, *parts = module.split(".")
    try:
        spec = find_spec(top)
    except (ImportError, ValueError):
        return None
    if spec is None or spec.origin is None:
        return None
    place = Path(spec.origin)
    if parts:
        folder = place.parent.joinpath(*parts)
        place = folder / "__init__.py" if folder.is_dir() else folder.with_suffix(".py")
    return place if place.suffix == ".py" and place.is_file() else None


def _parameters(function: ast.FunctionDef | ast.AsyncFunctionDef) -> set[str]:
    arguments = function.args
    every = (*arguments.posonlyargs, *arguments.args, *arguments.kwonlyargs)
    return {argument.arg for argument in every}


def _shown(module: str) -> str:
    return f"{module.replace('.', '/')}.py"


__all__ = ["Refused", "own_modules", "why_refused"]
