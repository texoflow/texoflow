"""The project's files as the Studio sees them.

Reads and writes go through the same models as ``texo lint`` and ``run()``. Existing files are
found by comparing names with the folder listing, so a request can never point at another path.
"""

from __future__ import annotations

import contextlib
import hashlib
import threading
from collections.abc import Iterator, Mapping
from dataclasses import dataclass
from itertools import zip_longest
from pathlib import Path
from typing import Any

from texoflow._version import __version__
from texoflow.cli.scaffold import Written, add_template
from texoflow.compile import CompileResult, compile_document, compile_flow
from texoflow.compile.score import determinism
from texoflow.errors import Diagnostic, SpecError, TexoError
from texoflow.export.targets import TARGETS
from texoflow.project import Project
from texoflow.skills import skill_names
from texoflow.spec.agent import AgentBody, AgentSpec
from texoflow.spec.common import check_identifier
from texoflow.spec.flow import FlowSpec
from texoflow.spec.layout import Layout
from texoflow.spec.nodes import AgentNode, LoopNode, MapNode, RouterNode
from texoflow.spec.yamlio import (
    AGENT_SUFFIX,
    BUSY_READ_S,
    FLOW_SUFFIX,
    LAYOUT_SUFFIX,
    MAX_FILE_BYTES,
    Document,
    atomic_write,
    load_layout,
    model_data,
    new_document,
    parse_yaml,
    read_text,
    save_layout,
    to_plain,
    validate,
    when_free,
)
from texoflow.studio.kept import KeptFiles


@dataclass(frozen=True)
class _Kind:
    """One kind of YAML file the Studio edits."""

    what: str
    folder: str
    suffix: str
    model: type[FlowSpec] | type[AgentSpec]


_FLOW = _Kind("workflow", "workflows", FLOW_SUFFIX, FlowSpec)
_AGENT = _Kind("agent", "agents", AGENT_SUFFIX, AgentSpec)


class ConflictError(TexoError):
    """The file changed on disk after the editor loaded it."""


class NotFoundError(TexoError):
    """No such flow, agent, template or run."""


