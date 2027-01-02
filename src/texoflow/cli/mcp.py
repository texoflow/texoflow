"""``texo mcp``: look at an MCP server, decide about it, and take the decision back.

Only a person at a terminal can say yes. What a server says about itself is always set apart with
a bar at the left, so that it cannot pass for a question of Texo Flow.
"""

from __future__ import annotations

import asyncio
import json
import re
import sys
from collections.abc import Mapping, Sequence
from pathlib import Path
from typing import Any

from texoflow.cli import output as out
from texoflow.cli.commands import EXIT_OK, EXIT_PROBLEMS, plural
from texoflow.cli.output import escape, framed
from texoflow.errors import TexoError
from texoflow.mcp import launch, trust
from texoflow.mcp.command import PROJECT, program_name
from texoflow.mcp.config import McpConfig
from texoflow.mcp.launch import Start
from texoflow.mcp.lock import LOCK_NAME, Definition, Lock, problem_in, write_lock
from texoflow.project import CONFIG_NAME, Project, ToolConfig
from texoflow.security.hidden import exact
from texoflow.security.permissions import is_provider_key
from texoflow.security.secrets import allowed_hosts
from texoflow.spec.common import SECRET_PREFIX, check_identifier
from texoflow.spec.yamlio import atomic_write, read_text

MAX_OTHERS = 60
_DOWNLOADS = frozenset({"npx", "uvx", "docker", "podman"})


def _project() -> Project:
    return Project.find(Path.cwd())


def _server(project: Project, name: str) -> McpConfig:
    config = project.config.mcp.get(name)
    if config is None:
        known = ", ".join(project.config.mcp) or "none"
        raise TexoError(
            f"There is no MCP server '{name}' in {CONFIG_NAME}. Known: {known}.",
            f'Add [mcp.{name}] with command = [...] or url = "...", or correct the name.',
            code="unknown_server",
        )
    return config


def _at_a_terminal() -> bool:
    return sys.stdin.isatty() and sys.stdout.isatty()


def _ask(question: str) -> bool:
    import typer  # noqa: PLC0415 - fast start-up

    return bool(typer.confirm(question, default=False))


# ---------------------------------------------------------------- list, untrust


def servers() -> int:
    """List the servers of the project and whether they are trusted. Starts none."""
    project = _project()
    if not project.config.mcp:
        where = escape("[mcp.<name>]")
        out.say(f"This project uses no MCP servers. They go into {CONFIG_NAME} under {where}.")
        return EXIT_OK
    rows = []
    for name, config in project.config.mcp.items():
        state, _ = launch.state(project, name)
        tools = ", ".join(project.config.tools_of(name)) or "none"
        rows.append((name, config.describe(), tools, state))
    out.table(("SERVER", "WHAT", "TOOLS", "STATE"), rows)
    return EXIT_OK


def untrust(name: str) -> int:
    """Take the trust in a server back."""
    project = _project()
    if trust.forget(project, name):
        out.status("ok", "ok", f"'{escape(name)}' is no longer trusted for this project.")
    else:
        out.say(f"'{escape(name)}' was not trusted for this project. Nothing was changed.")
    return EXIT_OK


# ---------------------------------------------------------------- trust


def check(name: str) -> int:
    """Say what the server is now and whether it is trusted. Starts nothing."""
    project = _project()
    _server(project, name)
    state, why = launch.state(project, name)
    good = state == launch.TRUSTED
    out.status(state, "ok" if good else "warning", escape(why or f"'{name}' may be used."))
    if state != launch.BROKEN:
        value = f"{name}:{trust.pin(project, name).hash}"
        out.say("For a computer without a person, such as CI, set there:")
        out.say(f"  {trust.ENV_TRUST}={value}")
    return EXIT_OK if good else EXIT_PROBLEMS


def decide(name: str, add: Sequence[str]) -> int:
    """Show a server, start it if the person agrees, show its tools, and ask again."""
    project = _project()
    config = _server(project, name)
    _check_keys(project, name, config)
    start = launch.prepare(project, name) if config.command else None
    seen = trust.pin(project, name)
    before = trust.agreement(project, name)
    _show_server(project, name, config, start)
    if before is not None:
        out.say()
        if before.hash == seen.hash:
            out.say("It is as it was when you last trusted it.")
        else:
            out.say("Changed since you last trusted it:")
            for line in trust.differences(before.content, seen.content):
                out.say(f"  - {escape(line)}")
    if not _at_a_terminal():
        raise TexoError(
            "Nothing was trusted: only a person at a terminal can do that.",
            f"Run texo mcp trust {name} yourself. For CI, set {trust.ENV_TRUST} to what "
            f"texo mcp trust {name} --check prints.",
            code="no_terminal",
        )
    out.say()
    if not _ask("Start it now, to see its tools" if start else "Connect to it, to see its tools"):
        out.status("stopped", "muted", "Nothing was started and nothing was trusted.")
        return EXIT_PROBLEMS
    if config.command and program_name(config.command[0]) in _DOWNLOADS:
        out.say("[muted]Starting. The first time, this also downloads it.[/muted]")
    offered = _look(project, name, start)
    wanted = _wanted(project, name, offered, add)
    if not wanted:
        _offer(name, offered)
        return EXIT_PROBLEMS
    _show_tools(name, wanted, offered, before.content if before is not None else {})
    out.say()
    if not _ask(f"Trust '{name}' with {plural(len(wanted), 'tool')} in this project"):
        out.status("stopped", "muted", "Nothing was trusted.")
        return EXIT_PROBLEMS
    _save(project, name, seen, offered, [tool for tool in wanted if tool in add], start)
    out.status("trusted", "ok", f"'{escape(name)}' may be used in this project on this computer.")
    out.say(f"Its tools are saved in {LOCK_NAME}. Commit that file together with {CONFIG_NAME}.")
    return EXIT_OK


