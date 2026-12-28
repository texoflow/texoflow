"""Puts an exported file together: header, imports, constants, the workflow, the helpers."""

from __future__ import annotations

import ast
import sys
from collections.abc import Iterable, Mapping
from dataclasses import dataclass
from pathlib import Path, PurePosixPath

from texoflow._version import __version__
from texoflow.errors import SpecError
from texoflow.export.check import (
    TEMPLATE_LIMITS,
    Loss,
    every_agent,
    every_step,
    losses,
    reasons_to_stop,
)
from texoflow.export.code import (
    INDENT,
    Code,
    Expression,
    Names,
    Text,
    call,
    docstring,
    flat,
    lay_out,
    literal,
    mapping,
    one_line,
    quoted,
    wrapped,
)
from texoflow.export.flow import FlowWriter
from texoflow.export.material import Material, assignment, schema_for_checking
from texoflow.export.source import Copied, Definition, Parts
from texoflow.export.targets import Target, target_named
from texoflow.export.values import Notes, Value, certain
from texoflow.spec.fields import FieldSpec, object_of
from texoflow.spec.nodes import HumanApprovalNode
from texoflow.workflow import Workflow

_OWN_NAMES = (
    "run",
    "main",
    "models",
    "limit",
    "approver",
    "open_models",
    "given",
    "parser",
    "outputs",
)
_OWN_IMPORTS = {
    "Any": "from typing import Any",
    "AsyncIterator": "from collections.abc import AsyncIterator",
    "Path": "from pathlib import Path",
    "argparse": "import argparse",
    "asynccontextmanager": "from contextlib import asynccontextmanager",
    "asyncio": "import asyncio",
    "json": "import json",
    "os": "import os",
    "partial": "from functools import partial",
    "sys": "import sys",
}
_STARTS_WITH = {"import os", "import sys"}
_START = """\
import os
import sys

# Installed modules come first, as in Texo Flow: no file next to this one takes their place.
if __name__ == "__main__" and os.path.realpath(sys.path[0]) == os.path.dirname(
    os.path.realpath(__file__)
):
    del sys.path[0]"""
_LOADING = ("FromText", "OwnModules")
"""The parts that must stand before the project's own modules are imported."""
MARK = "Written by Texo Flow"
"""Stands in the docstring of every exported file: only such files are ever replaced."""
_PACKAGES = {"httpx2": "httpx2>=2,<3", "jinja2": "jinja2>=3.1.6,<4"}
_HINTS = {
    "string": "str", "number": "float", "integer": "int", "boolean": "bool",
    "array": "list[Any]", "object": "dict[str, Any]", "any": "Any",
}  # fmt: skip


@dataclass(frozen=True)
class Exported:
    """A workflow as a Python file of its own."""

    text: str
    path: Path
    """Where the file has to lie: it finds the project's own modules and folders from there."""
    target: Target
    losses: tuple[Loss, ...]
    packages: tuple[str, ...]
    """What to install for it, as pip writes it."""
    environment: Mapping[str, str]
    """The environment variables it reads keys from, and what each is for."""
    modules: frozenset[str]
    """The modules it imports, by the first part of their names."""
    commands: tuple[str, ...]
    """How to install what it needs, and run it."""
    beside: tuple[str, ...]
    """What of the project it needs next to it, if it lies outside the project."""


def default_path(workflow: Workflow, target: str) -> Path:
    """In the project folder, where the file finds the project's own modules."""
    return workflow.project.root / f"{workflow.name}_{target}.py"


def export_workflow(workflow: Workflow, target: str, path: Path | None = None) -> Exported:
    """The workflow as ordinary Python for one SDK. Nothing is written to disk.

    Raises ``SpecError`` with every reason why this workflow cannot be exported to this target.
    """
    chosen = target_named(target)
    if reasons := reasons_to_stop(workflow, chosen):
        raise SpecError(reasons)
    place = path or default_path(workflow, chosen.name)
    place = place.parent.resolve() / place.name  # not through a link of that name
    known: Notes | None = None
    for _ in range(len(list(every_step(workflow.plan))) + 3):
        writer = _FileWriter(workflow, chosen, place, known)
        body = writer.write()
        if writer.notes == known:
            break
        known = writer.notes
    else:  # pragma: no cover - each time around, at least one step less is needed
        raise RuntimeError("The export did not come to an end.")
    return writer.finish(body)


