"""The ``texo`` command-line interface."""

from __future__ import annotations

import typer

from texoflow._version import __version__

app = typer.Typer(
    name="texo",
    help="Texo Flow: weave AI agents into secure, auditable workflows.",
    no_args_is_help=True,
    add_completion=False,
    rich_markup_mode=None,
)
agents_app = typer.Typer(help="Create, list and try agents.", no_args_is_help=True)
secrets_app = typer.Typer(help="Store API keys in the OS keychain.", no_args_is_help=True)
app.add_typer(agents_app, name="agents")
app.add_typer(secrets_app, name="secrets")


def _not_built(command: str) -> None:
    """Exit with a plain message for commands that later phases implement."""
    typer.echo(f"texo {command} is not available in this development build yet.", err=True)
    raise typer.Exit(code=2)


def _version_callback(value: bool) -> None:
    if value:
        typer.echo(f"texo {__version__}")
        raise typer.Exit


@app.callback()
def _root(
    version: bool = typer.Option(
        False,
        "--version",
        help="Show the version and exit.",
        callback=_version_callback,
        is_eager=True,
    ),
) -> None:
    """Texo Flow: weave AI agents into secure, auditable workflows."""


@app.command()
def init() -> None:
    """Set up Texo Flow in the current project folder."""
    _not_built("init")


@app.command()
def studio() -> None:
    """Open the visual editor in your browser (local only)."""
    _not_built("studio")


@app.command()
def run() -> None:
    """Run a workflow."""
    _not_built("run")


@app.command()
def lint() -> None:
    """Check workflows for errors and security risks before running them."""
    _not_built("lint")


@app.command(name="test")
def test_cmd() -> None:
    """Run workflows against saved fixtures."""
    _not_built("test")


@app.command()
def doctor() -> None:
    """Check your setup and scan the project for leaked keys."""
    _not_built("doctor")


@app.command()
def templates() -> None:
    """List starter workflows."""
    _not_built("templates")


@agents_app.command(name="new")
def agents_new() -> None:
    """Create an agent."""
    _not_built("agents new")


@agents_app.command(name="list")
def agents_list() -> None:
    """List the agents in this project."""
    _not_built("agents list")


@agents_app.command(name="try")
def agents_try() -> None:
    """Send one test input to an agent."""
    _not_built("agents try")


@secrets_app.command(name="set")
def secrets_set() -> None:
    """Store a key in the OS keychain."""
    _not_built("secrets set")


@secrets_app.command(name="list")
def secrets_list() -> None:
    """List stored key names (never their values)."""
    _not_built("secrets list")


@secrets_app.command(name="rm")
def secrets_rm() -> None:
    """Remove a key from the OS keychain."""
    _not_built("secrets rm")


def main() -> None:
    """Console-script entry point."""
    app()
