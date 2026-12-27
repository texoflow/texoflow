"""Copies helper functions out of ``texoflow.export.parts``, with everything they use.

The parts are read as text, never run. A name that a part imports from Texo Flow is copied too,
from the module it comes from, so an exported file never needs Texo Flow itself.
"""

from __future__ import annotations

import ast
from collections.abc import Iterable
from dataclasses import dataclass, field
from functools import cache
from importlib.resources import files

PARTS = "texoflow.export.parts"


@dataclass(frozen=True)
class Definition:
    """One function, class or constant of a part."""

    module: str
    position: int
    text: str
    needs: frozenset[str]
    """Every name it uses, wherever that comes from."""
    needs_at_once: frozenset[str]
    """Those it uses while the file is being read (decorators, base classes, defaults), so they
    have to stand above it."""


@dataclass(frozen=True)
class Module:
    """A part, taken apart."""

    name: str
    definitions: dict[str, Definition]
    imports: dict[str, str]
    """Name in this module -> the line that imports it (standard library and packages)."""
    own: dict[str, tuple[str, str]]
    """Name in this module -> (Texo Flow module, name there)."""


@dataclass
class Copied:
    """Definitions to write into a file, and the import lines they need."""

    definitions: dict[str, Definition] = field(default_factory=dict)
    imports: set[str] = field(default_factory=set)


def _names(nodes: Iterable[ast.AST | None]) -> frozenset[str]:
    return frozenset(
        inner.id
        for node in nodes
        if node is not None
        for inner in ast.walk(node)
        if isinstance(inner, ast.Name)
    )


def _at_once(node: ast.stmt) -> frozenset[str]:
    """The names that must exist when Python reads this definition, not only when it is used."""
    if isinstance(node, ast.FunctionDef | ast.AsyncFunctionDef):
        return _names([*node.decorator_list, *node.args.defaults, *node.args.kw_defaults])
    if isinstance(node, ast.ClassDef):
        inside = [
            part.value if isinstance(part, ast.Assign | ast.AnnAssign) else None
            for part in node.body
        ]
        return _names([*node.decorator_list, *node.bases, *inside])
    if isinstance(node, ast.Assign | ast.AnnAssign):
        return _names([node.value])
    return frozenset()


def _defined(node: ast.stmt) -> str | None:
    if isinstance(node, ast.FunctionDef | ast.AsyncFunctionDef | ast.ClassDef):
        return node.name
    target = node.targets[0] if isinstance(node, ast.Assign) else None
    if isinstance(node, ast.AnnAssign):
        target = node.target
    return target.id if isinstance(target, ast.Name) else None


def _one_by_one(node: ast.stmt) -> list[ast.stmt]:
    """``A, B = 1, 2`` as two statements, so that a file gets only the one it needs."""
    if isinstance(node, ast.Assign) and isinstance(node.value, ast.Tuple):
        [target] = node.targets
        if isinstance(target, ast.Tuple):
            pairs = zip(target.elts, node.value.elts, strict=True)
            return [ast.copy_location(ast.Assign([name], value), node) for name, value in pairs]
    return [node]


def _import_lines(node: ast.Import | ast.ImportFrom) -> dict[str, str]:
    lines = {}
    for alias in node.names:
        name = alias.name + (f" as {alias.asname}" if alias.asname else "")
        bound = alias.asname or alias.name.split(".")[0]
        if isinstance(node, ast.ImportFrom):
            lines[bound] = f"from {node.module} import {name}"
        else:
            lines[bound] = f"import {name}"
    return lines


@cache
def read_module(name: str) -> Module:
    """A module of Texo Flow as text: its definitions, and where its other names come from."""
    package, _, last = name.rpartition(".")
    text = files(package).joinpath(f"{last}.py").read_text(encoding="utf-8")
    lines = text.splitlines()
    module = Module(name, {}, {}, {})
    body = [part for node in ast.parse(text).body for part in _one_by_one(node)]
    for position, node in enumerate(body):
        if isinstance(node, ast.ImportFrom) and (node.module or "").startswith("texoflow"):
            for alias in node.names:
                module.own[alias.asname or alias.name] = (node.module or "", alias.name)
        elif isinstance(node, ast.Import | ast.ImportFrom):
            module.imports.update(_import_lines(node))
        elif defined := _defined(node):
            first = min([node.lineno, *(d.lineno for d in getattr(node, "decorator_list", []))])
            while lines[first - 2].startswith("# ") and not lines[first - 2].startswith("# ---"):
                first -= 1  # the comment above it
            last_line = node.end_lineno or node.lineno
            after = body[position + 1] if position + 1 < len(body) else None
            if (
                isinstance(node, ast.Assign | ast.AnnAssign)
                and isinstance(after, ast.Expr)
                and isinstance(after.value, ast.Constant)
            ):
                last_line = after.end_lineno or last_line  # the text that explains it
            copied = "\n".join(lines[first - 1 : last_line])
            shares_its_line = any(
                other is not node and getattr(other, "lineno", 0) == node.lineno
                for other in body[max(position - 1, 0) : position + 2]
            )
            if shares_its_line and isinstance(node, ast.Assign):  # one of ``_one_by_one``
                copied = f"{defined} = {ast.get_source_segment(text, node.value)}"
            module.definitions[defined] = Definition(
                module=name,
                position=position,
                text=copied,
                needs=_names([node]),
                needs_at_once=_at_once(node),
            )
    return module


class Parts:
    """The parts one exported file may use: for its SDK, and for the kind of agents it has."""

    def __init__(self, modules: Iterable[str]) -> None:
        self.modules = [read_module(f"{PARTS}.{name}") for name in modules]

    def find(self, name: str) -> tuple[Module, Definition] | None:
        """The first of these parts that defines ``name``."""
        for module in self.modules:
            if name in module.definitions:
                return module, module.definitions[name]
        return None

    def names(self) -> frozenset[str]:
        """Every name a part defines or imports. A step must not get one of these."""
        found: set[str] = set()
        for module in self.modules:
            found |= {*module.definitions, *module.imports, *module.own}
        # And what comes along from other modules of Texo Flow.
        return frozenset(found) | self.copy(found).definitions.keys()

    def copy(self, names: Iterable[str]) -> Copied:
        """These definitions and, step by step, all they use."""
        copied = Copied()
        waiting: list[tuple[str, Module | None]] = [(name, None) for name in sorted(names)]
        while waiting:
            name, user = waiting.pop()
            users = [user] if user is not None else self.modules
            for module in users:
                if name in module.imports:
                    copied.imports.add(module.imports[name])
                    break
                found = self._look_up(name, module)
                if found is None:
                    continue  # a parameter, a local variable or something built in
                place, definition = found
                known = copied.definitions.get(name)
                if known is None:
                    copied.definitions[name] = definition
                    waiting += [(needed, place) for needed in sorted(definition.needs)]
                elif known is not definition:
                    raise ValueError(f"Two parts define '{name}': {known.module}, {place.name}.")
                break
        return copied

    def _look_up(self, name: str, user: Module) -> tuple[Module, Definition] | None:
        """What ``name`` means inside a module: its own definition, or one it imports."""
        if name in user.definitions:
            return user, user.definitions[name]
        if name not in user.own:
            return None
        place, there = user.own[name]
        if place.startswith(PARTS):  # the part that this file uses in its place
            return self.find(there)
        module = read_module(place)
        return module, module.definitions[there]