class _FileWriter:
    """Writes one file. Made anew for every attempt, since names are given out in order."""

    def __init__(self, workflow: Workflow, target: Target, path: Path, known: Notes | None) -> None:
        self.workflow = workflow
        self.target = target
        self.path = path
        agents = [agent for _, agent in every_agent(workflow)]
        with_tools = any(agent.tools or agent.delegates for agent in agents)
        self.parts = Parts(
            [
                "common",
                target.part,
                f"{target.part}_tools",
                "tool_calls",
                "questions",
                "tools",
                "tool_agents" if with_tools else "agents",
                "routing",
                "approval",
                "templates",
                "files",
                "web",
                "modules",
            ]
        )
        self.names = Names({*self.parts.names(), *_OWN_NAMES, *_OWN_IMPORTS})
        self.material = Material(workflow.runtime, target, self.names, with_tools)
        self.time_limit = workflow.spec.limits.timeout_s
        self.asks = any(
            isinstance(node.spec, HumanApprovalNode) for node in every_step(workflow.plan)
        )
        self.flow = FlowWriter(
            self.material, workflow.spec.permissions, known=known, time_limit=self.time_limit
        )
        self.inputs = {name: self.names.argument(name) for name in workflow.spec.inputs}

    @property
    def notes(self) -> Notes:
        return self.flow.notes

    # ------------------------------------------------------------ the workflow

    def write(self) -> list[str]:
        """``run()``: the inputs, the connections, the steps."""
        spec = self.workflow.spec
        values = {
            name: Value(Code(self.inputs[name]), certain(field))
            for name, field in spec.inputs.items()
        }
        whole = Value(
            mapping((name, value.expression) for name, value in values.items()),
            object_of(dict(spec.inputs)),
            values,
        )
        around = self._around()
        inner = INDENT * 2 if around else INDENT
        steps = self.flow.body(self.workflow.plan, whole, inner, self.workflow.spec.outputs)
        # Which models there are is only known now.
        around = self._around()
        lines = [*self._signature(), *self._checked_inputs()]
        if around:
            lines.append(f"{INDENT}async with {around}:")
        elif inner != INDENT:  # pragma: no cover - a time limit or a model was seen before
            raise RuntimeError("The workflow lost its models while it was written.")
        return _spaced([*lines, *steps])

    def _around(self) -> str:
        """What a run happens in: connections to the models, and the time limit."""
        parts = []
        if any(node.model or node.agent or node.agents for node in every_step(self.workflow.plan)):
            parts.append("open_models() as models")
        if self.time_limit is not None:
            named = " as limit" if self.asks else ""
            parts.append(f"asyncio.timeout({self.time_limit:g}){named}")
        return ", ".join(parts)

    def _signature(self) -> list[str]:
        """The first lines of ``run``: the inputs with their types and defaults, and a docstring."""
        spec = self.workflow.spec
        parameters = []
        for name, field in spec.inputs.items():
            hint = _HINTS[field.kind]
            default = ""
            if isinstance(field.default, list | dict):
                default = " = None"  # filled in below: a default object would be shared
            elif field.default is not None or not field.required:
                default = f" = {flat(literal(field.default))}"
            if default == " = None" and hint != "Any":
                hint += " | None"
            parameters.append(f"{self.inputs[name]}: {hint}{default}")
        if self.asks:
            parameters.append("approver: Approver | None = None")
        text = one_line(spec.description) if spec.description else f"The workflow {spec.name}."
        about = docstring(wrapped(text, 92), INDENT)
        if not parameters:
            return ["async def run() -> dict[str, Any]:", *about]
        line = f"async def run(*, {', '.join(parameters)}) -> dict[str, Any]:"
        if len(line) <= 100:
            return [line, *about]
        inside = [f"{INDENT}{parameter}," for parameter in ("*", *parameters)]
        return ["async def run(", *inside, ") -> dict[str, Any]:", *about]

    def _checked_inputs(self) -> list[str]:
        """Inputs are checked. Null stands for an optional one that is left out: it has its default."""
        lines = []
        for name, field in self.workflow.spec.inputs.items():
            variable = self.inputs[name]
            value: Expression = Code(variable)
            null_is_default = field.default is not None and (
                not field.required or isinstance(field.default, list | dict)
            )
            if null_is_default:
                value = call("or_default", value, literal(field.default))
            if field.kind == "any":
                if null_is_default:
                    lines.append(assignment(variable, value, INDENT))
                continue
            what = Text(f"The input '{name}'")
            value = call("of_type", value, Text(field.kind), what)
            if field.enum is not None or field.items is not None or field.properties is not None:
                schema = schema_for_checking(field.model_copy(update={"default": None}))
                constant = self.material.constant(f"{name}_input", literal(schema))
                value = call("fitting", value, constant, what)
            deeper = INDENT
            if field.default is None and not field.required:
                lines.append(f"{INDENT}if {variable} is not None:")
                deeper = INDENT * 2
            lines.append(assignment(variable, value, deeper))
        return lines

    # ------------------------------------------------------------ the other parts

    def _connections(self) -> list[str]:
        """``open_models()``."""
        connections, models = self.material.clients()
        if not models:
            return []
        lines = [
            "@asynccontextmanager",
            "async def open_models() -> AsyncIterator[dict[str, Model]]:",
            f'{INDENT}"""The models of this workflow, connected for one run."""',
            *self.material.guards(INDENT),
        ]
        if len(connections) == 1:
            [(variable, client)] = connections
            lines.append(
                lay_out(client, indent=INDENT, before="async with ", after=f" as {variable}:")
            )
        else:
            lines.append(f"{INDENT}async with (")
            lines += [
                lay_out(client, indent=INDENT * 2, after=f" as {variable},")
                for variable, client in connections
            ]
            lines.append(f"{INDENT}):")
        table = mapping(models)
        lines.append(lay_out(table, indent=INDENT * 2, before="yield "))
        return lines

    def _main(self) -> list[str]:
        """``main()``: the inputs from the command line, the outputs as JSON."""
        spec = self.workflow.spec
        about = _for_argparse(spec.description or f"The workflow {spec.name}.")
        no_help = Code("False") if "help" in spec.inputs else None
        parser = call("argparse.ArgumentParser", description=Text(about), add_help=no_help)
        lines = [
            "def main() -> None:",
            f'{INDENT}"""Run the workflow with inputs from the command line."""',
        ]
        if spec.inputs:
            lines.append(assignment("parser", parser, INDENT))
        lines += [self._argument(name, field) for name, field in spec.inputs.items()]
        if spec.inputs:
            lines.append(f"{INDENT}given = vars(parser.parse_args())")
        errors = "(StepFailed, Stopped)" if self.asks else "StepFailed"
        lines += [
            f"{INDENT}try:",
            f"{INDENT * 2}outputs = asyncio.run(run({'**given' if spec.inputs else ''}))",
            f"{INDENT}except {errors} as error:",
            f'{INDENT * 2}raise SystemExit(f"error: {{error}}") from None',
        ]
        if self.time_limit is not None:
            late = call("SystemExit", Text("error: The workflow did not end in time."))
            lines += [
                f"{INDENT}except TimeoutError:",
                lay_out(late, indent=INDENT * 2, before="raise ", after=" from None"),
            ]
        return [
            *lines,
            f'{INDENT}sys.stdout.reconfigure(encoding="utf-8")  # any language, on every computer',
            f"{INDENT}print(json.dumps(outputs, ensure_ascii=False, indent=2))",
        ]

    def _argument(self, name: str, field: FieldSpec) -> str:
        """One input as an option of the command line."""
        variable = self.inputs[name]
        text = field.kind == "string"
        about = _for_argparse(field.description or "")
        if not text:
            about = f"{about} (as JSON)".strip()
        required = field.required and field.default is None
        only_text = field.enum is not None and all(isinstance(v, str) for v in field.enum)
        default = field.default if not isinstance(field.default, list | dict) else None
        return lay_out(
            call(
                "parser.add_argument",
                Text(f"--{name}"),
                dest=Text(variable) if variable != name else None,
                type=None if text else Code("json.loads"),
                choices=literal(field.enum) if text and only_text else None,
                required=Code("True") if required else None,
                default=literal(default) if default is not None else None,
                help=Text(about) if about else None,
            ),
            indent=INDENT,
        )

    # ------------------------------------------------------------ the whole file

    def finish(self, body: list[str]) -> Exported:
        """The file as text, with the helpers it needs and nothing else."""
        connections = self._connections()
        main = self._main()
        checks = [
            lay_out(call("only_from", Text(module), Text(file)))
            for module, file in sorted(self.material.modules.items())
        ]
        constants = [*(["\n".join(checks)] if checks else []), *self.material.constants]
        written = "\n".join(["", *constants, *connections, *body, *main])
        used = _names_in(ast.parse(written))
        needs_path = bool(self.material.modules)
        if needs_path:
            used |= {*_LOADING}
        copied = self.parts.copy(used)
        early = _needed_at_once(ast.parse("\n".join(constants)), copied)
        order = {module.name: index for index, module in enumerate(self.parts.modules)}
        definitions = sorted(
            copied.definitions.items(),
            key=lambda item: (order.get(item[1].module, -1), item[1].module, item[1].position),
        )
        below = [(name, d) for name, d in definitions if name not in early]
        above = _in_order([(name, d) for name, d in definitions if name in early])

        at_top = self._at_top(copied)
        above = [(name, d) for name, d in above if name not in {"ROOT", *_LOADING}]
        below = [(name, d) for name, d in below if name not in {"ROOT", *_LOADING}]

        everything = "\n".join([written, *at_top, *(d.text for _, d in definitions)])
        names = _names_in(ast.parse(everything))
        lines = {line for name, line in _OWN_IMPORTS.items() if name in names} | copied.imports
        own = [
            f"from {module} import {function}" + (f" as {name}" if name != function else "")
            for name, (module, function) in self.material.imports.items()
        ]
        packages = self._packages(copied.imports)
        left_out = tuple(losses(self.workflow, self.target))
        if "render" in copied.definitions:
            left_out = (*left_out, TEMPLATE_LIMITS)
        uses_files = "_may_use" in copied.definitions
        if uses_files:
            left_out = (*left_out, *self._own_folder())

        commands = self._commands(packages)
        beside = self._beside(uses_files)

        sections = [
            "\n".join(self._header(commands, beside, left_out)),
            "from __future__ import annotations",
            _START,
            _import_block(lines - _STARTS_WITH, [] if needs_path else own),
        ]
        if at_top:
            sections.append("\n".join(at_top))
        if needs_path:
            sections.append("\n".join(f"{line}  # noqa: E402" for line in sorted(own)))
        text = "\n\n".join(section for section in sections if section)
        first = [*_texts(above), *constants]
        text += _section("Prompts, agents and tools", first)
        workflow = ["\n".join(part) for part in (connections, body) if part]
        text += _section("The workflow", workflow, after=first[-1] if first else "")
        text += _section("Helpers", _texts(below), after=workflow[-1])
        text += "\n\n\n" + "\n".join(main)
        text += '\n\n\nif __name__ == "__main__":\n    main()\n'
        ast.parse(text)  # a file that is not Python is never given out
        return Exported(
            text=text,
            path=self.path,
            target=self.target,
            losses=left_out,
            packages=packages,
            environment=dict(self.material.environment),
            modules=frozenset(line.split()[1].partition(".")[0] for line in lines),
            commands=commands,
            beside=beside,
        )

    def _at_top(self, copied: Copied) -> list[str]:
        """What has to stand before the project's own modules are imported."""
        modules = self.material.modules
        if not modules:
            return [f"ROOT = {self._root()}"] if "ROOT" in copied.definitions else []
        return [
            f"ROOT = {self._root()}",
            "sys.path.append(str(ROOT))  # the project's own modules, last of all",
            *(f"\n\n{copied.definitions[name].text}" for name in _LOADING),
            "\n\nsys.meta_path.insert(sys.meta_path.index(PathFinder), OwnModules())",
        ]

    def _own_folder(self) -> Iterable[Loss]:
        """Outside the project, "the project folder" is whatever folder the file lies in."""
        if not self.path.is_relative_to(self._project_root()):
            yield Loss(
                "own_folder",
                "The project folder as the only place for files",
                "This file lies outside the project. What the workflow may read and write in the "
                "project folder, it may now read and write in the folder where this file lies.",
            )

    def _project_root(self) -> Path:
        return self.workflow.project.root.resolve()

    def _root(self) -> str:
        """The project folder, seen from the file."""
        here = "Path(__file__).resolve()"
        try:
            depth = len(self.path.parent.relative_to(self._project_root()).parts)
        except ValueError:  # outside the project: the project's files have to come along
            depth = 0
        return f"{here}.parents[{depth}]" if depth else f"{here}.parent"

    def _packages(self, imports: Iterable[str]) -> tuple[str, ...]:
        found = [self.target.package] if self.material.models else []
        for name, package in _PACKAGES.items():
            if any(line.split()[1].split(".")[0] == name for line in imports):
                found.append(package)
        return tuple(found)

    def _commands(self, packages: tuple[str, ...]) -> tuple[str, ...]:
        """How to install what the file needs, and run it."""
        install = f"pip install {' '.join(quoted(package) for package in packages)}"
        needed = [
            f" --{name} ..."
            for name, field in self.workflow.spec.inputs.items()
            if field.required and field.default is None
        ]
        run = f"python {one_line(self.path.name)}{''.join(needed)}"
        return (install, run) if packages else (run,)

    def _beside(self, uses_files: bool) -> tuple[str, ...]:
        """What has to come along to a place outside the project."""
        if self.path.is_relative_to(self._project_root()):
            return ()
        found = sorted(self.material.modules.values())
        return (*found, *(["the project files it works with"] if uses_files else []))

    def _header(
        self, commands: tuple[str, ...], beside: tuple[str, ...], left_out: tuple[Loss, ...]
    ) -> list[str]:
        """The docstring: what this is, how to run it, and what it does not do."""
        spec = self.workflow.spec
        about = f"{spec.name}: {one_line(spec.description)}" if spec.description else spec.name
        source = self.workflow.path
        where = ""
        if source is not None:
            root = self._project_root()
            shown = PurePosixPath(source.name)
            if source.resolve().is_relative_to(root):
                shown = PurePosixPath(source.resolve().relative_to(root).as_posix())
            where = f" from {one_line(str(shown))}"
        lines = [
            *wrapped(about, 97),
            "",
            *wrapped(
                f"{MARK} {__version__}{where}. This file is yours: it runs without "
                "Texo Flow, and Texo Flow never reads it back.",
                97,
            ),
            "",
        ]
        lines += [f"    {command}" for command in commands]
        if beside:
            lines += ["", *wrapped(f"Needed next to this file: {', '.join(beside)}.", 97)]
        if self.material.environment:
            lines += ["", "Keys come from environment variables:"]
            lines += [
                one_line(f"- {name}: {what}") for name, what in self.material.environment.items()
            ]
        lines += ["", "Texo Flow does more for a run than this file:"]
        for loss in left_out:
            first, *rest = wrapped(one_line(f"- {loss.title}. {loss.detail}"), 95)
            lines += [first, *(f"  {line}" for line in rest)]
        return docstring(lines)