class Workspace:
    """One project folder. Every request looks at the files again: people edit them by hand too."""

    def __init__(self, root: Path) -> None:
        self.root = Path(root).resolve()
        self._writing = threading.Lock()  # handlers run in worker threads
        self._kept = KeptFiles()

    def project(self) -> Project:
        """The project, with nothing of it shared: for runs."""
        return Project.load(self.root)

    def _project_to_check(self) -> Project:
        """The project for finding problems, which changes nothing in it."""
        project = self.project()
        project.read_agent = self._kept.agent
        return project

    # ------------------------------------------------------------ overview

    def overview(self) -> dict[str, Any]:
        """The project's name, models, tools and limits. Never a secret, nor its name."""
        base: dict[str, Any] = {
            "version": __version__,
            "folder": self.root.name,
            "export_targets": [{"name": t.name, "title": t.title} for t in TARGETS.values()],
        }
        try:
            project = self.project()
            config = project.config
        except SpecError as exc:
            return {
                **base,
                "name": self.root.name,
                "models": [],
                "tools": [],
                "servers": [],
                "skills": [],
                "limits": {},
                "diagnostics": self._diagnostics(exc.diagnostics),
            }
        return {
            **base,
            "name": config.project.name,
            "models": [{"alias": alias, "target": t} for alias, t in config.models.items()],
            "tools": [
                {
                    "name": name,
                    "description": _description(project, name),
                    "server": tool.server,
                    "untrusted": tool.output_trust == "untrusted",
                    "reads_private": tool.reads_private,
                    "outbound": tool.outbound,
                }
                for name, tool in config.tools.items()
            ],
            "servers": _servers(project),
            "skills": [_skill(project, name) for name in skill_names(self.root)],
            "limits": config.limits.model_dump(mode="json", exclude_none=True),
            "diagnostics": [],
        }

    # --------------------------------------------------------------- flows

    def flows(self) -> list[dict[str, Any]]:
        """Every workflow file, with the problem of one that cannot be read."""
        found = []
        for name, path in self._files(_FLOW).items():
            try:
                spec = self._kept.flow(path).model
            except SpecError as exc:
                found.append(
                    {
                        "name": name,
                        "flow": name,
                        "description": "",
                        "steps": 0,
                        "problem": exc.diagnostic.message,
                    }
                )
                continue
            found.append(
                {
                    "name": name,
                    "flow": spec.name,
                    "description": spec.description or "",
                    "steps": len(spec.nodes),
                    "problem": None,
                }
            )
        return found

    def flow_path(self, name: str) -> Path:
        return self._existing(_FLOW, name)

    def flow(self, name: str) -> dict[str, Any]:
        """A flow for the editor. A file that cannot be read still opens, with its problems."""
        path = self.flow_path(name)
        shown: dict[str, Any] = {
            "name": name,
            "file": f"workflows/{path.name}",
            "revision": _revision(path),
            "spec": None,
            "layout": Layout().model_dump(mode="json"),
            "diagnostics": [],
            "determinism": None,
        }
        problems: list[Diagnostic] = []
        try:
            shown["layout"] = load_layout(self._layout_path(path)).model_dump(mode="json")
        except SpecError as exc:
            problems += [_as_warning(d) for d in exc.diagnostics]
        try:
            doc = self._kept.flow(path)
            shown["spec"] = model_data(doc.model)
            shown["determinism"] = determinism(doc.model).as_json()
            project = self._project_to_check()
            problems += _with_servers(compile_document(doc, project), project)
        except SpecError as exc:
            problems += exc.diagnostics
        shown["diagnostics"] = self._diagnostics(problems)
        return shown

    def save_flow(self, name: str, data: Mapping[str, Any], revision: str | None) -> dict[str, Any]:
        """Write a flow (``revision=None`` creates it). Comments in the file are kept.

        A flow that does not compile yet can be saved, so work in progress is not lost; its
        problems come back with it and ``run()`` still refuses it.
        """
        self._write(_FLOW, name, data, revision)
        return self.flow(name)

    def check_flow(self, data: Mapping[str, Any]) -> dict[str, Any]:
        """The problems an unsaved flow would have, found as ``run()`` would. Writes nothing.

        A broken format is a problem like any other here, so the editor can show it on the step.
        """
        path = self.root / "workflows" / f"{data.get('name', 'draft')}{FLOW_SUFFIX}"
        try:
            spec = validate(FlowSpec, dict(data), path)
        except SpecError as exc:
            return {"diagnostics": self._diagnostics(exc.diagnostics), "determinism": None}
        project = self._project_to_check()
        problems = _with_servers(compile_flow(spec, project), project)
        return {
            "diagnostics": self._diagnostics(problems),
            "determinism": determinism(spec).as_json(),
        }

    def save_layout(self, name: str, data: Mapping[str, Any]) -> dict[str, Any]:
        path = self._layout_path(self.flow_path(name))
        layout = validate(Layout, dict(data), path)
        with self._writing:
            if "viewport" not in data:  # what the page does not send stays as it is in the file
                with contextlib.suppress(SpecError):
                    layout.viewport = load_layout(path).viewport
            save_layout(layout, path)
        return layout.model_dump(mode="json")

    def _layout_path(self, flow: Path) -> Path:
        path = flow.with_name(flow.name.removesuffix(FLOW_SUFFIX) + LAYOUT_SUFFIX)
        self.check_inside(path)
        return path

    # -------------------------------------------------------------- agents

    def agents(self) -> list[dict[str, Any]]:
        """Every agent file. One broken file is listed with its problem; the rest still load."""
        uses = self._uses()
        return [self._agent(agent_id, path, uses) for agent_id, path in self._files(_AGENT).items()]

    def agent_path(self, agent_id: str) -> Path:
        return self._existing(_AGENT, agent_id)

    def agent(self, agent_id: str) -> dict[str, Any]:
        path = self._existing(_AGENT, agent_id)
        return self._agent(agent_id, path, self._uses())

    def save_agent(
        self, agent_id: str, data: Mapping[str, Any], revision: str | None
    ) -> dict[str, Any]:
        self._write(_AGENT, agent_id, data, revision)
        return self.agent(agent_id)

    def _agent(self, agent_id: str, path: Path, uses: dict[str, list[str]]) -> dict[str, Any]:
        """An agent file as the page shows it."""
        shown: dict[str, Any] = {
            "id": agent_id,
            "file": f"agents/{path.name}",
            "revision": _revision(path),
            "spec": None,
            "used_in": uses.get(agent_id, []),
            "diagnostics": [],
        }
        try:
            shown["spec"] = model_data(self._kept.agent(path).model)
        except SpecError as exc:
            shown["diagnostics"] = self._diagnostics(exc.diagnostics)
        return shown

    def _uses(self) -> dict[str, list[str]]:
        """Agent id → the workflows whose steps name it."""
        uses: dict[str, list[str]] = {}
        for name, path in self._files(_FLOW).items():
            try:
                spec = self._kept.flow(path).model
            except SpecError:
                continue
            for agent_id in sorted(set(_agents_in(spec.nodes))):
                uses.setdefault(agent_id, []).append(name)
        return uses

    # ----------------------------------------------------------- templates

    def add_template(self, name: str) -> Written:
        """Copy a bundled template into the project. Existing files are never overwritten."""
        with self._writing:
            return add_template(self.root, name)

    # --------------------------------------------------------------- files

    def _files(self, kind: _Kind) -> dict[str, Path]:
        base = self.root / kind.folder
        if not base.is_dir() or not base.resolve().is_relative_to(self.root):
            return {}
        return {
            path.name.removesuffix(kind.suffix): path
            for path in sorted(base.glob(f"*{kind.suffix}"))
            if path.is_file() and path.resolve().is_relative_to(self.root)
        }

    def _existing(self, kind: _Kind, name: str) -> Path:
        files = self._files(kind)
        if name not in files:
            known = ", ".join(files) or "none yet"
            raise NotFoundError(
                f"There is no {kind.what} named '{name[:80]}'.",
                f"In {kind.folder}/: {known}.",
                code="not_found",
            )
        return files[name]

    def check_inside(self, path: Path) -> None:
        if not path.resolve().is_relative_to(self.root):
            raise TexoError(
                f"{path.name} links to a file outside the project.",
                "Replace the link with a normal file.",
                code="path_outside",
            )

    def _write(self, kind: _Kind, name: str, data: Mapping[str, Any], revision: str | None) -> None:
        """Save a file unless it changed since the page loaded it. Comments in it stay."""
        with self._writing:
            doc: Document[Any]
            if revision is None:
                path = self._new_path(kind, name)
                doc = new_document(validate(kind.model, dict(data), path), path)
            else:
                path = self._existing(kind, name)
                self._unchanged(kind, path, revision)
                tree = parse_yaml(read_text(path), path)
                exact = _exact(dict(data), to_plain(tree), path)
                doc = Document(path, validate(kind.model, exact, path), tree)
            text = doc.to_text()
            self._check_text(kind, text, path)
            if revision is not None:  # another program may have saved it in the meantime
                self._unchanged(kind, path, revision)
            atomic_write(path, text)

    @staticmethod
    def _unchanged(kind: _Kind, path: Path, revision: str) -> None:
        """Refuse to go on if the file is not the one that the page knows."""
        if _revision(path) != revision:
            raise ConflictError(
                f"{kind.folder}/{path.name} changed on disk after you opened it.",
                "Reload it to see the new version, then make your change again.",
                code="changed_on_disk",
            )

    def _new_path(self, kind: _Kind, name: str) -> Path:
        """The path of a new file, if its name is allowed and not taken."""
        try:
            check_identifier(name, f"{kind.what} name")
        except ValueError as exc:
            raise TexoError(f"{exc}.", "Use a name like support_triage.", code="bad_name") from None
        relative = f"{kind.folder}/{name}{kind.suffix}"
        path = self.root / relative
        # Compare without case: on Windows and macOS Hello and hello are the same file.
        taken = name.lower() in {f.lower() for f in self._files(kind)}
        if taken or path.exists() or path.is_symlink():
            raise ConflictError(f"{relative} already exists.", "Pick another name.", code="exists")
        if self.project().resolve_path(relative) is None:
            raise TexoError(
                f"{relative} is not a usable file name.", "Pick another name.", code="bad_name"
            )
        return path

    @staticmethod
    def _check_text(kind: _Kind, text: str, path: Path) -> None:
        """What is about to be written must load again; a save may never break a file."""
        if len(text.encode("utf-8")) > MAX_FILE_BYTES:
            raise TexoError(
                f"{path.name} would be larger than {MAX_FILE_BYTES:,} bytes.",
                "Move long prompts into prompts/*.md files.",
                code="too_large",
            )
        saved = validate(kind.model, parse_yaml(text, path), path)
        if isinstance(saved, AgentSpec) and path.name != f"{saved.id}{AGENT_SUFFIX}":
            raise TexoError(
                f"Agent id '{saved.id}' does not match the file name '{path.name}'.",
                "Keep the id the same as the file name.",
                code="id_mismatch",
            )

    def _diagnostics(self, found: list[Diagnostic]) -> list[dict[str, Any]]:
        return [self.diagnostic(d) for d in found]

    def diagnostic(self, d: Diagnostic) -> dict[str, Any]:
        """A problem as JSON, with its file named relative to the project."""
        file = None
        if d.file is not None:
            path = Path(d.file)
            inside = path.is_absolute() and path.is_relative_to(self.root)
            file = path.relative_to(self.root).as_posix() if inside else path.name
        return {
            "message": d.message,
            "fix": d.fix,
            "severity": d.severity,
            "code": d.code,
            "file": file,
            "line": d.line,
            "node": d.node,
        }


