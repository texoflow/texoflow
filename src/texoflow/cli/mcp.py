"""``texo mcp``: look at an MCP server, decide about it, and take the decision back.

Only a person at a terminal can say yes. What a server says about itself is always set apart with
a bar at the left, so that it cannot pass for a question of Texo Flow.
"""

from __future__ import annotations

import asyncio
import json
import re
import sys
from collections.abc import Collection, Mapping, Sequence
from pathlib import Path
from typing import Any

from texoflow.cli import output as out
from texoflow.cli.commands import EXIT_OK, EXIT_PROBLEMS, plural
from texoflow.cli.output import escape, framed
from texoflow.errors import TexoError
from texoflow.mcp import launch, trust
from texoflow.mcp.command import program_name
from texoflow.mcp.config import McpConfig
from texoflow.mcp.files import places_with_workflows
from texoflow.mcp.launch import Start
from texoflow.mcp.lock import LOCK_NAME, TOOL_NAME, Definition, Lock, problem_in, write_lock
from texoflow.project import CONFIG_NAME, Project, ToolConfig
from texoflow.security.hidden import exact
from texoflow.security.secrets import allowed_hosts
from texoflow.spec.common import SECRET_PREFIX, check_identifier
from texoflow.spec.yamlio import atomic_write, read_text

MAX_OTHERS = 60
WIDTH = 100
"""A longer value gets a bar at its left: where the terminal breaks it, it could imitate a line."""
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
        state = launch.state(project, name).word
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
    """Say whether the server is trusted as it is now, and the value for CI. Starts nothing.

    The value is a person's yes, so there is none before somebody looked at the server.
    """
    project = _project()
    _server(project, name)
    state, why, fix = launch.state(project, name)
    if state != launch.TRUSTED:
        out.status(state, "warning", escape(why))
        out.say(f"  Fix: {escape(fix)}")
        return EXIT_PROBLEMS
    out.status(state, "ok", f"'{escape(name)}' may be used.")
    out.say("For a computer without a person, such as CI, set there:")
    out.say(f"  {trust.ENV_TRUST}={name}:{trust.pin(project, name).hash}")
    return EXIT_OK


def decide(name: str, add: Sequence[str]) -> int:
    """Show a server, start it if the person agrees, show its tools, and ask again."""
    project = _project()
    config = _server(project, name)
    _check_keys(project, name, config)
    start = launch.prepare(project, name) if config.command else None
    seen = trust.pin(project, name)
    before = trust.agreement(project, name)
    _show_server(project, config, seen, start)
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
            f"texo mcp trust {name} --check prints where you trusted it.",
            code="no_terminal",
        )
    out.say()
    if not _ask("Start it now, to see its tools" if start else "Connect to it, to see its tools"):
        out.status("stopped", "muted", "Nothing was started and nothing was trusted.")
        return EXIT_PROBLEMS
    if config.command and program_name(config.command[0]) in _DOWNLOADS:
        out.say("[muted]Starting. The first time, this also downloads it.[/muted]")
    offered = _look(project, seen, start)
    added = _added(project, name, add)
    wanted = {**project.config.tools_of(name), **added}
    _check_offered(name, wanted, offered)
    if not wanted:
        _offer(name, offered)
        return EXIT_PROBLEMS
    _show_tools(wanted, offered, before.content if before is not None else {})
    out.say()
    if not _ask(f"Trust '{name}' with {plural(len(wanted), 'tool')} in this project"):
        out.status("stopped", "muted", "Nothing was trusted.")
        return EXIT_PROBLEMS
    _save(project, seen, offered, added, start)
    out.status("trusted", "ok", f"'{escape(name)}' may be used in this project on this computer.")
    out.say(f"Its tools are saved in {LOCK_NAME}. Commit that file together with {CONFIG_NAME}.")
    return EXIT_OK


def _check_keys(project: Project, name: str, config: McpConfig) -> None:
    for secret in config.secrets:
        if launch.is_model_key(project, secret):
            raise TexoError(
                f"The MCP server '{name}' would get '{secret}', a model provider's key.",
                "Model keys are only sent to their model provider. Store a separate key for the "
                "server with: texo secrets set <name>",
                code="provider_key",
            )


