"""``texo init`` and the bundled templates (also used by ``texo run --demo``)."""

from __future__ import annotations

import tomllib
from dataclasses import dataclass, field
from functools import cache
from importlib import resources
from importlib.resources.abc import Traversable
from pathlib import Path
from typing import Any

from texoflow.errors import TexoError
from texoflow.project import CONFIG_NAME
from texoflow.spec.agent import AgentSpec
from texoflow.spec.flow import FlowSpec
from texoflow.spec.yamlio import model_data, parse_yaml, validate

FOLDERS = ("agents", "workflows", "prompts")
GITIGNORE_LINE = ".texo/"
DEFAULT_TEMPLATE = "hello"
DEMO_TEMPLATE = "support_triage"
_META = "template.toml"


@dataclass(frozen=True)
class Template:
    """A bundled example project, as its ``template.toml`` describes it."""

    name: str
    title: str
    description: str
    flow: str
    demo_inputs: dict[str, Any] = field(default_factory=dict)
    tools: dict[str, str] = field(default_factory=dict)
    """Ready-made tools the flow uses, by name: added to texo.toml when missing."""
    pattern: str = ""
    """The agent pattern it shows; ``texoflow.advisor`` recommends templates by it."""


def _root() -> Traversable:
    return resources.files("texoflow.templates")


# The easiest first; a template that is not named here comes after these.
_ORDER = ("hello", "support_triage", "research_write", "review_loop", "folder_qa")


def _place(name: str) -> tuple[int, str]:
    return (_ORDER.index(name) if name in _ORDER else len(_ORDER), name)


def templates() -> dict[str, Template]:
    """Every bundled template, by name, the easiest first."""
    found: dict[str, Template] = {}
    for item in sorted(_root().iterdir(), key=lambda t: _place(t.name)):
        meta = item.joinpath(_META)
        if not item.is_dir() or not meta.is_file():
            continue
        data = tomllib.loads(meta.read_text(encoding="utf-8"))
        found[item.name] = Template(
            name=item.name,
            title=str(data["title"]),
            description=str(data["description"]),
            flow=str(data["flow"]),
            demo_inputs=dict(data.get("demo", {}).get("inputs", {})),
            tools={str(k): str(v) for k, v in data.get("tools", {}).items()},
            pattern=str(data.get("pattern", "")),
        )
    return found


def template(name: str) -> Template:
    known = templates()
    if name not in known:
        raise TexoError(
            f"There is no template named '{name}'.",
            f"Pick one of: {', '.join(known)} (see 'texo templates').",
            code="unknown_template",
        )
    return known[name]


def _flow(name: str) -> FlowSpec:
    info = template(name)
    file = _root().joinpath(info.name, "workflows", f"{info.flow}.flow.yaml")
    return validate(FlowSpec, parse_yaml(file.read_text(encoding="utf-8")))


def needed_inputs(name: str) -> list[str]:
    """The inputs a template's workflow does not run without."""
    inputs = _flow(name).inputs
    return [key for key, spec in inputs.items() if spec.required and spec.default is None]


@cache  # bundled files do not change while the program runs
def drawing(name: str) -> dict[str, Any]:
    """A template's steps, edges and agent colours: the Studio draws it before it is added."""
    source = _root().joinpath(template(name).name)
    flow = model_data(_flow(name))
    agents = [
        validate(AgentSpec, parse_yaml(item.read_text(encoding="utf-8")))
        for relative, item in _files(source)
        if relative.endswith(".agent.yaml")
    ]
    return {
        "nodes": flow["nodes"],
        "edges": flow.get("edges", []),
        "colors": {agent.id: agent.color for agent in agents},
        "icons": {agent.id: agent.icon for agent in agents if agent.icon},
    }


def _files(folder: Traversable, prefix: str = "") -> list[tuple[str, Traversable]]:
    out: list[tuple[str, Traversable]] = []
    for item in sorted(folder.iterdir(), key=lambda t: t.name):
        relative = f"{prefix}{item.name}"
        if item.is_dir():
            if item.name != "__pycache__":
                out.extend(_files(item, relative + "/"))
        elif item.name != _META:
            out.append((relative, item))
    return out


def project_toml(name: str) -> str:
    text = _root().joinpath("project.toml").read_text(encoding="utf-8")
    safe = "".join(c for c in name if c.isalnum() or c in "-_ .")[:60] or "texo-project"
    return text.replace("{name}", safe)


@dataclass
class Written:
    """What adding a template did."""

    created: list[str] = field(default_factory=list)
    kept: list[str] = field(default_factory=list)
    """Files that already existed and were left untouched."""


