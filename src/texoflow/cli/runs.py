"""``texo runs``: look at the run history of a project, and delete what is no longer needed."""

from __future__ import annotations

import re
import sys
import time
from collections.abc import Sequence
from dataclasses import asdict
from datetime import UTC, datetime
from typing import Any

from texoflow.cli import output as out
from texoflow.cli.commands import (
    EXIT_OK,
    EXIT_PROBLEMS,
    _argument,
    _print_json,
    _value_text,
    find_project,
    plural,
    resolve_flow,
)
from texoflow.cli.output import escape
from texoflow.errors import RunError, TexoError
from texoflow.project import Project
from texoflow.runtime.checkpoints import DB_NAME, NodeRecord, RunRecord, SqliteStore, check_run_id
from texoflow.security.redact import redact
from texoflow.spec.yamlio import FLOW_SUFFIX, load_flow

STYLES = {"completed": "ok", "paused": "running", "running": "running", "skipped": "muted"}
AGE_RE = re.compile(r"(\d{1,4})([hdw])")
AGE_UNITS = {"h": 3600, "d": 86_400, "w": 7 * 86_400}
RESULT_SHOWN = 60


def _history(project: Project) -> SqliteStore | None:
    """None before the first run: looking must not create files."""
    path = project.root / ".texo" / DB_NAME
    return SqliteStore(path) if path.is_file() else None


def _saved_name(project: Project, flow: str) -> str:
    """The name that runs of a workflow are saved under: its ``name:``, not that of its file."""
    if flow.endswith(FLOW_SUFFIX):  # given by path, as ``texo run`` takes it too
        return load_flow(resolve_flow(flow, project)).model.name
    file = project.root / "workflows" / f"{flow}{FLOW_SUFFIX}"
    if not re.fullmatch(r"[\w -]+", flow) or not file.is_file():
        return flow  # perhaps a workflow that is gone: its runs are still there
    return load_flow(file).model.name


def runs_list(flow: str | None, *, limit: int, as_json: bool) -> int:
    """``texo runs list``: the latest runs."""
    project = find_project()
    store = _history(project)
    name = None if flow is None else _saved_name(project, flow)
    found = [] if store is None else store.recent(limit, flow=name)
    if as_json:
        _print_json({"runs": [_summary(run) for run in found]})
        return EXIT_OK
    if not found:
        of = "" if flow is None else f" of '{escape(flow)}'"
        out.say(f"No runs{of} yet. Start one with: texo run <name>")
        return EXIT_OK
    out.table(
        ["run", "workflow", "status", "started", "cost"],
        [
            [run.run_id, run.flow, run.status, _local(run.started), f"${run.cost_usd:.4f}"]
            for run in found
        ],
    )
    return EXIT_OK


def runs_show(run_id: str, *, as_json: bool) -> int:
    """``texo runs show``: one run with what each of its steps did."""
    project = find_project()
    store, run = _find(project, run_id)
    steps = list(store.nodes(run_id).values())
    if as_json:
        data = {
            **_summary(run),
            "inputs": run.inputs,
            "outputs": run.outputs or {},
            "error": run.error,
            "steps": [asdict(step) for step in steps],
        }
        # Stored keys were masked when it was saved. Here, so is all that looks like a key.
        _print_json(_without_keys(data))
        return EXIT_OK
    out.status(
        run.status,
        STYLES.get(run.status, "error"),
        f"{escape(run.flow)}  [muted]run {run.run_id}  ${run.cost_usd:.4f}  "
        f"started {_local(run.started)}[/muted]",
    )
    _say_values("Inputs", run.inputs)
    if steps:
        out.table(["step", "status", "time", "cost", "result"], [_row(step) for step in steps])
    for step in steps:
        for warning in step.meta.get("warnings", []):
            out.status("warning", "warning", escape(redact(f"{step.node_id}: {warning}")))
    _say_values("Outputs", run.outputs or {})
    if run.error:
        out.say(escape(redact(run.error)))
    if run.status in {"paused", "failed"}:
        command = f"texo run {_argument(_file_name(project, run.flow))} --resume {run_id}"
        does = "It waits for an answer. See it with" if run.status == "paused" else "Continue with"
        out.say(f"[muted]{does}: {escape(command)}[/muted]")
    return EXIT_OK


def _without_keys(value: Any) -> Any:
    """``value`` with all that looks like a key masked, text by text: written as JSON, a letter
    such as an umlaut turns into a code, and a key next to it no longer looks like one."""
    if isinstance(value, str):
        return redact(value)
    if isinstance(value, dict):
        return {_without_keys(name): _without_keys(inner) for name, inner in value.items()}
    if isinstance(value, list | tuple):
        return [_without_keys(inner) for inner in value]
    return value


