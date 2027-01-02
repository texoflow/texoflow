"""``texo doctor``: check the setup and scan the project for API keys that leaked into files.

A found key is reported by file, line and kind only; the key itself is never printed. ``.env``
files are not opened (Texo Flow keeps keys in the OS keychain), but their presence is noted.
Model servers on this computer are asked whether they are ready (``servers.py``); nothing else is
contacted.
"""

from __future__ import annotations

import codecs
import os
import sys
from collections.abc import Iterator
from dataclasses import dataclass, field
from importlib.util import find_spec
from pathlib import Path
from typing import TYPE_CHECKING
from urllib.parse import urlsplit

from texoflow.cli import output as out
from texoflow.cli.commands import _argument, plural
from texoflow.cli.output import escape
from texoflow.errors import SpecError, TexoError
from texoflow.project import CONFIG_NAME, Project, ProviderConfig
from texoflow.providers._sdk import DEFAULT_URLS
from texoflow.providers.pricing import is_local
from texoflow.security.redact import key_kind, key_matches, redact
from texoflow.security.secrets import env_allowed
from texoflow.spec.nodes import HttpNode
from texoflow.spec.yamlio import FLOW_SUFFIX

if TYPE_CHECKING:
    from texoflow.cli.servers import Server
    from texoflow.compile import Plan
    from texoflow.security.secrets import DefaultSource


@dataclass
class Used:
    """What the workflows and agents of a project need."""

    models: set[tuple[str, str]]
    """(Provider, model)."""
    secrets: dict[str, str] = field(default_factory=dict)
    """By name: who uses it."""
    hosts: dict[str, set[str]] = field(default_factory=dict)
    """By name of the secret: where ``http`` steps send it."""


_PACKAGES = {
    "openai_compat": ("openai", "openai"),
    "anthropic": ("anthropic", "anthropic"),
    "gemini": ("gemini", "google.genai"),
}
"""For each kind of provider: the extra of texoflow, and the package it brings."""
SKIP_DIRS = frozenset(
    {
        ".git",
        ".hg",
        ".svn",
        ".texo",
        ".venv",
        "venv",
        "env",
        "node_modules",
        "__pycache__",
        ".mypy_cache",
        ".ruff_cache",
        ".pytest_cache",
        ".tox",
        ".nox",
        "dist",
        "build",
        "site-packages",
    }
)
MAX_FILE_BYTES = 2_000_000
MAX_FILES = 50_000
_SNIFF_BYTES = 8192


@dataclass(frozen=True)
class Leak:
    """A place in a file that looks like a key. The key itself is not kept."""

    path: str
    line: int
    kind: str


def _is_env_file(name: str) -> bool:
    lower = name.lower()
    return lower.startswith(".env") or lower.endswith(".env")


@dataclass
class Scan:
    """What a look through the project found, and what it could not look at."""

    leaks: list[Leak] = field(default_factory=list)
    env_files: list[str] = field(default_factory=list)
    """Found, not opened."""
    skipped: list[str] = field(default_factory=list)
    """Files too large to read, or that could not be opened."""
    cut_short: bool = False
    """The project has more than ``MAX_FILES`` files; the rest were not read."""


def _files(root: Path, found: Scan) -> Iterator[Path]:
    count = 0
    for folder, dirs, names in os.walk(root, followlinks=False):
        dirs[:] = sorted(d for d in dirs if d not in SKIP_DIRS and not d.endswith(".egg-info"))
        for name in sorted(names):
            count += 1
            if count > MAX_FILES:
                found.cut_short = True
                return
            yield Path(folder) / name


def _decode(data: bytes) -> str | None:
    """The text in ``data``; None for a binary file.

    Windows PowerShell writes UTF-16 for ``>`` and ``Out-File``, which is full of zero bytes.
    """
    if data.startswith((codecs.BOM_UTF16_LE, codecs.BOM_UTF16_BE)):
        return data.decode("utf-16", errors="replace")
    if b"\x00" in data[:_SNIFF_BYTES]:
        return None
    return data.decode("utf-8", errors="replace")