def _check_keys(project: Project, name: str, config: McpConfig) -> None:
    for secret in config.secrets:
        if is_provider_key(project, secret):
            raise TexoError(
                f"The MCP server '{name}' would get '{secret}', a model provider's key.",
                "Model keys are only sent to their model provider. Store a separate key for the "
                "server with: texo secrets set <name>",
                code="provider_key",
            )


def _show_server(project: Project, name: str, config: McpConfig, start: Start | None) -> None:
    """Everything that decides what will happen, before anything does."""
    if start is None:
        out.say(f"MCP server '{escape(name)}': a service at {escape(config.host)}")
        out.say(f"  Address    {escape(config.url)}")
        for secret in config.secrets:
            out.say(f"  Secret     it gets '{escape(secret)}' with every request")
        out.say("What your workflows send to its tools leaves this computer.")
        return
    out.say(f"MCP server '{escape(name)}': a program that runs on this computer")
    out.say(f"  Program    {escape(start.program)}")
    for number, arg in enumerate(start.args):
        out.say(f"  {'Arguments' if number == 0 else '':9}  {escape(exact(arg) or '(empty)')}")
    for key, text in config.env.items():
        if text.startswith(SECRET_PREFIX):
            secret = text.removeprefix(SECRET_PREFIX)
            hosts = ", ".join(sorted(allowed_hosts(secret)))
            bound = f", stored for {hosts}" if hosts else ""
            out.say(f"  Secret     {escape(key)} gets '{escape(secret)}'{escape(bound)}")
        else:
            out.say(f"  Setting    {escape(key)} = {escape(exact(text))}")
    files = trust.pin(project, name).content["files"]
    compared = [place for place, kind in files.items() if len(kind) == 64]
    for place in compared[:5]:
        out.say(f"  Checked    {escape(place)}")
    if len(compared) > 5:
        out.say(f"  {'':9}  and {plural(len(compared) - 5, 'more file')}")
    out.say(
        "It runs with your own rights: it can read, change and send everything that you can. The "
        "permissions of a workflow do not hold it back."
    )
    for line in _cautions(config):
        out.say(line)


def _cautions(config: McpConfig) -> list[str]:
    command = config.command or []
    found = []
    date = {"npx": "--before", "uvx": "--exclude-newer"}.get(program_name(command[0]))
    if date is not None and not any(part.startswith(date) for part in command):
        found.append(
            "The version of the package is fixed, but not those of the packages it depends on. "
            f"Add {date} with a date to fix them too."
        )
    if compared := [place for _, place in config.places() if place == PROJECT]:
        found.append(
            f"It gets the whole project ({escape(compared[0])}), with its code and settings. A "
            "folder of its own is safer."
        )
    if config.secrets:
        found.append("Once it has a secret, nothing limits where the program sends it.")
    return found


def _look(project: Project, name: str, start: Start | None) -> dict[str, Definition]:
    from texoflow.mcp.client import look, sdk  # noqa: PLC0415 - needs the extra

    sdk()
    return asyncio.run(look(project, name, start))


def _wanted(
    project: Project, server: str, offered: Mapping[str, Definition], add: Sequence[str]
) -> dict[str, ToolConfig]:
    """The tools to decide about: those in ``[tools.*]``, and those to be added."""
    found = {tool.server_tool: tool for tool in project.config.tools_of(server).values()}
    for tool in add:
        found.setdefault(tool, ToolConfig.model_validate({"mcp": f"{server}:{tool}"}))
    for tool in found:
        if tool not in offered:
            names = ", ".join(sorted(offered)[:MAX_OTHERS]) or "none"
            raise TexoError(
                f"The MCP server '{server}' has no tool '{tool}'. It offers: {names}.",
                f'Correct the name in {CONFIG_NAME}, as mcp = "{server}:<tool>".',
                code="unknown_tool",
            )
        if why := problem_in(tool, offered[tool]):
            raise TexoError(
                f"The tool '{tool}' of the MCP server '{server}' {why}.",
                "It cannot be used. Report it to the makers of the server, or use another tool.",
                code="mcp_definition",
            )
    return found


