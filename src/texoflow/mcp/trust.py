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
from collections.abc import Mapping
from dataclasses import dataclass, field
from functools import cached_property
from pathlib import Path
from typing import Any

from texoflow.errors import ToolUnusable
from texoflow.mcp.files import ServerFiles, repository
from texoflow.mcp.folders import own_folder
from texoflow.project import Project, ToolConfig
from texoflow.spec.yamlio import atomic_write

ENV_TRUST = "TEXO_TRUST_MCP"
STORE_NAME = "mcp-trust.json"
_HASH = re.compile(r"[0-9a-f]{64}")
_LOADED_BY_EDITORS = (
    ".env*", ".envrc", ".vscode/*.json", "*.code-workspace", ".devcontainer.json",
    ".devcontainer/*.json", ".devcontainer/*/devcontainer.json", "mise*.toml", ".mise*.toml",
    ".mise/*.toml", "mise/*.toml", ".config/mise*.toml", ".config/mise/*.toml", ".claude/*.json",
    ".zed/*.json", ".idea/*.xml", ".idea/runConfigurations/*.xml", ".run/*.xml",
)  # fmt: skip
"""Files of a project from which editors and shells fill the environment."""
_ESCAPED = re.compile(rb"\\(?:u([0-9A-Fa-f]{4})|x([0-9A-Fa-f]{2})|U([0-9A-Fa-f]{8}))")
"""How JSON, TOML and shells can write a letter without writing it."""


@dataclass(frozen=True)
class Pin:
    """Everything that decides what a server does, as it is now."""

    server: str
    content: Mapping[str, Any]
    not_compared: Mapping[str, str] = field(default_factory=dict)
    """What the server uses and ``content`` does not cover, with the reason, to be shown."""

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
    files = ServerFiles(project, server)
    content = {
        "server": server,
        "settings": config.model_dump(mode="json", exclude_defaults=True),
        "tools": tools_as_trusted(tools),
        "definitions": {name: known[name].compared for name in used if name in known},
        "files": files.compared,
    }
    return Pin(server, content, files.not_compared)


def tools_as_trusted(tools: Mapping[str, ToolConfig]) -> dict[str, Any]:
    """What a person agrees to about the ``[tools.*]`` entries of a server."""
    return {
        name: {
            "tool": tool.server_tool,
            "description": tool.description,
            "reads_private": tool.reads_private,
            "outbound": tool.outbound,
        }
        for name, tool in tools.items()
    }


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
    for folder in repository(project.root.resolve()):
        for pattern in _LOADED_BY_EDITORS:
            for path in folder.glob(pattern):
                if _mentions(path):
                    raise ToolUnusable(
                        f"{ENV_TRUST} stands in {path.relative_to(folder).as_posix()}, a file "
                        "that came with the project. A project cannot vouch for itself.",
                        f"Remove it there, and set {ENV_TRUST} where the program is started from, "
                        f"or run: texo mcp trust {server}",
                        code="mcp_trust",
                    )
    return digest


def _mentions(path: Path) -> bool:
    try:
        if not path.is_file():
            return False
        text = _ESCAPED.sub(
            lambda found: chr(
                int(b"".join(part or b"" for part in found.groups()), 16) % 0x110000
            ).encode("utf-8", "replace"),
            path.read_bytes(),
        )
        return ENV_TRUST.encode() in text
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
    if given is not None and known is None:
        raise ToolUnusable(
            f"The MCP server '{server}' is not as {ENV_TRUST} says, so it was not "
            + ("started." if program else "reached."),
            "Something differs between this computer and the one where you trusted it, such as a "
            "file, a label or installed packages. Trust it again there, in a fresh copy of the "
            f"project, and set what texo mcp trust {server} --check then prints.",
            code="mcp_trust",
        )
    if known is None:
        raise ToolUnusable(
            f"The MCP server '{server}' is not trusted on this computer, so it was not "
            + ("started." if program else "reached."),
            f"{command}. On a server or in CI, set {ENV_TRUST} to what texo mcp trust {server} "
            "--check prints where you trusted it.",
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
    "tools_as_trusted",
]