def scan(folder: Path, root: Path | None = None) -> Scan:
    """Look for leaked keys in the text files under ``folder``; they are named from ``root`` on."""
    found = Scan()
    for path in _files(folder, found):
        relative = path.relative_to(root or folder).as_posix()
        if _is_env_file(path.name):
            found.env_files.append(relative)
            continue
        try:
            if path.is_symlink() or not path.is_file():
                continue
            with path.open("rb") as file:
                data = file.read(MAX_FILE_BYTES + 1)
        except OSError:
            found.skipped.append(relative)
            continue
        text = _decode(data)
        if text is None:
            continue
        if len(data) > MAX_FILE_BYTES:
            found.skipped.append(relative)
        for number, line in enumerate(text.splitlines(), start=1):
            for match in key_matches(line):
                found.leaks.append(Leak(relative, number, key_kind(match)))
    return found


def doctor(path: Path | None) -> int:
    """``texo doctor``: check the project, its keys and model servers, and look for leaks."""
    from texoflow.cli.commands import EXIT_OK, EXIT_PROBLEMS, flow_files  # noqa: PLC0415

    problems = 0
    version = ".".join(map(str, sys.version_info[:3]))
    out.status("ok", "ok", f"Python {version}")
    start = (path or Path.cwd()).resolve()
    if not start.exists():
        raise TexoError(
            f"There is no folder {start.as_posix()}.", "Check the path.", code="no_folder"
        )
    if not start.is_dir():
        raise TexoError(
            f"{start.as_posix()} is a file, not a folder.",
            "Give the folder that it is in.",
            code="no_folder",
        )
    project: Project | None = None
    try:
        project = Project.find(start)
        out.status("ok", "ok", f"{CONFIG_NAME} in {escape(project.root.as_posix())}")
    except SpecError as exc:
        first = exc.diagnostics[0]
        if first.code == "no_project":
            out.status(
                "note", "muted", f"no {CONFIG_NAME} here; run 'texo init' to start a project"
            )
        else:
            problems += 1
            for d in exc.diagnostics:
                out.diagnostic(d)
    root = project.root if project is not None else start
    if project is not None:
        _check_packages(project)
        found_in = Used(models=_agent_models(project))
        broken = _check_flows(project, flow_files(project), found_in)
        problems += _check_keys(project, found_in) + broken
        problems += _check_servers(project, found_in.models)
        problems += _check_mcp(project)
        _check_gitignore(project.root)
    # A folder that was named is what gets read; without one it is the whole project.
    folder = start if path is not None else root
    found = scan(folder, root)
    leaks = found.leaks
    for env in found.env_files:
        out.status(
            "note",
            "warning",
            f"{escape(redact(env))} exists. "
            + (
                "TEXO_ALLOW_ENV_SECRETS is set, so keys in the project's own .env are used. Keep "
                "it out of git."
                if env_allowed()
                else "Texo Flow never reads it; keep keys in the OS keychain "
                "(texo secrets set <name>) and keep .env files out of git."
            ),
        )
    _say_unread(found)
    if leaks:
        problems += len(leaks)
        for leak in leaks:
            out.status(
                "leak",
                "blocked",
                f"{escape(redact(leak.path))}:{leak.line}: looks like {escape(leak.kind)}",
            )
        out.say(
            "  Fix: remove the key from the file, revoke it with its provider (it may already "
            "be in git history), then store a new one with: texo secrets set <name>"
        )
    else:
        where = escape(folder.name or folder.as_posix())
        whole = not (found.skipped or found.cut_short)
        said = f"no API keys found in {where}" if whole else "no API keys in the files it read"
        out.status("ok" if whole else "note", "ok" if whole else "warning", said)
    out.say()
    if problems:
        out.status("failed", "error", f"{problems} problem{'s' if problems != 1 else ''} found")
        return EXIT_PROBLEMS
    out.status("ok", "ok", "everything looks right")
    return EXIT_OK


