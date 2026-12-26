"""Export from the Studio: a saved workflow as a Python file in the project folder.

The page shows the whole file and everything it leaves out. Writing it answers for exactly that:
when the workflow has changed since, nothing is written. The file always goes to the usual place,
so no path ever comes from the page.
"""

from __future__ import annotations

import hashlib
from dataclasses import replace
from pathlib import Path
from typing import Any

from texoflow.errors import Diagnostic, SpecError, TexoError
from texoflow.export.check import target_of
from texoflow.export.file import Exported, default_path, export_workflow
from texoflow.export.targets import TARGETS
from texoflow.export.writing import (
    check_neighbours,
    check_place,
    is_exported,
    write_exported,
)
from texoflow.studio.workspace import ConflictError, NotFoundError, Workspace
from texoflow.workflow import Workflow, load

FITTING = "fitting"
"""In place of a target: the SDK that the workflow's models belong to."""


def preview(workspace: Workspace, flow: str, target: str) -> dict[str, Any]:
    """What an export would write and leave out, and what stands in its way. Writes nothing."""
    name = target if target in TARGETS else None
    try:
        workflow, name = _open(workspace, flow, target)
        exported = _export(workspace, workflow, name)
    except SpecError as exc:
        problems = [workspace.diagnostic(_on_the_page(d)) for d in exc.diagnostics]
        return {"target": name, "file": None, "problems": problems}
    in_the_way = _in_the_way(exported)
    return {
        "target": name,
        "file": {
            "path": _shown(workspace, exported.path),
            "text": exported.text,
            "revision": _revision(exported),
            "losses": [
                {"code": loss.code, "title": loss.title, "detail": loss.detail}
                for loss in exported.losses
            ],
            "commands": list(exported.commands),
            "environment": [{"name": k, "purpose": v} for k, v in exported.environment.items()],
            "beside": list(exported.beside),
            "replaces": exported.path.exists() and in_the_way is None,
        },
        "problems": [] if in_the_way is None else [workspace.diagnostic(in_the_way)],
    }


def write(
    workspace: Workspace,
    flow: str,
    target: str,
    *,
    revision: str,
    accepted: list[str],
    replace: bool,
) -> dict[str, Any]:
    """Write the file the page showed. ``accepted``: the codes of the losses on its list."""
    exported = _export(workspace, *_open(workspace, flow, target))
    losses = {loss.code for loss in exported.losses}
    if set(accepted) != losses or revision != _revision(exported):
        raise ConflictError(
            "The workflow changed after this file was shown. Nothing was written.",
            "Look at the new version, then write it.",
            code="export_changed",
        )
    problem = _in_the_way(exported)
    if problem is not None:
        raise ConflictError(problem.message, problem.fix, code=problem.code)
    if exported.path.exists() and not replace:
        raise ConflictError(
            f"{exported.path.name} is there already. Nothing was written.",
            "Look at the export again, then replace the file.",
            code="export_exists",
        )
    write_exported(exported, replace=replace)
    return {"path": _shown(workspace, exported.path)}


def _open(workspace: Workspace, flow: str, target: str) -> tuple[Workflow, str]:
    """The saved workflow, and the name of the target it is exported for."""
    if target not in {FITTING, *TARGETS}:
        raise NotFoundError(
            "There is no such export target.",
            f"Pick one of: {', '.join(TARGETS)}.",
            code="not_found",
        )
    path = workspace.flow_path(flow)
    workflow = load(path, project=workspace.project(), checkpoints=False)
    return workflow, target_of(workflow).name if target == FITTING else target


def _export(workspace: Workspace, workflow: Workflow, target: str) -> Exported:
    place = default_path(workflow, target)
    workspace.check_inside(place)  # a link there must not lead the file out of the project
    if not place.is_file() or place.is_symlink():
        check_place(place)
    return export_workflow(workflow, target, place)


def _on_the_page(problem: Diagnostic) -> Diagnostic:
    """Without the words for the terminal: the choice is right above the message."""
    before, terminal, _ = problem.fix.partition(" (in a terminal: ")
    return replace(problem, fix=f"{before}.") if terminal else problem


def _in_the_way(exported: Exported) -> Diagnostic | None:
    """A file that has to be moved before this one can be written."""
    path = exported.path
    if path.exists() and not is_exported(path):
        return Diagnostic(
            f"{path.name} is in the project folder already, and it was not written by an export.",
            "Move or rename that file. In a terminal, 'texo export' takes another name with --out.",
            code="export_exists",
        )
    try:
        check_neighbours(exported)
    except TexoError as exc:
        return Diagnostic(
            exc.message,
            "Rename that file. In a terminal, 'texo export' takes another folder with --out.",
            code=exc.diagnostic.code,
        )
    return None


def _revision(exported: Exported) -> str:
    """Identifies the exact text that was shown, with the list of losses in it."""
    return hashlib.sha256(exported.text.encode("utf-8")).hexdigest()


def _shown(workspace: Workspace, path: Path) -> str:
    return path.relative_to(workspace.root).as_posix()