def runs_rm(run_ids: Sequence[str], *, older_than: str | None, yes: bool) -> int:
    """``texo runs rm``: delete some runs, or all that are older than an age."""
    if bool(run_ids) == (older_than is not None):
        raise TexoError(
            "It is not clear which runs to delete.",
            "Name them (texo runs rm <run>), or give an age (texo runs rm --older-than 30d).",
            code="usage",
        )
    project = find_project()
    if older_than is None:
        wanted = list(dict.fromkeys(run_ids))
        for run_id in wanted:  # all of them first: a mistake in one id deletes nothing
            store, _ = _find(project, run_id)
        for run_id in wanted:
            if not store.remove([run_id]):
                raise RunError(
                    f"Run {run_id} is at work, so it was not deleted.",
                    "Wait until it has ended, or stop it first.",
                    code="run_active",
                )
        out.say(f"Deleted {plural(len(wanted), 'run')}.")
        return EXIT_OK
    before = time.time() - _seconds(older_than)
    history = _history(project)
    old = [] if history is None else history.ended_before(before)
    if history is None or not old:
        out.say("No runs that old. (Runs that wait for an approval are kept.)")
        return EXIT_OK
    if not yes and not _sure(f"Delete {plural(len(old), 'run')} with their inputs and results?"):
        out.say("Nothing was deleted. Without a terminal, add --yes.")
        return EXIT_PROBLEMS
    out.say(f"Deleted {plural(history.remove(old), 'run')}.")
    return EXIT_OK


def _sure(question: str) -> bool:
    import typer  # noqa: PLC0415

    in_terminal = sys.stdin.isatty() and sys.stdout.isatty()
    return in_terminal and bool(typer.confirm(question, default=False))


def _find(project: Project, run_id: str) -> tuple[SqliteStore, RunRecord]:
    store = _history(project)
    run = None if store is None else store.get(check_run_id(run_id))
    if store is None or run is None:
        raise RunError(
            f"There is no run {run_id} in this project's history.",
            "See the runs with: texo runs list",
            code="unknown_run",
        )
    return store, run


def _seconds(age: str) -> int:
    parts = AGE_RE.fullmatch(age)
    if parts is None:
        raise TexoError(
            f"'{age[:20]}' is not an age.",
            "Write a number with h (hours), d (days) or w (weeks), like 30d.",
            code="usage",
        )
    return int(parts[1]) * AGE_UNITS[parts[2]]


def _file_name(project: Project, flow: str) -> str:
    """What ``texo run`` calls the workflow whose runs are saved as ``flow``."""
    folder = project.root / "workflows"
    names = sorted(p.name.removesuffix(FLOW_SUFFIX) for p in folder.glob(f"*{FLOW_SUFFIX}"))
    for name in sorted(names, key=lambda name: name != flow):  # most have the same name
        try:
            if _saved_name(project, name) == flow:
                return name
        except TexoError:
            continue  # a file with a mistake
    return "<name>"


def _summary(run: RunRecord) -> dict[str, Any]:
    return {
        "run_id": run.run_id,
        "flow": run.flow,
        "status": run.status,
        "cost_usd": run.cost_usd,
        "started": _utc(run.started),
        "updated": _utc(run.updated),
    }


def _utc(moment: float) -> str:
    return datetime.fromtimestamp(moment, UTC).isoformat(timespec="seconds")


def _local(moment: float) -> str:
    return f"{datetime.fromtimestamp(moment).astimezone():%Y-%m-%d %H:%M}"


def _say_values(title: str, values: dict[str, Any]) -> None:
    if values:
        out.say(f"[muted]{title}[/muted]")
    for name, value in values.items():
        text = redact(_value_text(value))
        out.say(f"  [name]{escape(name)}[/name]: {escape(text)}")


def _row(step: NodeRecord) -> list[str]:
    shown = "" if step.output is None else _value_text(step.output)
    # Masked before it is shortened: half a key does not look like one.
    line = " ".join(redact(step.error or shown).split())
    short = line if len(line) <= RESULT_SHOWN else f"{line[: RESULT_SHOWN - 3]}..."
    return [step.node_id, step.status, f"{step.duration_s:.1f} s", f"${step.cost_usd:.4f}", short]


__all__ = ["runs_list", "runs_rm", "runs_show"]
