"""The ``texo`` command-line interface."""

from __future__ import annotations

import errno
import io
import os
import sys
from collections.abc import Callable
from pathlib import Path
from traceback import extract_tb
from typing import Any, NoReturn

import typer

from texoflow._version import __version__
from texoflow.errors import SpecError, TexoError

app = typer.Typer(
    name="texo",
    help="Texo Flow: weave AI agents into secure, auditable workflows.",
    no_args_is_help=True,
    add_completion=False,
    rich_markup_mode=None,
    # Typer's pretty tracebacks print every frame's local variables, which can hold a key.
    pretty_exceptions_enable=False,
)
agents_app = typer.Typer(help="Create, list and try agents.", no_args_is_help=True)
secrets_app = typer.Typer(help="Store API keys in the OS keychain.", no_args_is_help=True)
runs_app = typer.Typer(help="See and delete the saved runs of a project.", no_args_is_help=True)
mcp_app = typer.Typer(
    help="Look at MCP servers, and decide which may be used.", no_args_is_help=True
)
app.add_typer(mcp_app, name="mcp")
app.add_typer(runs_app, name="runs")
app.add_typer(agents_app, name="agents")
app.add_typer(secrets_app, name="secrets")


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


def _reader_gone(error: Exception) -> bool:
    """Whether the program our output went to has ended (``texo ... | head -1``)."""
    if not isinstance(error, OSError) or error.filename is not None:
        return False
    if error.errno != errno.EPIPE and not (sys.platform == "win32" and error.errno == errno.EINVAL):
        return False
    # What is still waiting to be written goes nowhere, or Python complains again at the end.
    os.dup2(os.open(os.devnull, os.O_WRONLY), sys.stdout.fileno())
    return True


def _place(error: Exception) -> str:
    """The line of Texo Flow an unexpected error came from, for the report. Never its values."""
    package = Path(__file__).parents[1]
    frames = [f for f in extract_tb(error.__traceback__) if package in Path(f.filename).parents]
    if not frames:
        return ""
    return f" at {Path(frames[-1].filename).relative_to(package).as_posix()}:{frames[-1].lineno}"


def _call(
    command: Callable[..., int],
    *args: Any,
    say: Callable[[TexoError], None] | None = None,
    **kwargs: Any,
) -> None:
    """Run one command; errors print as 'what went wrong' then 'Fix:' and exit with 1.

    ``say`` prints them in another way, for a command that always answers in JSON.
    """
    try:
        code = command(*args, **kwargs)
    except TexoError as error:
        _fail(error, say)
    except (KeyboardInterrupt, typer.Exit, typer.Abort):
        raise
    except Exception as exc:  # noqa: BLE001 - never show a traceback: its text could hold a key
        from texoflow.security.redact import redact  # noqa: PLC0415

        if _reader_gone(exc):
            raise typer.Exit(code=0) from None
        if isinstance(exc, OSError) and exc.filename is not None:
            _fail(
                TexoError(
                    f"'{exc.filename}' could not be used: {exc.strerror}.",
                    "Check that you may read and write there, and that the disk has room.",
                    code="file",
                ),
                say,
            )
        _fail(
            TexoError(
                f"Unexpected error: {redact(type(exc).__name__)}{_place(exc)}.",
                "Please report it at https://github.com/texoflow/texoflow/issues "
                "with the command you ran.",
                code="internal",
            ),
            say,
        )
    raise typer.Exit(code=code)


@app.command()
def init(
    folder: Path = typer.Argument(Path(), help="The project folder (default: here)."),
    template: str = typer.Option(
        "hello", "--template", "-t", help="Starter workflow to add (see 'texo templates')."
    ),
    bare: bool = typer.Option(False, "--bare", help="Only texo.toml and folders, no template."),
    wizard: bool = typer.Option(
        False, "--wizard", help="Answer three questions to find the right template (offline)."
    ),
) -> None:
    """Set up Texo Flow in a project folder. Never overwrites existing files."""
    from texoflow.cli import commands  # noqa: PLC0415 - fast start-up

    if wizard:
        _call(commands.init_with_wizard, folder, bare=bare, template_name=template)
    else:
        _call(commands.init, folder, None if bare else template)