def _say_unread(found: Scan) -> None:
    """Name what was not read, so that "no keys found" never claims too much."""
    if found.skipped:
        names = ", ".join(escape(n) for n in found.skipped[:5])
        more = f" and {len(found.skipped) - 5} more" if len(found.skipped) > 5 else ""
        out.status(
            "note",
            "warning",
            f"not read to the end (over {MAX_FILE_BYTES // 1_000_000} MB, or could not be "
            f"opened): {names}{more}",
        )
    if found.cut_short:
        out.status(
            "note",
            "warning",
            f"only the first {MAX_FILES:,} files were read; run texo doctor <folder> on parts "
            "of the project",
        )


def _check_packages(project: Project) -> None:
    """Name the packages that are missing. A note only: tests on recordings run without them."""
    for name, provider in sorted(project.config.providers.items()):
        if provider.kind in _PACKAGES:
            extra, package = _PACKAGES[provider.kind]
            try:
                found = find_spec(package) is not None
            except ModuleNotFoundError:  # the parent of google.genai
                found = False
            if not found:
                out.status(
                    "note",
                    "warning",
                    f"provider '{escape(name)}' needs the '{package}' package before it can "
                    f'answer. Install it with: pip install "texoflow{escape(f"[{extra}]")}"',
                )


def _check_mcp(project: Project) -> int:
    """Whether the project's MCP servers could be used. Starts none."""
    if not project.config.mcp:
        return 0
    from texoflow.mcp import launch  # noqa: PLC0415 - most projects have none

    if find_spec("mcp") is None:
        out.status(
            "note",
            "warning",
            "tools from MCP servers need a package that is not installed. Install it with: "
            f'pip install "texoflow{escape("[mcp]")}"',
        )
    broken = 0
    for name, config in project.config.mcp.items():
        state, why, _ = launch.state(project, name)
        what = f"MCP server '{escape(name)}' ({escape(config.describe())})"
        if state == launch.TRUSTED:
            out.status("ok", "ok", f"{what} is trusted")
        elif state == launch.BROKEN:
            broken += 1
            out.status("problem", "error", f"{what}: {escape(why)}")
        else:
            out.status(
                "note",
                "warning",
                f"{what} is not trusted on this computer: nothing that uses it will run. Look at "
                f"it and decide with: texo mcp trust {escape(name)}",
            )
    return broken


def _in_environment(source: DefaultSource, secret: str) -> bool:
    try:
        return source.from_environment(secret)
    except TexoError:  # a name that no environment variable can have
        return False


def _other_host(provider: ProviderConfig) -> str | None:
    """The host a provider's key goes to, unless it is the provider's own or this computer."""
    address = provider.base_url or DEFAULT_URLS[provider.kind]
    host = (urlsplit(address).hostname or "").lower().rstrip(".")
    own = host == urlsplit(DEFAULT_URLS[provider.kind]).hostname
    return None if own or is_local(address) else host