def _show_server(project: Project, config: McpConfig, seen: trust.Pin, start: Start | None) -> None:
    """Everything that decides what will happen, before anything does."""
    if start is None:
        out.say(f"MCP server '{escape(seen.server)}': a service at {escape(config.host)}")
        _value("Address", config.url or "")
        for secret in config.secrets:
            how = f"in the header {config.token_header}" if config.token_header else "as its token"
            _value("Secret", f"it gets '{secret}' with every request, {how}{_bound(secret)}")
        out.say("What your workflows send to its tools leaves this computer.")
        return
    out.say(f"MCP server '{escape(seen.server)}': a program that runs on this computer")
    _value("Program", str(start.program))
    for number, arg in enumerate(start.args):
        _value("Arguments" if number == 0 else "", exact(arg) or "(empty)")
    for key, text in config.env.items():
        if text.startswith(SECRET_PREFIX):
            secret = text.removeprefix(SECRET_PREFIX)
            _value("Secret", f"{key} gets '{secret}'{_bound(secret)}")
        else:
            _value("Setting", f"{key} = {exact(text)}")
    compared = [place for place, kind in seen.content["files"].items() if len(kind) == 64]
    for place in compared[:5]:
        _value("Checked", place)
    if len(compared) > 5:
        _value("", f"and {plural(len(compared) - 5, 'more file')}")
    for place, why in seen.not_compared.items():
        _value("Unchecked", f"{place}, {why}")
    out.say(
        "It runs with your own rights: it can read, change and send everything that you can. The "
        "permissions of a workflow do not hold it back."
    )
    for line in _cautions(project, seen.server):
        out.say(line)


def _value(what: str, text: str) -> None:
    """One line with a name at the left, or a block with bars for a long value."""
    if len(text) > WIDTH:
        out.say(f"  {what}")
        out.say(framed(text))
    else:
        out.say(f"  {what:9}  {escape(text)}")


def _bound(secret: str) -> str:
    hosts = ", ".join(sorted(allowed_hosts(secret)))
    return f", stored for {hosts}" if hosts else ""


def _cautions(project: Project, server: str) -> list[str]:
    config = project.config.mcp[server]
    command = config.command or []
    found = []
    date = {"npx": "--before", "uvx": "--exclude-newer"}.get(program_name(command[0]))
    if date is not None and not any(part.startswith(date) for part in command):
        found.append(
            "The version of the package is fixed, but not those of the packages it depends on. "
            f"Add {date} with a date to fix them too."
        )
    if places := places_with_workflows(project, server):
        found.append(
            f"It gets {escape(places[0])}, which holds workflows, settings or code of this "
            "project. A server that writes there can change what runs later. A folder of its own "
            "is safer."
        )
    if config.secrets:
        found.append("Once it has a secret, nothing limits where the program sends it.")
    return found


def _look(project: Project, seen: trust.Pin, start: Start | None) -> dict[str, Definition]:
    from texoflow.mcp.client import look, sdk  # noqa: PLC0415 - needs the extra

    sdk()
    return asyncio.run(look(project, seen, start))


def _added(project: Project, server: str, add: Sequence[str]) -> dict[str, ToolConfig]:
    """The ``[tools.*]`` entries to write for ``--add``, by the names they will have."""
    used = {tool.server_tool for tool in project.config.tools_of(server).values()}
    found: dict[str, ToolConfig] = {}
    for tool in dict.fromkeys(add):
        if tool in used:
            continue
        if not TOOL_NAME.fullmatch(tool):
            raise TexoError(
                f"'{tool}' cannot be the name of a tool.",
                f"See what the server offers with: texo mcp trust {server}",
                code="unknown_tool",
            )
        name = re.sub(r"\W+", "_", tool, flags=re.ASCII).strip("_")
        try:
            check_identifier(name, "the tool")
        except ValueError:
            name = f"{server}_{name}"
        if name in project.config.tools or name in found:
            name = f"{server}_{name}"
        found[name] = ToolConfig.model_validate({"mcp": f"{server}:{tool}"})
    return found


def _names(tools: Collection[str]) -> str:
    """Names that a server gave, as long as they are names; the others are only counted."""
    good = sorted(tool for tool in tools if TOOL_NAME.fullmatch(tool))
    odd = len(tools) - len(good)
    parts = good[:MAX_OTHERS]
    if len(good) > MAX_OTHERS:
        parts.append(f"{len(good) - MAX_OTHERS} more")
    if odd:
        parts.append(f"{odd} with names that tools may not have")
    return ", ".join(parts) or "none"


def _check_offered(
    server: str, wanted: Mapping[str, ToolConfig], offered: Mapping[str, Definition]
) -> None:
    for tool in dict.fromkeys(config.server_tool for config in wanted.values()):
        if tool not in offered:
            raise TexoError(
                f"The MCP server '{server}' has no tool '{tool}'. It offers: {_names(offered)}.",
                f'Correct the name in {CONFIG_NAME}, as mcp = "{server}:<tool>".',
                code="unknown_tool",
            )
        if why := problem_in(tool, offered[tool]):
            raise TexoError(
                f"The tool '{tool}' of the MCP server '{server}' {why}.",
                "It cannot be used. Report it to the makers of the server, or use another tool.",
                code="mcp_definition",
            )