@app.command()
def studio(
    port: int = typer.Option(
        None, "--port", min=1, max=65535, help="The port to use (default: 4747, or a free one)."
    ),
    browser: bool = typer.Option(
        True, "--open/--no-open", help="Open the browser, or only print the link."
    ),
) -> None:
    """Open the visual editor in your browser. Only this computer can reach it."""
    from texoflow.cli import commands  # noqa: PLC0415

    _call(commands.studio, port=port, browser=browser)


@app.command()
def run(  # noqa: PLR0917 - Typer maps each parameter to one command-line option
    flow: str = typer.Argument(
        None, help="Workflow name (from workflows/) or path. With --demo: a template name."
    ),
    inputs: list[str] = typer.Option(
        [], "--input", "-i", help="An input as name=value (repeat). Non-text inputs are JSON."
    ),
    input_file: Path = typer.Option(None, "--input-file", help="A JSON file with the inputs."),
    demo: bool = typer.Option(
        False, "--demo", help="Run a template on recorded answers: no API key, no cost."
    ),
    approve: bool = typer.Option(
        None,
        "--approve/--reject",
        help="With --resume or --demo: answer the approval the run is waiting at. "
        "(In a terminal you are asked instead.)",
        show_default=False,
    ),
    resume: str = typer.Option(None, "--resume", help="Continue a paused or failed run by id."),
    seal: str = typer.Option(
        None,
        "--seal",
        help="With --approve or --reject: the code shown with the value, so the answer counts "
        "for that value only.",
    ),
    note: str = typer.Option(None, "--note", help="A note to keep with your approval."),
    record: Path = typer.Option(
        None,
        "--record",
        help="Save the model answers to a recording (for texo test). Recordings hold the "
        "answers in full: check them before you commit them.",
    ),
    replay: Path = typer.Option(
        None, "--replay", help="Answer from a recording instead of calling models."
    ),
    as_json: bool = typer.Option(False, "--json", help="Print the result as JSON."),
) -> None:
    """Run a workflow. Exit codes: 0 completed, 1 failed or rejected, 3 paused for approval."""
    from texoflow.cli import commands  # noqa: PLC0415
    from texoflow.cli.scaffold import DEMO_TEMPLATE  # noqa: PLC0415

    if demo:
        unused = {
            "--input-file": input_file,
            "--resume": resume,
            "--seal": seal,
            "--note": note,
            "--record": record,
            "--replay": replay,
        }
        given = [option for option, value in unused.items() if value is not None]
        if given:
            _fail(
                TexoError(
                    f"A demo does not take {' or '.join(given)}.",
                    "Leave it out. To keep a run and go on with it, run a workflow of a project: "
                    "texo run <name>.",
                    code="usage",
                )
            )
        _call(commands.demo, flow or DEMO_TEMPLATE, inputs=inputs, approve=approve, as_json=as_json)
    if not flow:
        _fail(TexoError("Name the workflow to run.", "Use: texo run <name>, or texo run --demo."))
    if approve is not None and resume is None:
        _fail(
            TexoError(
                "--approve and --reject answer a run that is waiting, after you have seen what "
                "it asks.",
                f"Run it first: texo run {flow}. If it pauses, it shows the value and the command "
                f"that answers for it (texo run {flow} --resume <run id> --approve --seal <code>).",
                code="approve_without_resume",
            )
        )
    _call(
        commands.run,
        flow,
        inputs=inputs,
        input_file=input_file,
        approve=approve,
        resume=resume,
        seal=seal,
        note=note,
        record=record,
        replay=replay,
        as_json=as_json,
    )


