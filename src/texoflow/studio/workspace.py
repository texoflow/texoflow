"""The project's files as the Studio sees them.

Reads and writes go through the same models as ``texo lint`` and ``run()``. Existing files are
found by comparing names with the folder listing, so a request can never point at another path.
"""

from __future__ import annotations

import hashlib
import threading
from collections.abc import Iterator, Mapping
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from texoflow._version import __version__
from texoflow.cli.scaffold import Written, add_template
from texoflow.compile import compile_document, compile_flow
from texoflow.compile.score import determinism
from texoflow.errors import Diagnostic, SpecError, TexoError
from texoflow.project import Project
from texoflow.spec.agent import AgentBody, AgentSpec
from texoflow.spec.common import check_identifier
from texoflow.spec.flow import FlowSpec
from texoflow.spec.layout import Layout
from texoflow.spec.nodes import AgentNode, LoopNode, MapNode, RouterNode
from texoflow.spec.yamlio import (
    AGENT_SUFFIX,
    FLOW_SUFFIX,
    LAYOUT_SUFFIX,
    MAX_FILE_BYTES,
    Document,
    atomic_write,
    load_agent,
    load_flow,
    load_layout,
    model_data,
    new_document,
    parse_yaml,
    read_text,
    save_layout,
    validate,
)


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
    """One project folder, read fresh for every request: people edit these files by hand too."""

    def __init__(self, root: Path) -> None:
        self.root = Path(root).resolve()
        self._writing = threading.Lock()  # handlers run in worker threads

    def project(self) -> Project:
        return Project.load(self.root)

    # ------------------------------------------------------------ overview

    def overview(self) -> dict[str, Any]:
        """The project's name, models, tools and limits. Never a secret, nor its name."""
        base: dict[str, Any] = {"version": __version__, "folder": self.root.name}
        try:
            config = self.project().config
        except SpecError as exc:
            return {
                **base,
                "name": self.root.name,
                "models": [],
                "tools": [],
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
                    "description": tool.description,
                    "untrusted": tool.output_trust == "untrusted",
                    "reads_private": tool.reads_private,
                    "outbound": tool.outbound,
                }
                for name, tool in config.tools.items()
            ],
            "limits": config.limits.model_dump(mode="json", exclude_none=True),
            "diagnostics": [],
        }

    # --------------------------------------------------------------- flows

    def flows(self) -> list[dict[str, Any]]:
        found = []
        for name, path in self._files(_FLOW).items():
            try:
                spec = load_flow(path).model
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
            doc = load_flow(path)
            shown["spec"] = model_data(doc.model)
            shown["determinism"] = determinism(doc.model).as_json()
            problems += compile_document(doc, self.project()).diagnostics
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
        problems = compile_flow(spec, self.project()).diagnostics
        return {
            "diagnostics": self._diagnostics(problems),
            "determinism": determinism(spec).as_json(),
        }

    def save_layout(self, name: str, data: Mapping[str, Any]) -> dict[str, Any]:
        path = self._layout_path(self.flow_path(name))
        layout = validate(Layout, dict(data), path)
        with self._writing:
            save_layout(layout, path)
        return layout.model_dump(mode="json")

    def _layout_path(self, flow: Path) -> Path:
        path = flow.with_name(flow.name.removesuffix(FLOW_SUFFIX) + LAYOUT_SUFFIX)
        self._inside(path)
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
        shown: dict[str, Any] = {
            "id": agent_id,
            "file": f"agents/{path.name}",
            "revision": _revision(path),
            "spec": None,
            "used_in": uses.get(agent_id, []),
            "diagnostics": [],
        }
        try:
            shown["spec"] = model_data(load_agent(path).model)
        except SpecError as exc:
            shown["diagnostics"] = self._diagnostics(exc.diagnostics)
        return shown

    def _uses(self) -> dict[str, list[str]]:
        """Agent id → the workflows whose steps name it."""
        uses: dict[str, list[str]] = {}
        for name, path in self._files(_FLOW).items():
            try:
                spec = load_flow(path).model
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

    def _inside(self, path: Path) -> None:
        if not path.resolve().is_relative_to(self.root):
            raise TexoError(
                f"{path.name} links to a file outside the project.",
                "Replace the link with a normal file.",
                code="path_outside",
            )

    def _write(self, kind: _Kind, name: str, data: Mapping[str, Any], revision: str | None) -> None:
        with self._writing:
            doc: Document[Any]
            if revision is None:
                path = self._new_path(kind, name)
                doc = new_document(validate(kind.model, dict(data), path), path)
            else:
                path = self._existing(kind, name)
                if _revision(path) != revision:
                    raise ConflictError(
                        f"{kind.folder}/{path.name} changed on disk after you opened it.",
                        "Reload it to see the new version, then make your change again.",
                        code="changed_on_disk",
                    )
                model = validate(kind.model, dict(data), path)
                doc = Document(path, model, parse_yaml(read_text(path), path))
            text = doc.to_text()
            self._check_text(kind, text, path)
            atomic_write(path, text)

    def _new_path(self, kind: _Kind, name: str) -> Path:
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


def _revision(path: Path) -> str:
    """Identifies a file's exact content."""
    return hashlib.sha256(path.read_bytes()).hexdigest()


def _as_warning(d: Diagnostic) -> Diagnostic:
    return Diagnostic(d.message, d.fix, "warning", d.code, d.file, d.line, d.node)


def _agents_in(nodes: Mapping[str, Any]) -> Iterator[str]:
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