def _description(project: Project, tool: str) -> str:
    """What models are told about a tool; for the tool of an MCP server, from ``mcp.lock``."""
    own = project.config.tools[tool].description
    try:
        definition = None if own else project.definition(tool)
    except SpecError:  # the lock is broken; lint says so for the workflows that need it
        definition = None
    return definition.description if definition is not None else own


def _servers(project: Project) -> list[dict[str, Any]]:
    """The MCP servers, and whether they could be used. The Studio can only show this: a person
    decides about a server in the terminal."""
    if not project.config.mcp:
        return []
    from texoflow.mcp import launch  # noqa: PLC0415 - most projects have none

    found = []
    for name, config in project.config.mcp.items():
        state = launch.state(project, name)
        asks = state.word == launch.NOT_TRUSTED
        found.append(
            {
                "name": name,
                "what": config.describe(),
                "state": state.word,
                "why": state.why,
                "fix": state.fix,
                "command": f"texo mcp trust {name}" if asks else None,
            }
        )
    return found


def _skill(project: Project, name: str) -> dict[str, Any]:
    """A skill that agents can be given: what it is for, or why it cannot be used."""
    try:
        return {"name": name, "description": project.skill(name).description, "problem": None}
    except SpecError as error:
        return {"name": name, "description": "", "problem": error.diagnostics[0].message}


