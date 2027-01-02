"""What the person at this computer agreed to start or reach.

A project names programs to run, and projects are cloned. So a server is used only after
``texo mcp trust`` has shown this person everything that decides what happens: the command, its
settings, the files it names, the labels of its tools and their definitions. All of that goes into
one hash. The answer is kept outside the project, for this folder, this hash and this program, so
any change asks again, also one that comes with ``git pull``.

A computer with nobody at it (a server, CI) gives the hash in ``TEXO_TRUST_MCP`` instead.
"""

from __future__ import annotations

import hashlib
import json
import os
import re
from collections.abc import Iterator, Mapping
from dataclasses import dataclass
from functools import cached_property
from pathlib import Path
from typing import Any

from texoflow.errors import ToolUnusable
from texoflow.mcp.command import PROJECT, script_of
from texoflow.mcp.folders import own_folder
from texoflow.project import Project
from texoflow.spec.yamlio import atomic_write

ENV_TRUST = "TEXO_TRUST_MCP"
STORE_NAME = "mcp-trust.json"
MAX_SCRIPT_FILES = 500
MAX_FILE_BYTES = 50_000_000
_NOT_COMPARED = frozenset({"__pycache__", "node_modules", ".venv", "venv", ".git"})
"""Python's caches are not used (``launch.python_cache``); the others can hold a million files."""
_HASH = re.compile(r"[0-9a-f]{64}")
_LOADED_BY_EDITORS = (
    ".env*", ".envrc", ".vscode/*.json", ".devcontainer/*.json", ".devcontainer.json", "mise.toml",
    ".mise.toml", ".claude/*.json", ".idea/*.xml", ".idea/runConfigurations/*.xml",
)  # fmt: skip
"""Files of a project from which editors and shells fill the environment."""


@dataclass(frozen=True)
class Pin:
    """Everything that decides what a server does, as it is now."""

    server: str
    content: Mapping[str, Any]

    @cached_property
    def hash(self) -> str:
        """The same on every computer for the same project."""
        text = json.dumps(self.content, sort_keys=True, ensure_ascii=True)
        return hashlib.sha256(text.encode("ascii")).hexdigest()


def pin(project: Project, server: str) -> Pin:
    """What a server is at this moment. Reads files, starts nothing."""
    config = project.config.mcp[server]
    tools = project.config.tools_of(server)
    known = project.lock().servers.get(server, {})
    used = sorted({tool.server_tool for tool in tools.values()})
    content = {
        "server": server,
        "settings": config.model_dump(mode="json", exclude_defaults=True),
        "tools": {
            name: {
                "tool": tool.server_tool,
                "description": tool.description,
                "reads_private": tool.reads_private,
                "outbound": tool.outbound,
            }
            for name, tool in tools.items()
        },
        "definitions": {name: known[name].compared for name in used if name in known},
        "files": _files(project, server),
    }
    return Pin(server, content)


# ---------------------------------------------------------------- files of the project


def place_in(project: Project, server: str, place: str) -> Path:
    """The path behind ``{project}/...``; refused if it leaves the project."""
    relative = place.removeprefix(PROJECT).strip("/")
    path = project.resolve_path(relative or ".")
    if path is None:
        raise ToolUnusable(
            f"The MCP server '{server}' names {place}, which leads out of the project.",
            "Name a file or folder inside the project, without links that lead elsewhere.",
            code="mcp_command",
        )
    return path


def _files(project: Project, server: str) -> dict[str, str]:
    """What each ``{project}/...`` is: a folder, missing, or a file with the hash of its text.

    A script counts with its whole folder. It can load any file beside it, and the libraries it
    uses may find a file there under the name of a module they wanted. Installed packages in that
    folder are left out, and ``texo mcp trust`` says so.
    """
    config = project.config.mcp[server]
    command = config.command or []
    script = script_of(command) if command else None
    found: dict[str, str] = {}
    for where, place in config.places():
        path = place_in(project, server, place)
        if place in config.data:
            found[place] = "data"
        elif where == script:
            found |= _script(project, server, place, path)
        elif path.is_dir():
            found[place] = "folder"
        else:
            found[place] = _hash(path, server) if path.is_file() else "missing"
    return found