def add_template(root: Path, name: str, written: Written | None = None) -> Written:
    """Copy a template's flow, agents, prompts and test files; existing files are kept."""
    written = written or Written()
    info = template(name)
    files = _files(_root().joinpath(info.name))
    for relative, _ in files:
        _need_folder((root / relative).parent)
    for relative, item in files:
        target = root / relative
        if target.exists() or target.is_symlink():  # never write through a link
            written.kept.append(relative)
            continue
        _stay_inside(root, target)  # before mkdir, which would follow a linked folder
        target.parent.mkdir(parents=True, exist_ok=True)
        try:
            with target.open("xb") as file:  # fails if the file appeared meanwhile
                file.write(item.read_bytes())
        except FileExistsError:
            written.kept.append(relative)
            continue
        written.created.append(relative)
    _add_tools(root, info, written)
    return written


def _add_tools(root: Path, info: Template, written: Written) -> None:
    """Register the template's ready-made tools in texo.toml, unless a tool has that name."""
    if not info.tools:
        return
    config = root / CONFIG_NAME
    if config.is_symlink() or not config.is_file():
        names = ", ".join(info.tools)
        written.kept.append(f"{CONFIG_NAME} (add the tools {names} yourself)")
        return
    try:
        text = config.read_text(encoding="utf-8-sig")
        present = tomllib.loads(text).get("tools", {})
    except (OSError, ValueError, RecursionError):
        written.kept.append(f"{CONFIG_NAME} (could not be read; add the tools yourself)")
        return
    missing = {n: f for n, f in info.tools.items() if n not in present}
    if not missing:
        return
    joiner = "" if text.endswith("\n") else "\n"
    blocks = "\n".join(f'[tools.{n}]\nfunction = "{f}"\n' for n, f in missing.items())
    added = f"{joiner}\n# Added by the {info.title} template.\n{blocks}"
    try:
        tomllib.loads(text + added)
    except ValueError:  # written another way, like tools = {}, it takes no more tables
        written.kept.append(f"{CONFIG_NAME} (add the tools {', '.join(missing)} yourself)")
        return
    with config.open("a", encoding="utf-8", newline="") as file:
        file.write(added)
    written.created.append(f"{CONFIG_NAME} (added {', '.join(missing)})")


def _need_folder(folder: Path) -> None:
    """Refuse, before anything is written, where a file is in the way of a folder."""
    for path in (folder, *folder.parents):
        if path.is_dir():
            return
        if path.exists():
            raise TexoError(
                f"{path.as_posix()} is a file, and a folder is needed there.",
                "Rename the file, or choose another folder.",
                code="not_a_folder",
            )


def _stay_inside(root: Path, target: Path) -> None:
    if not target.parent.resolve().is_relative_to(root.resolve()):
        raise TexoError(
            f"{target.parent.name}/ links to a folder outside the project.",
            "Replace the link with a normal folder.",
            code="path_outside",
        )


def init_project(root: Path, template_name: str | None = DEFAULT_TEMPLATE) -> Written:
    """Set up a project in ``root``: texo.toml, folders, .gitignore line and a template.

    Never overwrites: files that already exist are listed in ``kept``.
    """
    if template_name is not None:
        template(template_name)  # fail before writing anything
    for folder in FOLDERS:
        _need_folder(root / folder)
    root.mkdir(parents=True, exist_ok=True)
    written = Written()
    config = root / CONFIG_NAME
    if config.exists() or config.is_symlink():
        written.kept.append(CONFIG_NAME)
    else:
        config.write_text(project_toml(root.resolve().name), encoding="utf-8")
        written.created.append(CONFIG_NAME)
    for folder in FOLDERS:
        (root / folder).mkdir(exist_ok=True)
    _ignore_history(root, written)
    if template_name is not None:
        add_template(root, template_name, written)
    return written


def _ignore_history(root: Path, written: Written) -> None:
    """Keep run history (inputs and outputs) out of git."""
    ignore = root / ".gitignore"
    if ignore.is_symlink():
        written.kept.append(".gitignore (a link; add .texo/ yourself)")
        return
    try:
        text = ignore.read_text(encoding="utf-8") if ignore.exists() else ""
    except (UnicodeDecodeError, OSError):  # PowerShell's ">" writes UTF-16
        written.kept.append(".gitignore (not UTF-8 text; add .texo/ yourself)")
        return
    lines = {line.strip() for line in text.splitlines()}
    if GITIGNORE_LINE in lines or ".texo" in lines:
        return
    joiner = "" if not text or text.endswith("\n") else "\n"
    with ignore.open("a", encoding="utf-8", newline="") as file:  # the lines there stay as they are
        file.write(f"{joiner}# Texo Flow run history\n{GITIGNORE_LINE}\n")
    written.created.append(".gitignore" if not text else ".gitignore (one line added)")


__all__ = [
    "DEFAULT_TEMPLATE",
    "DEMO_TEMPLATE",
    "Template",
    "Written",
    "add_template",
    "init_project",
    "needed_inputs",
    "project_toml",
    "template",
    "templates",
]