# ---------------------------------------------------------------- small helpers


def _names_in(tree: ast.AST) -> set[str]:
    return {node.id for node in ast.walk(tree) if isinstance(node, ast.Name)}


def _needed_at_once(constants: ast.Module, copied: Copied) -> set[str]:
    """What has to stand above the constants: all that is used while the file is being read."""
    waiting = [name for name in _names_in(constants) if name in copied.definitions]
    found: set[str] = set()
    while waiting:
        name = waiting.pop()
        if name not in found:
            found.add(name)
            needs = copied.definitions[name].needs_at_once
            waiting += [needed for needed in needs if needed in copied.definitions]
    return found


def _in_order(definitions: list[tuple[str, Definition]]) -> list[tuple[str, Definition]]:
    """Definitions so that each stands below those it uses while the file is being read."""
    done: list[tuple[str, Definition]] = []
    waiting = list(definitions)
    names = {name for name, _ in definitions}
    while waiting:
        placed = {name for name, _ in done}
        ready = [
            (name, definition)
            for name, definition in waiting
            if not (definition.needs_at_once & names) - placed - {name}
        ]
        if not ready:
            raise ValueError("Parts need each other while the file is being read.")
        done += ready
        waiting = [item for item in waiting if item not in ready]
    return done


def _texts(definitions: list[tuple[str, Definition]]) -> list[str]:
    return [definition.text for _, definition in definitions]