def _script(project: Project, server: str, place: str, path: Path) -> dict[str, str]:
    if not path.is_file():
        what = "is a folder, not a script" if path.is_dir() else "is not there"
        raise ToolUnusable(
            f"The MCP server '{server}' starts {place}, which {what}.",
            f"Correct command under [mcp.{server}] in texo.toml.",
            code="mcp_command",
        )
    root = project.root.resolve()
    if path.parent == root:
        raise ToolUnusable(
            f"The MCP server '{server}' starts {place}, which lies directly in the project.",
            "Move it into a folder of its own, such as servers/, with the files it needs. All "
            "files beside a server count as its code, so here every change in the project would "
            "ask for trust again.",
            code="mcp_command",
        )
    data = {place_in(project, server, name) for name in project.config.mcp[server].data}
    found = {}
    for file in _beside(path.parent, server):
        if file not in data:
            name = f"{PROJECT}/{file.relative_to(root).as_posix()}"
            found[name] = _hash(file, server)
    return found


def _beside(folder: Path, server: str) -> Iterator[Path]:
    """Every file in a script's folder, however deep. Python's own caches are not used."""
    count = 0
    for here, folders, names in os.walk(folder):
        folders[:] = sorted(name for name in folders if name not in _NOT_COMPARED)
        for name in [*folders, *names]:
            path = Path(here, name)
            if path.resolve() != path:
                raise ToolUnusable(
                    f"The folder of the MCP server '{server}' holds a link: {path.as_posix()}.",
                    "Copy what it leads to into the folder; changes behind a link are not seen.",
                    code="mcp_command",
                )
        for name in sorted(names):
            count += 1
            if count > MAX_SCRIPT_FILES:
                raise ToolUnusable(
                    f"The folder of the MCP server '{server}' holds more than "
                    f"{MAX_SCRIPT_FILES} files.",
                    "Move the server into a folder of its own, with only the files it needs.",
                    code="mcp_command",
                )
            yield Path(here, name)


def _hash(path: Path, server: str) -> str:
    """The same for both kinds of line ends: git writes files differently on Windows."""
    try:
        if path.stat().st_size > MAX_FILE_BYTES:
            raise ToolUnusable(
                f"The MCP server '{server}' uses {path.as_posix()}, which is larger than "
                f"{MAX_FILE_BYTES // 1_000_000} MB.",
                f"If it is data that changes, name it in data under [mcp.{server}].",
                code="mcp_command",
            )
        data = path.read_bytes()
    except OSError as exc:
        raise ToolUnusable(
            f"The MCP server '{server}' uses {path.as_posix()}, which cannot be read "
            f"({type(exc).__name__}).",
            "Check that the file is not locked and that you may read it.",
            code="mcp_command",
        ) from None
    return hashlib.sha256(data.replace(b"\r\n", b"\n")).hexdigest()


# ---------------------------------------------------------------- what was agreed to


@dataclass(frozen=True)
class Agreement:
    """One answer of this person: this project may use this server, as it was then."""

    hash: str
    program: str
    """The full path of the program that was shown; empty for a service."""
    content: Mapping[str, Any]


def _store() -> Path:
    return own_folder() / STORE_NAME


def _read() -> dict[str, dict[str, Any]]:
    path = _store()
    try:
        if path.is_symlink() or not path.is_file():
            return {}
        data = json.loads(path.read_text(encoding="utf-8"))
        return dict(data["projects"]) if data["version"] == 1 else {}
    except (OSError, ValueError, KeyError, TypeError, RecursionError):
        return {}  # nothing is trusted, and trusting writes the file anew


def _write(projects: dict[str, dict[str, Any]]) -> None:
    path = _store()
    if path.is_symlink():
        raise ToolUnusable(
            f"{path.as_posix()} is a link, so nothing was saved.",
            "Delete it and try again.",
            code="mcp_folder",
        )
    kept = {name: servers for name, servers in sorted(projects.items()) if servers}
    atomic_write(path, json.dumps({"version": 1, "projects": kept}, indent=1) + "\n")
    path.chmod(0o600)


def _key(project: Project) -> str:
    root = project.root.resolve()
    if _store().is_relative_to(root):
        raise ToolUnusable(
            f"The project folder {root.as_posix()} holds Texo Flow's own folder, so a project "
            "could write what you trust.",
            "Put texo.toml into a folder of its own.",
            code="mcp_folder",
        )
    return os.path.normcase(str(root))