@app.command()
def lint(
    flows: list[str] = typer.Argument(None, help="Workflows to check (default: all)."),
    as_json: bool = typer.Option(
        False, "--json", help="Print what was found as JSON, for programs."
    ),
) -> None:
    """Check workflows for errors and security risks before running them."""
    from texoflow.cli import commands  # noqa: PLC0415

    say = commands.lint_failed if as_json else None
    _call(commands.lint, flows or [], as_json=as_json, say=say)


@app.command()
def schema(
    kind: str = typer.Argument("flow", help="The kind of file: flow, agent, test or project."),
) -> None:
    """Print the JSON Schema of a kind of file, for editors and coding agents."""
    from texoflow.cli import commands  # noqa: PLC0415

    _call(commands.schema, kind)


@app.command(name="test")
def run_tests(
    flows: list[str] = typer.Argument(None, help="Workflows to test (default: all)."),
) -> None:
    """Run workflows/<flow>.test.yaml cases on recorded model answers."""
    from texoflow.cli import commands  # noqa: PLC0415

    _call(commands.test, flows or [])


@app.command()
def export(
    flow: str = typer.Argument(help="Workflow name (from workflows/) or path."),
    to: str = typer.Option(
        None,
        "--to",
        help="The SDK the file uses: openai, anthropic or gemini (default: the one that fits the "
        "workflow's models).",
    ),
    place: Path = typer.Option(
        None, "--out", help="The file to write (default: <flow>_<sdk>.py in the project folder)."
    ),
    accept_losses: bool = typer.Option(
        False,
        "--accept-losses",
        help="Write the file without asking about what it leaves out.",
    ),
    force: bool = typer.Option(False, "--force", help="Replace a file that was exported before."),
) -> None:
    """Write a workflow as a Python file that runs without Texo Flow."""
    from texoflow.cli.export import export as run_export  # noqa: PLC0415

    _call(run_export, flow, to=to, place=place, accept_losses=accept_losses, force=force)


@app.command()
def doctor(
    path: Path = typer.Argument(None, help="Folder to check (default: the whole project)."),
) -> None:
    """Check your setup and local model servers, and scan the project for leaked API keys."""
    from texoflow.cli.doctor import doctor as run_doctor  # noqa: PLC0415

    _call(run_doctor, path)


@app.command()
def templates() -> None:
    """List starter workflows."""
    from texoflow.cli import commands  # noqa: PLC0415

    _call(commands.list_templates)


@runs_app.command(name="list")
def runs_list(
    flow: str = typer.Argument(None, help="Only runs of this workflow."),
    limit: int = typer.Option(
        20, "--limit", "-n", min=1, max=1000, help="How many to show, the latest first."
    ),
    json: bool = typer.Option(False, "--json", help="Print them as JSON."),
) -> None:
    """List the latest runs in this project."""
    from texoflow.cli import runs  # noqa: PLC0415

    _call(runs.runs_list, flow, limit=limit, as_json=json)


@runs_app.command(name="show")
def runs_show(
    run_id: str = typer.Argument(help="The run's id, as texo runs list shows it."),
    json: bool = typer.Option(False, "--json", help="Print it as JSON, with whole results."),
) -> None:
    """Show one run: its inputs, the result of each step, its outputs and its error."""
    from texoflow.cli import runs  # noqa: PLC0415

    _call(runs.runs_show, run_id, as_json=json)


@runs_app.command(name="rm")
def runs_rm(
    run_ids: list[str] = typer.Argument(None, help="The runs to delete, by id."),
    older_than: str = typer.Option(
        None,
        "--older-than",
        help="Delete every run that ended this long ago, like 12h, 30d or 8w. Runs that wait for "
        "an approval are kept.",
    ),
    yes: bool = typer.Option(False, "--yes", "-y", help="With --older-than: do not ask first."),
) -> None:
    """Delete runs with their inputs and results. They cannot be brought back."""
    from texoflow.cli import runs  # noqa: PLC0415

    _call(runs.runs_rm, run_ids or [], older_than=older_than, yes=yes)