def _is_block(text: str) -> bool:
    """A function or class, which stands apart from what is around it."""
    return text.startswith(("def ", "async def ", "class ", "@"))


def _section(title: str, texts: list[str], *, after: str = "") -> str:
    """Some definitions under a heading. ``after``: the definition above the heading."""
    if not texts:
        return ""
    gap = "\n\n\n" if _is_block(after) else "\n\n"
    out = f"{gap}# ---------------------------------------------------------------- {title}\n"
    before = ""
    for text in texts:
        apart = _is_block(text) or _is_block(before)
        gap = "\n\n" if apart and before else "\n"
        if not before:
            gap = "\n\n" if _is_block(text) else "\n"
        elif not apart and ("\n" in text or "\n" in before):
            gap = "\n"
        elif not apart:
            gap = ""
        out += gap + text + "\n"
        before = text
    return out.removesuffix("\n")


def _import_block(lines: Iterable[str], own: list[str]) -> str:
    """Imports in the usual order: Python's own, packages, the project's."""
    groups: list[list[str]] = [[], [], []]
    for line in {*lines, *own}:
        module = line.split()[1].split(".")[0]
        place = 0 if module in sys.stdlib_module_names else 1
        groups[2 if line in own else place].append(line)
    return "\n\n".join(_merged(group) for group in groups if group)