def _offer(name: str, offered: Mapping[str, Definition]) -> None:
    """The server was started, but the project uses none of its tools yet."""
    out.say()
    out.say(f"It offers {plural(len(offered), 'tool')}:")
    good = [tool for tool in offered if TOOL_NAME.fullmatch(tool)]
    for tool in good[:MAX_OTHERS]:
        first = offered[tool].description.strip().split("\n")[0][:WIDTH]
        out.say(f"  | {escape(tool)}  [muted]{escape(exact(first))}[/muted]")
    if left := len(offered) - len(good[:MAX_OTHERS]):
        out.say(f"  and {left} more")
    out.say()
    out.say("This project uses none of them yet, so nothing was trusted. Name the ones you want:")
    out.say(f"  texo mcp trust {escape(name)} --add <tool>")


def _show_tools(
    wanted: Mapping[str, ToolConfig],
    offered: Mapping[str, Definition],
    before: Mapping[str, Any],
) -> None:
    """Each tool in full, as a model will read it, or that it is as this person knows it."""
    known = before.get("definitions") or {}
    for tool in dict.fromkeys(config.server_tool for config in wanted.values()):
        definition = offered[tool]
        out.say()
        out.say(f"[name]{escape(tool)}[/name]")
        # Two entries can give one tool different labels: all of them count.
        for name, config in wanted.items():
            if config.server_tool == tool:
                labels = (
                    f"reads_private = {str(config.reads_private).lower()}, "
                    f"outbound = {str(config.outbound).lower()}"
                )
                out.say(f"  In this project: {escape(name)}, {labels}")
                if config.description:
                    out.say("  Models are told this text of the project, not the server's:")
                    out.say(framed(config.description))
        if known.get(tool) == definition.compared:
            out.say("  The server describes it as when you last trusted it.")
            continue
        out.say(
            "  The server describes it so, for models to read:"
            if tool not in known
            else "  Changed. The server now describes it so, for models to read:"
        )
        out.say(framed(_as_text(definition)))
    if others := set(offered) - {config.server_tool for config in wanted.values()}:
        out.say()
        out.say(f"Offered, but not used by this project: {escape(_names(others))}")
    out.say()
    out.say(
        "What a tool answers is never trusted. reads_private and outbound say what it can do, and "
        "decide whether a workflow is safe. They start at true. If you know better, set them under "
        f"{escape('[tools.*]')} in {CONFIG_NAME}."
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


def _save(
    project: Project,
    seen: trust.Pin,
    offered: Mapping[str, Definition],
    added: Mapping[str, ToolConfig],
    start: Start | None,
) -> None:
    """Write the new tools, the lock and the trust, if everything is still what was shown."""
    server = seen.server
    settings, lock_file = project.root / CONFIG_NAME, project.root / LOCK_NAME
    text = read_text(settings)
    lock_text = read_text(lock_file) if lock_file.is_file() else None
    used = {tool.server_tool for tool in {**project.config.tools_of(server), **added}.values()}
    shown = {
        **seen.content,
        "tools": {**seen.content["tools"], **trust.tools_as_trusted(added)},
        "definitions": {tool: offered[tool].compared for tool in sorted(used)},
    }
    try:
        if added:
            atomic_write(settings, text.rstrip("\n") + "\n" + _entries(added))
        known = Project.load(project.root).lock().servers
        write_lock(
            project.root,
            Lock({**known, server: {tool: offered[tool] for tool in sorted(used)}}),
        )
        now = Project.load(project.root)
        pinned = trust.pin(now, server)
        _check_same(shown, pinned)
        trust.agree(now, pinned, str(start.program) if start is not None else "")
    except BaseException:
        if added:
            atomic_write(settings, text)
        if lock_text is None:
            lock_file.unlink(missing_ok=True)
        else:
            atomic_write(lock_file, lock_text)
        raise


def _check_same(shown: Mapping[str, Any], now: trust.Pin) -> None:
    """What is trusted must be what was on the screen, not what was written in the meantime."""
    if now.content != shown:
        raise TexoError(
            f"The MCP server '{now.server}' changed while you were looking at it: "
            f"{'; '.join(trust.differences(shown, now.content)[:3])}.",
            f"Nothing was trusted. Run it again: texo mcp trust {now.server}",
            code="mcp_changed",
        )


def _entries(added: Mapping[str, ToolConfig]) -> str:
    """``[tools.*]`` for new tools, with the labels written out so that they are seen."""
    return "".join(
        f'\n[tools.{name}]\nmcp = "{tool.mcp}"\n'
        "reads_private = true   # false if it never reads private data\n"
        "outbound = true        # false if it cannot send data anywhere\n"
        for name, tool in added.items()
    )


__all__ = ["check", "decide", "servers", "untrust"]