def _check_keys(project: Project, used: Used) -> int:
    """The keys of the providers, and the other secrets that workflows use."""
    from texoflow.security.secrets import default_source, stored_secrets  # noqa: PLC0415

    needed = {
        name: config.secret
        for name, config in project.config.providers.items()
        if config.secret is not None
    }
    if not needed:
        out.status("ok", "ok", "no provider needs a key (local models)")
    others = {name: user for name, user in used.secrets.items() if name not in needed.values()}
    names = {*needed.values(), *others}
    if not names:
        return 0
    source = default_source(project.root)
    given = {s for s in names if _in_environment(source, s)}
    stored: dict[str, list[str]] = {}
    if not given.issuperset(names):
        try:
            stored = stored_secrets()
        except TexoError as exc:
            out.status("problem", "error", escape(exc.message))
            out.say(f"  Fix: {escape(exc.fix)}")
            return 1
    missing = 0
    for provider, secret in sorted(needed.items()):
        host = _other_host(project.config.providers[provider])
        if secret in given:
            out.status(
                "ok",
                "ok",
                f"key '{escape(secret)}' for provider '{escape(provider)}' is in the environment",
            )
        elif secret in stored and host is not None and host not in stored[secret]:
            missing += 1
            out.status(
                "problem",
                "error",
                f"key '{escape(secret)}' for provider '{escape(provider)}' is stored, but may not "
                f"go to {escape(host)}. Fix, if you trust it: texo secrets allow {escape(secret)} "
                f"{escape(host)}",
            )
        elif secret in stored:
            out.status(
                "ok", "ok", f"key '{escape(secret)}' for provider '{escape(provider)}' is stored"
            )
        else:
            missing += 1
            out.status(
                "missing",
                "error",
                f"key '{escape(secret)}' for provider '{escape(provider)}' is not stored. "
                f"Fix: texo secrets set {escape(secret)}",
            )
    for secret, user in sorted(others.items()):
        hosts = sorted(used.hosts.get(secret, set()))
        allowed = hosts if secret in given else stored.get(secret)
        missing += _say_secret(secret, user, hosts, allowed)
    return missing


def _say_secret(secret: str, user: str, hosts: list[str], allowed: list[str] | None) -> int:
    """``allowed``: the hosts that the secret of a workflow may go to, or None if it is missing."""
    what, name = f"secret '{escape(secret)}' for {escape(user)}", escape(secret)
    if allowed is None:
        host = f" --host {escape(hosts[0])}" if hosts else ""
        out.status("missing", "error", f"{what} is not stored. Fix: texo secrets set {name}{host}")
        return 1
    if refused := [escape(host) for host in hosts if host not in allowed]:
        out.status(
            "problem",
            "error",
            f"{what} is stored, but may not go to {refused[0]}. Fix, if you trust it: "
            f"texo secrets allow {name} {refused[0]}",
        )
        return 1
    out.status("ok", "ok", f"{what} is stored")
    return 0


def _agent_models(project: Project) -> set[tuple[str, str]]:
    """The models of the project's agents, each as (provider, model)."""
    try:
        agents = project.agents()
    except SpecError:  # said by the check of the workflows
        return set()
    refs = (project.resolve_model(d.model.model) for d in agents.values())
    return {(ref.provider, ref.model) for ref in refs if ref is not None}


def _plan_models(plan: Plan) -> Iterator[tuple[str, str]]:
    """The models that a workflow's steps use, also inside a loop or a map."""
    for step in plan.nodes.values():
        for ref in (step.model, step.fallback):
            if ref is not None:
                yield ref.provider, ref.model
        if step.body is not None:
            yield from _plan_models(step.body)


def _check_servers(project: Project, used: set[tuple[str, str]]) -> int:
    """Ask the model servers on this computer whether they are ready for ``used``."""
    from texoflow.cli.servers import ask_all, origin  # noqa: PLC0415

    here = {
        name: origin(config.base_url)
        for name, config in sorted(project.config.providers.items())
        if config.kind == "openai_compat" and config.base_url and is_local(config.base_url)
    }
    answers = ask_all(here.values())
    named = {(p, m) for p, _, m in (t.partition(":") for t in project.config.models.values())}
    problems = 0
    for name, address in here.items():
        wanted = {m: (name, m) in used for p, m in sorted(named | used) if p == name}
        problems += _say_server(name, address.partition("//")[2], answers[address], wanted)
    return problems


def _say_server(provider: str, address: str, server: Server, wanted: dict[str, bool]) -> int:
    """Say what was found. ``wanted``: the provider's models, and whether something uses them."""
    who, place = f"provider '{escape(provider)}'", escape(redact(address))
    if not server.running:
        if any(wanted.values()):
            out.status(
                "problem",
                "error",
                f"{who}: no model server answers at {place}, and this project uses its models. "
                "Fix: start it (for Ollama: start the Ollama app or run 'ollama serve'), or "
                f"correct base_url in {CONFIG_NAME}",
            )
            return 1
        out.status(
            "note",
            "muted",
            f"{who}: no model server answers at {place}. No workflow or agent uses its models",
        )
        return 0
    what = "Ollama is running" if server.is_ollama else "a server answers"
    out.status("ok", "ok", f"{who}: {what} at {place}")
    if server.is_ollama and server.pulled is None:
        out.status("note", "warning", "Ollama did not say which models it has")
    return sum(_say_model(model, server, used=used) for model, used in wanted.items())