def _merged(lines: list[str]) -> str:
    """``import x`` first, then one line for each module names are taken from."""
    plain = sorted(line for line in lines if line.startswith("import "))
    taken: dict[str, list[str]] = {}
    for line in lines:
        if line.startswith("from "):
            _, module, _, names = line.split(maxsplit=3)
            taken.setdefault(module, []).append(names)
    parts = [_import_line(module, names) for module, names in sorted(taken.items())]
    return "\n".join([*plain, *parts])


def _import_line(module: str, names: list[str]) -> str:
    """``from module import a, b``."""

    def place(name: str) -> tuple[int, str]:
        kind = 0 if name.split(maxsplit=1)[0].isupper() else 1 if name[0].isupper() else 2
        return kind, name

    ordered = sorted(names, key=place)
    line = f"from {module} import {', '.join(ordered)}"
    if len(line) <= 100:
        return line
    inside = "\n".join(f"{INDENT}{name}," for name in ordered)
    return f"from {module} import (\n{inside}\n)"


def _spaced(lines: list[str]) -> list[str]:
    """Blank lines around functions inside the workflow, and nowhere twice."""
    out: list[str] = []
    for line in lines:
        before = out[-1] if out else ""
        inner = line.lstrip().startswith("async def ")
        if inner and before and not before.lstrip().startswith(("async def ", "#")):
            out.append("")
        if line or before:
            out.append(line)
    return out


def _for_argparse(text: str) -> str:
    """A text argparse can show: it reads ``%`` as the start of a placeholder."""
    return one_line(text).replace("%", "%%")