def agreement(project: Project, server: str) -> Agreement | None:
    """What this person last agreed to for a server, whether or not it still holds."""
    entry = _read().get(_key(project), {}).get(server)
    try:
        return Agreement(**entry) if entry is not None else None
    except TypeError:
        return None


def agree(project: Project, pinned: Pin, program: str) -> None:
    """Keep this person's yes."""
    projects = _read()
    entry = Agreement(pinned.hash, program, pinned.content)
    projects.setdefault(_key(project), {})[pinned.server] = vars(entry)
    _write(projects)


def forget(project: Project, server: str) -> bool:
    """Take the yes back. False if there was none."""
    projects = _read()
    if projects.get(_key(project), {}).pop(server, None) is None:
        return False
    _write(projects)
    return True


# ---------------------------------------------------------------- the check before each start


def from_environment(project: Project, server: str) -> str | None:
    """The hash that the operator gives for a server in ``TEXO_TRUST_MCP``."""
    for entry in os.environ.get(ENV_TRUST, "").split(","):
        name, _, digest = entry.strip().partition(":")
        if name == server and _HASH.fullmatch(digest):
            break
    else:
        return None
    for pattern in _LOADED_BY_EDITORS:
        for path in project.root.glob(pattern):
            if _mentions(path):
                raise ToolUnusable(
                    f"{ENV_TRUST} stands in {path.relative_to(project.root).as_posix()}, a file "
                    "of the project. A project cannot vouch for itself.",
                    f"Remove it there, and set {ENV_TRUST} where the program is started from, or "
                    f"run: texo mcp trust {server}",
                    code="mcp_trust",
                )
    return digest


def _mentions(path: Path) -> bool:
    try:
        return path.is_file() and ENV_TRUST.encode() in path.read_bytes()
    except OSError:
        return True  # it cannot be ruled out


def check(project: Project, pinned: Pin, program: str) -> bool:
    """Raise unless this server may be used as it is now. True if the environment said so."""
    server = pinned.server
    command = f"Look at it and decide with: texo mcp trust {server}"
    missing = [
        tool.server_tool
        for tool in project.config.tools_of(server).values()
        if tool.server_tool not in pinned.content["definitions"]
    ]
    if missing:
        raise ToolUnusable(
            f"mcp.lock does not say what the tool '{missing[0]}' of the MCP server '{server}' is.",
            command,
            code="mcp_trust",
        )
    given = from_environment(project, server)
    if given == pinned.hash:
        return True
    known = agreement(project, server)
    if known is None:
        raise ToolUnusable(
            f"The MCP server '{server}' is not trusted on this computer, so it was not "
            + ("started." if program else "reached."),
            f"{command}. On a server or in CI, set {ENV_TRUST} to what texo mcp trust {server} "
            "--check prints.",
            code="mcp_trust",
        )
    if known.hash != pinned.hash:
        raise ToolUnusable(
            f"The MCP server '{server}' has changed since you trusted it: "
            f"{'; '.join(differences(known.content, pinned.content)[:3])}.",
            command,
            code="mcp_trust",
        )
    if os.path.normcase(known.program) != os.path.normcase(program):
        raise ToolUnusable(
            f"The MCP server '{server}' would now start {program}, not {known.program}.",
            command,
            code="mcp_trust",
        )
    return False


def differences(before: Mapping[str, Any], now: Mapping[str, Any]) -> list[str]:
    """What changed, in words, such as ``settings.command`` or ``files {project}/server.py``."""
    found = []
    words = {
        "settings": "the setting '{}'",
        "tools": "[tools.{}]",
        "definitions": "the definition of '{}'",
        "files": "the file {}",
    }
    for part, text in words.items():
        old, new = before.get(part) or {}, now.get(part) or {}
        for name in sorted({*old, *new}):
            if old.get(name) != new.get(name):
                how = "is new" if name not in old else "is gone" if name not in new else "differs"
                found.append(f"{text.format(name)} {how}")
    return found or ["something differs"]


__all__ = [
    "ENV_TRUST",
    "Agreement",
    "Pin",
    "agree",
    "agreement",
    "check",
    "differences",
    "forget",
    "from_environment",
    "pin",
    "place_in",
]
