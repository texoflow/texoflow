"""The ``texo`` command-line interface."""

from __future__ import annotations

from typing import NoReturn

import typer

from texoflow._version import __version__
from texoflow.errors import TexoError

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
def secrets_set(
    name: str = typer.Argument(help="The secret's name, as texo.toml refers to it (e.g. openai)."),
    host: list[str] = typer.Option(
        [],
        "--host",
        help="Another server this key may be sent to (repeat for more). The provider's own "
        "server, and servers on this computer, are always allowed.",
    ),
) -> None:
    """Store a key in the OS keychain. The value is typed at a hidden prompt, never echoed."""
    from texoflow.security.secrets import check_name, set_secret  # noqa: PLC0415 - fast start-up

    try:
        check_name(name)  # before the prompt, which would otherwise repeat a pasted key
        value = typer.prompt("Value (hidden)", hide_input=True, confirmation_prompt=False)
        set_secret(name, value.strip(), hosts=host)
    except TexoError as error:
        _fail(error)
    typer.echo(f"Stored '{name}' in the OS keychain.")


@secrets_app.command(name="list")
def secrets_list() -> None:
    """List stored key names (never their values)."""
    from texoflow.security.secrets import stored_secrets  # noqa: PLC0415

    try:
        stored = stored_secrets()
    except TexoError as error:
        _fail(error)
    if not stored:
        typer.echo("No secrets stored. Add one with: texo secrets set <name>")
    for item, hosts in stored.items():
        typer.echo(f"{item}  (also allowed: {', '.join(hosts)})" if hosts else item)


@secrets_app.command(name="allow")
def secrets_allow(
    name: str = typer.Argument(help="The secret's name."),
    host: str = typer.Argument(help="The server it may also be sent to, like api.groq.com."),
) -> None:
    """Let a stored key be sent to one more server."""
    from texoflow.security.secrets import allow_host  # noqa: PLC0415

    try:
        allow_host(name, host)
    except TexoError as error:
        _fail(error)
    typer.echo(f"'{name}' may now be sent to {host.lower()}.")


@secrets_app.command(name="rm")
def secrets_rm(name: str = typer.Argument(help="The secret's name.")) -> None:
    """Remove a key from the OS keychain."""
    from texoflow.security.secrets import delete_secret  # noqa: PLC0415

    try:
        removed = delete_secret(name)
    except TexoError as error:
        _fail(error)
    typer.echo(f"Removed '{name}'." if removed else f"No secret named '{name}' is stored.")


def _fail(error: TexoError) -> NoReturn:
    typer.echo(str(error), err=True)
    raise typer.Exit(code=1)


def main() -> None:
    """Console-script entry point."""
    app()