def _offer(name: str, offered: Mapping[str, Definition]) -> None:
    """The server was started, but the project uses none of its tools yet."""
    out.say()
    out.say(f"It offers {plural(len(offered), 'tool')}:")
    for tool, definition in list(offered.items())[:MAX_OTHERS]:
        first = definition.description.strip().split("\n")[0][:100]
        out.say(f"  | {escape(tool)}  [muted]{escape(first)}[/muted]")
    out.say()
    out.say("This project uses none of them yet, so nothing was trusted. Name the ones you want:")
    out.say(f"  texo mcp trust {escape(name)} --add <tool>")


def _show_tools(
    server: str,
    wanted: Mapping[str, ToolConfig],
    offered: Mapping[str, Definition],
    before: Mapping[str, Any],
) -> None:
    """Each tool in full, as a model will read it, or that it is as this person knows it."""
    known = before.get("definitions") or {}
    for tool, config in wanted.items():
        definition = offered[tool]
        out.say()
        labels = [
            "its answers are untrusted",
            f"reads_private = {str(config.reads_private).lower()}",
            f"outbound = {str(config.outbound).lower()}",
        ]
        out.say(f"[name]{escape(tool)}[/name]  {', '.join(labels)}")
        if known.get(tool) == definition.compared:
            out.say("  Unchanged since you last trusted it.")
            continue
        out.say("  Models are told:" if tool not in known else "  Changed. Models are now told:")
        out.say(framed(_as_text(definition)))
    others = sorted(set(offered) - set(wanted))
    if others:
        out.say()
        shown = ", ".join(others[:MAX_OTHERS]) + (", ..." if len(others) > MAX_OTHERS else "")
        out.say(f"Offered, but not used by this project: {escape(shown)}")
    out.say()
    out.say(
        "reads_private and outbound say what a tool can do, and decide whether a workflow is safe. "
        f"They start at true. If you know better, set them under {escape('[tools.*]')} in "
        f"{CONFIG_NAME}."
    )


def _as_text(definition: Definition) -> str:
    parts = [definition.description or "(no description)"]
    parts.append("Takes: " + json.dumps(definition.input_schema, ensure_ascii=False, indent=2))
    if definition.output_schema is not None:
        given = json.dumps(definition.output_schema, ensure_ascii=False, indent=2)
        parts.append(f"Gives: {given}")
    if definition.hints:
        claims = ", ".join(f"{k}: {v}" for k, v in definition.hints.items())
        parts.append(f"It says of itself (nobody checked): {claims}")
    return "\n\n".join(parts)


def _save(  # noqa: PLR0917 - internal; called in one place
    project: Project,
    server: str,
    seen: trust.Pin,
    offered: Mapping[str, Definition],
    added: Sequence[str],
    start: Start | None,
) -> None:
    """Write the new tools, the lock and the trust, if the server is still what was shown."""
    settings = project.root / CONFIG_NAME
    text = read_text(settings)
    try:
        if added:
            atomic_write(settings, text.rstrip("\n") + "\n" + _entries(project, server, added))
        now = Project.load(project.root)
        _check_same(server, seen, trust.pin(now, server))
        used = {tool.server_tool for tool in now.config.tools_of(server).values()}
        lock = {**now.lock().servers, server: {name: offered[name] for name in sorted(used)}}
        write_lock(now.root, Lock(lock))
        now = Project.load(project.root)
        pinned = trust.pin(now, server)
        _check_same(server, seen, pinned)
        trust.agree(now, pinned, str(start.program) if start is not None else "")
    except BaseException:
        if added:
            atomic_write(settings, text)
        raise


def _check_same(server: str, seen: trust.Pin, now: trust.Pin) -> None:
    """What is trusted must be what was on the screen, not what was written in the meantime."""
    if any(now.content[part] != seen.content[part] for part in ("settings", "files")):
        raise TexoError(
            f"The MCP server '{server}' changed while you were looking at it.",
            f"Nothing was trusted. Run it again: texo mcp trust {server}",
            code="mcp_changed",
        )


def _entries(project: Project, server: str, tools: Sequence[str]) -> str:
    """``[tools.*]`` for new tools, with the labels written out so that they are seen."""
    text = ""
    for tool in tools:
        name = re.sub(r"\W+", "_", tool, flags=re.ASCII).strip("_")
        try:
            check_identifier(name, "the tool")
        except ValueError:
            name = f"{server}_{name}"
        if name in project.config.tools:
            name = f"{server}_{name}"
        text += (
            f'\n[tools.{name}]\nmcp = "{server}:{tool}"\n'
            "reads_private = true   # false if it never reads private data\n"
            "outbound = true        # false if it cannot send data anywhere\n"
        )
    return text


__all__ = ["check", "decide", "servers", "untrust"]
