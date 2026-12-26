"""Export from the Studio: a saved workflow as a Python file in the project folder.

The page shows the whole file and everything it leaves out. Writing it answers for exactly that:
when the workflow has changed since, nothing is written. The file always goes to the usual place,
so no path ever comes from the page.
"""

from __future__ import annotations

import hashlib
from pathlib import Path
from typing import Any

from texoflow.errors import Diagnostic, SpecError
from texoflow.export.file import Exported, default_path, export_workflow
from texoflow.export.targets import TARGETS
from texoflow.export.writing import check_place, is_exported, write_exported
from texoflow.studio.workspace import ConflictError, NotFoundError, Workspace
from texoflow.workflow import load


def preview(workspace: Workspace, flow: str, target: str) -> dict[str, Any]:
    """What an export would write and leave out, and what stands in its way. Writes nothing."""
    try:
        exported = _export(workspace, flow, target)
    except SpecError as exc:
        return {"file": None, "problems": [workspace.diagnostic(d) for d in exc.diagnostics]}
    there = exported.path.exists()
    in_the_way = there and not is_exported(exported.path)
    problems = [workspace.diagnostic(_not_ours(exported.path))] if in_the_way else []
    return {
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
            "replaces": there and not in_the_way,
        },
        "problems": problems,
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
    exported = _export(workspace, flow, target)
    losses = {loss.code for loss in exported.losses}
    if set(accepted) != losses or revision != _revision(exported):
        raise ConflictError(
            "The workflow changed after this file was shown. Nothing was written.",
            "Look at the new version, then write it.",
            code="export_changed",
        )
    if exported.path.exists():
        if not is_exported(exported.path):
            problem = _not_ours(exported.path)
            raise ConflictError(problem.message, problem.fix, code=problem.code)
        if not replace:
            raise ConflictError(
                f"{exported.path.name} is there already. Nothing was written.",
                "Look at the export again, then replace the file.",
                code="export_exists",
            )
    write_exported(exported, replace=replace)
    return {"path": _shown(workspace, exported.path)}


def _export(workspace: Workspace, flow: str, target: str) -> Exported:
    if target not in TARGETS:
        raise NotFoundError(
            "There is no such export target.",
            f"Pick one of: {', '.join(TARGETS)}.",
            code="not_found",
        )
    path = workspace.flow_path(flow)
    workflow = load(path, project=workspace.project(), checkpoints=False)
    place = default_path(workflow, target)
    workspace.check_inside(place)  # a link there must not lead the file out of the project
    if not place.is_file():
        check_place(place)
    return export_workflow(workflow, target, place)


def _not_ours(path: Path) -> Diagnostic:
    return Diagnostic(
        f"{path.name} is in the project folder already, and it was not written by an export.",
        "Move or rename that file. In a terminal, 'texo export' takes another name with --out.",
        code="export_exists",
    )


def _revision(exported: Exported) -> str:
    """Identifies the exact text that was shown, with the list of losses in it."""
    return hashlib.sha256(exported.text.encode("utf-8")).hexdigest()


def _shown(workspace: Workspace, path: Path) -> str:
    return path.relative_to(workspace.root).as_posix()
