"""``texo export``: a workflow as an ordinary Python file."""

from __future__ import annotations

import sys
from pathlib import Path

from texoflow.cli import output as out
from texoflow.cli.commands import EXIT_OK, EXIT_PROBLEMS, plural, resolve_flow
from texoflow.cli.output import escape
from texoflow.errors import TexoError
from texoflow.export.check import target_of
from texoflow.export.file import Exported, default_path, export_workflow
from texoflow.export.targets import target_named
from texoflow.export.writing import check_neighbours, check_place, write_exported
from texoflow.workflow import load


def export(
    flow_name: str, *, to: str | None, place: Path | None, accept_losses: bool, force: bool
) -> int:
    """Say what the file leaves out, and write it if that is accepted."""
    wanted = target_named(to) if to is not None else None
    flow = load(resolve_flow(flow_name), checkpoints=False)
    target = wanted or target_of(flow)
    path = place if place is not None else default_path(flow, target.name)
    check_place(path, replace=force)
    exported = export_workflow(flow, target.name, path)
    check_neighbours(exported)
    for warning in flow.warnings:
        out.diagnostic(warning)
    out.say(
        f"'{escape(flow.name)}' becomes one Python file for the {target.title}. "
        f"It leaves out {plural(len(exported.losses), 'thing')} that Texo Flow does for a run:"
    )
    for loss in exported.losses:
        out.say(f"- {escape(loss.title)}")
        out.say(f"  [muted]{escape(loss.detail)}[/muted]")
    out.say()
    if not accept_losses and not _agreed():
        out.status("stopped", "muted", "Nothing was written.")
        return EXIT_PROBLEMS
    write_exported(exported, replace=force)
    out.status("written", "ok", escape(_shown(exported.path)))
    _next_steps(exported)
    return EXIT_OK


def _agreed() -> bool:
    """Whether the person at the terminal accepts what the file leaves out."""
    import typer  # noqa: PLC0415 - fast start-up

    if not (sys.stdin.isatty() and sys.stdout.isatty()):
        raise TexoError(
            "Nothing was written: nobody accepted what the file leaves out.",
            "Read the list above. If that is fine, add --accept-losses.",
            code="export_losses",
        )
    return bool(typer.confirm("Write the file", default=False))


def _next_steps(exported: Exported) -> None:
    out.say()
    out.say("Next:")
    if exported.beside:
        out.say(f"  Put next to it: {escape(', '.join(exported.beside))}")
    for name, purpose in exported.environment.items():
        out.say(f"  Set {escape(name)} [muted]({escape(purpose)})[/muted]")
    for command in exported.commands:
        out.say(f"  {escape(command)}")


def _shown(path: Path) -> str:
    """A path as seen from here, if it lies below."""
    here = Path.cwd().resolve()
    return (path.relative_to(here) if path.is_relative_to(here) else path).as_posix()