@agents_app.command(name="new")
def agents_new(
    agent_id: str = typer.Argument(help="The agent's id, like reviewer or billing_agent."),
    description: str = typer.Option(
        "Describe what this agent is good at; routers read it.",
        "--description",
        "-d",
        help="What the agent is good at.",
    ),
    task: str = typer.Option(
        "Describe the job this agent does.", "--task", help="The job it does each time."
    ),
    model: str = typer.Option("fast", "--model", "-m", help="A model alias from texo.toml."),
) -> None:
    """Create agents/<id>.agent.yaml."""
    from texoflow.cli import commands  # noqa: PLC0415

    _call(commands.agents_new, agent_id, description=description, task=task, model=model)


@agents_app.command(name="list")
def agents_list() -> None:
    """List the agents in this project."""
    from texoflow.cli import commands  # noqa: PLC0415

    _call(commands.agents_list)


@agents_app.command(name="try")
def agents_try(
    agent_id: str = typer.Argument(help="The agent's id."),
    text: str = typer.Argument(help="What to send it."),
    replay: Path = typer.Option(None, "--replay", help="Answer from a recording."),
    record: Path = typer.Option(None, "--record", help="Save the model answers to a recording."),
) -> None:
    """Send one test input to an agent."""
    from texoflow.cli import commands  # noqa: PLC0415

    _call(commands.agents_try, agent_id, text, replay=replay, record=record)


@mcp_app.command(name="trust")
def mcp_trust(
    server: str = typer.Argument(help="The server's name: files for [mcp.files] in texo.toml."),
    add: list[str] = typer.Option(
        [],
        "--add",
        help="Also add this tool of the server to texo.toml (repeat for more).",
    ),
    check: bool = typer.Option(
        False, "--check", help="Only say whether it is trusted, and print its hash for CI."
    ),
) -> None:
    """Show a server and its tools, and ask whether this project may use them."""
    from texoflow.cli import mcp  # noqa: PLC0415

    _call(mcp.check, server) if check else _call(mcp.decide, server, add)


@mcp_app.command(name="list")
def mcp_list() -> None:
    """List the project's servers and whether they are trusted. Starts none."""
    from texoflow.cli import mcp  # noqa: PLC0415

    _call(mcp.servers)


@mcp_app.command(name="untrust")
def mcp_untrust(server: str = typer.Argument(help="The server's name.")) -> None:
    """Take the trust in a server back."""
    from texoflow.cli import mcp  # noqa: PLC0415

    _call(mcp.untrust, server)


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
    """Store a key in the OS keychain. The value is typed at a hidden prompt, or piped in."""
    from texoflow.security.secrets import check_name, set_secret  # noqa: PLC0415 - fast start-up

    try:
        check_name(name)  # before the prompt, which would otherwise repeat a pasted key
        if sys.stdin.isatty():
            value = typer.prompt("Value (hidden)", hide_input=True, confirmation_prompt=False)
        else:  # texo secrets set openai < file
            value = sys.stdin.readline()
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


def _fail(error: TexoError, say: Callable[[TexoError], None] | None = None) -> NoReturn:
    from texoflow.cli.output import diagnostic  # noqa: PLC0415

    if say is not None:
        say(error)
    elif isinstance(error, SpecError):
        for d in error.diagnostics:
            diagnostic(d, stderr=True)
    else:
        diagnostic(error.diagnostic, stderr=True)
    raise typer.Exit(code=1)


def main() -> None:
    """Console-script entry point."""
    for stream in (sys.stdout, sys.stderr):
        if isinstance(stream, io.TextIOWrapper):
            # Piped output on Windows uses an old code page: a character it lacks is written as
            # its code (\\u6f22) instead of ending the command with an error.
            stream.reconfigure(errors="backslashreplace")
    app()