def _say_model(model: str, server: Server, *, used: bool) -> int:
    """Say whether Ollama has this model. Returns 1 if one that is used is missing, else 0."""
    from texoflow.cli.servers import SHORT_CONTEXT, full_name  # noqa: PLC0415

    if server.pulled is None:
        return 0
    name, key = escape(redact(model)), full_name(model)
    if key not in server.pulled:
        command = escape(_argument(redact(model), "<model>"))
        out.status(
            "missing" if used else "note",
            "error" if used else "muted",
            f"{name} is not pulled. Fix: ollama pull {command}"
            + ("" if used else " (no workflow or agent uses it yet)"),
        )
        return int(used)
    size = server.contexts.get(key)
    if size is None:
        out.status("ok", "ok", f"{name} is pulled")
    elif size > SHORT_CONTEXT:
        out.status("ok", "ok", f"{name} is loaded, with a context of {size:,} tokens")
    else:
        out.status(
            "note",
            "warning",
            f"{name} is loaded with a context of only {size:,} tokens. Ollama cuts longer prompts "
            "without an error. To raise it, set OLLAMA_CONTEXT_LENGTH, for example to 16384, and "
            "start Ollama again",
        )
    return 0


def _hosts_of_secrets(plan: Plan) -> Iterator[tuple[str, str]]:
    """The secrets that ``http`` steps send, each with the host it goes to."""
    for step in plan.nodes.values():
        if isinstance(step.spec, HttpNode) and step.spec.auth is not None:
            host = urlsplit(step.spec.url).hostname or ""
            yield step.spec.auth.secret, host.lower().rstrip(".")
        if step.body is not None:
            yield from _hosts_of_secrets(step.body)


def _check_flows(project: Project, paths: list[Path], used: Used) -> int:
    """Check every workflow, and note what they need in ``used``."""
    from texoflow.compile import compile_document  # noqa: PLC0415
    from texoflow.spec.yamlio import load_flow  # noqa: PLC0415

    broken = 0
    for path in paths:
        try:
            result = compile_document(load_flow(path), project)
            broken += bool(result.errors)
            if result.plan is not None:
                used.models.update(_plan_models(result.plan))
                for secret, host in _hosts_of_secrets(result.plan):
                    used.hosts.setdefault(secret, set()).add(host)
                for server in project.config.mcp.values():
                    if server.host is not None:
                        for secret in server.secrets:
                            used.hosts.setdefault(secret, set()).add(server.host)
                name = path.name.removesuffix(FLOW_SUFFIX)
                for secret in result.plan.secrets:
                    used.secrets.setdefault(secret, f"workflow '{name}'")
        except SpecError:
            broken += 1
    if broken:
        out.status(
            "problem", "error", f"{broken} of {len(paths)} workflows have errors; see texo lint"
        )
        return 1
    out.status("ok", "ok", f"{plural(len(paths), 'workflow')} without errors")
    return 0


def _check_gitignore(root: Path) -> None:
    """Say so if the run history could end up in git."""
    ignore = root / ".gitignore"
    lines = (
        {line.strip() for line in ignore.read_text(encoding="utf-8", errors="replace").splitlines()}
        if ignore.is_file()
        else set()
    )
    own = root / ".texo" / ".gitignore"  # written with the run history
    if not lines & {".texo", ".texo/", "/.texo", "/.texo/"} and not own.is_file():
        out.status(
            "note",
            "warning",
            ".texo/ (run history) is not in .gitignore; add it so inputs and results stay local",
        )


__all__ = ["Leak", "Scan", "doctor", "scan"]