def _with_servers(result: CompileResult, project: Project) -> list[Diagnostic]:
    """The problems of a workflow, and a warning for each MCP server it could not use here.

    ``texo lint`` leaves these out: they are about this computer, not about the files.
    """
    if not result.servers:
        return result.diagnostics
    from texoflow.mcp import launch  # noqa: PLC0415 - most projects have none

    said = {d.message for d in result.diagnostics}
    found = []
    for server, node in result.servers.items():
        word, why, fix = launch.state(project, server)
        if word == launch.TRUSTED or why in said:
            continue
        if word == launch.NOT_TRUSTED:
            fix = f"Look at it and decide in a terminal with: texo mcp trust {server}"
        found.append(Diagnostic(why, fix, "warning", "mcp_server", node=node))
    return [*result.diagnostics, *found]


def _revision(path: Path) -> str:
    """Identifies a file's exact content. A file that cannot be opened anyway has none."""
    try:
        if when_free(path.stat, BUSY_READ_S).st_size > MAX_FILE_BYTES:
            return ""
        return hashlib.sha256(when_free(path.read_bytes, BUSY_READ_S)).hexdigest()
    except OSError:
        return ""


def _exact(new: Any, old: Any, path: Path) -> Any:
    """What the browser sent, with the large whole numbers of the file put back.

    JavaScript has no whole numbers above 2**53: an id like 1234567890123456789 comes back as
    1234567890123456800. One that cannot be matched with its place in the file stops the save.
    """
    large = {float(n): n for n in _large_numbers(old)}
    if not large:
        return new
    restored = _put_back(new, old)
    for n in _large_numbers(restored):
        if float(n) in large and n != large[float(n)]:
            raise TexoError(
                f"{path.name} holds the number {large[float(n)]}, which a browser cannot keep "
                "exactly. Nothing was saved.",
                "Put the number in quotes in the file, or make this change in your editor.",
                code="large_number",
            )
    return restored


def _put_back(new: Any, old: Any) -> Any:
    if isinstance(new, dict) and isinstance(old, dict):
        return {k: _put_back(v, old.get(k)) for k, v in new.items()}
    if isinstance(new, list) and isinstance(old, list):
        return [_put_back(v, o) for v, o in zip_longest(new, old[: len(new)])]
    rounded = _is_large(old) and _is_large(new) and float(new) == float(old)
    return old if rounded else new


def _is_large(value: Any) -> bool:
    return isinstance(value, int) and 2**53 < abs(value) < 10**300


def _large_numbers(value: Any) -> Iterator[int]:
    if isinstance(value, dict | list):
        for item in value.values() if isinstance(value, dict) else value:
            yield from _large_numbers(item)
    elif _is_large(value):
        yield value


def _as_warning(d: Diagnostic) -> Diagnostic:
    return Diagnostic(d.message, d.fix, "warning", d.code, d.file, d.line, d.node)


def _agents_in(nodes: Mapping[str, Any]) -> Iterator[str]:
    """The ids of the library agents that these steps use, also inside loops and maps."""
    for node in nodes.values():
        if isinstance(node, AgentNode):
            if isinstance(node.agent, AgentBody):
                yield from node.agent.delegates
            else:
                yield node.agent
        elif isinstance(node, RouterNode):
            yield from node.agents
        elif isinstance(node, LoopNode):
            yield from _agents_in(node.nodes)
        elif isinstance(node, MapNode):
            yield from _agents_in({"item": node.node})
