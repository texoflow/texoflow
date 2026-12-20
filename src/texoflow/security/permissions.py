"""What a running node may reach: hosts, files and secrets, checked at the moment of use.

A ``Grant`` is a stack of permission layers: the flow's, then (inside an agent node) the agent's
own. A call is allowed only when every layer allows it, so an agent placed in a flow can never
reach more than both the flow and the agent declared. Every refusal is logged and raised as
``PermissionDenied`` with the line to add if the access is intended.
"""

from __future__ import annotations

import re
from dataclasses import dataclass
from functools import cache
from pathlib import Path, PurePosixPath
from typing import Literal, NoReturn

from texoflow.errors import PermissionDenied
from texoflow.project import Project
from texoflow.security.redact import log
from texoflow.spec.common import Permissions

FileMode = Literal["read", "write"]

ALWAYS_BLOCKED = (".env", ".env.*", ".texo/**", ".texo", ".git/**", ".git", "**/.env", "**/.env.*")
"""Never readable or writable by a flow, whatever its permissions say."""


def host_allowed(host: str, allowed: tuple[str, ...] | list[str]) -> bool:
    """Exact host names, or ``*.example.com`` for its subdomains (not example.com itself)."""
    host = host.lower().rstrip(".")
    for entry in allowed:
        pattern = entry.lower().rstrip(".")
        if pattern.startswith("*."):
            if host.endswith(pattern[1:]) and host != pattern[2:]:
                return True
        elif host == pattern:
            return True
    return False


@cache
def _glob_regex(pattern: str) -> re.Pattern[str]:
    """``*`` within one folder, ``**`` across folders, ``?`` one character."""
    out = []
    i = 0
    while i < len(pattern):
        if pattern.startswith("**/", i):
            out.append("(?:.*/)?")
            i += 3
        elif pattern.startswith("**", i):
            out.append(".*")
            i += 2
        elif pattern[i] == "*":
            out.append("[^/]*")
            i += 1
        elif pattern[i] == "?":
            out.append("[^/]")
            i += 1
        else:
            out.append(re.escape(pattern[i]))
            i += 1
    return re.compile("".join(out))


def path_matches(relative: str, patterns: tuple[str, ...] | list[str]) -> bool:
    """Whether a project-relative POSIX path matches any pattern (a folder grants its contents)."""
    for pattern in patterns:
        clean = pattern.strip("/")
        if _glob_regex(clean).fullmatch(relative):
            return True
        if not any(c in clean for c in "*?") and relative.startswith(clean + "/"):
            return True
    return False


@dataclass(frozen=True)
class Grant:
    """Permission layers for one node (flow first). Empty layers grant nothing."""

    layers: tuple[Permissions, ...]
    labels: tuple[str, ...] = ()
    """Who declared each layer, for error messages ("flow", "agent 'researcher'")."""

    @classmethod
    def of(cls, permissions: Permissions, label: str = "flow") -> Grant:
        return cls((permissions,), (label,))

    def narrow(self, permissions: Permissions, label: str) -> Grant:
        """This grant, further limited by an agent's own permissions."""
        return Grant((*self.layers, permissions), (*self.labels, label))

    @property
    def private_network(self) -> bool:
        return bool(self.layers) and all(layer.private_network for layer in self.layers)

    def hosts(self) -> tuple[str, ...]:
        """The first layer's hosts (for display; checks use ``allows_host``)."""
        return tuple(self.layers[0].network) if self.layers else ()

    def allows_host(self, host: str) -> bool:
        return bool(self.layers) and all(host_allowed(host, layer.network) for layer in self.layers)

    def allows_secret(self, name: str) -> bool:
        return bool(self.layers) and all(name in layer.secrets for layer in self.layers)

    def allows_file(self, relative: str, mode: FileMode) -> bool:
        if not self.layers:
            return False
        return all(
            path_matches(relative, layer.files.read if mode == "read" else layer.files.write)
            or (mode == "read" and path_matches(relative, layer.files.write))
            for layer in self.layers
        )

    def check_host(self, host: str, *, node: str | None, what: str) -> None:
        for layer, label in zip(self.layers, self.labels, strict=True):
            if not host_allowed(host, layer.network):
                denied(
                    f"{what} may not reach {host}: it is not in the {label}'s permissions.network.",
                    f"Add {host} to permissions.network of the {label} if this is intended.",
                    node,
                )
        if not self.layers:
            denied(f"{what} may not reach {host}.", "Declare permissions.network.", node)

    def check_secret(self, name: str, *, node: str | None) -> None:
        if not self.layers:
            denied(f"Secret '{name}' is not declared.", "Declare permissions.secrets.", node)
        for layer, label in zip(self.layers, self.labels, strict=True):
            if name not in layer.secrets:
                denied(
                    f"Secret '{name}' is not declared by the {label}.",
                    f"Add '{name}' to permissions.secrets of the {label}.",
                    node,
                )

    def check_file(self, project: Project, path: str, mode: FileMode, *, node: str | None) -> Path:
        """The real path to read or write, after every check; raises PermissionDenied."""
        resolved = project.resolve_path(path.replace("\\", "/"))
        if resolved is None:
            denied(
                f"File '{path}' is outside the project folder.",
                "Use a path inside the project, like data/notes.md.",
                node,
            )
        root = project.root.resolve()
        inside = PurePosixPath(resolved.relative_to(root).as_posix())
        shown = inside.as_posix()
        if path_matches(shown, ALWAYS_BLOCKED) or any(map(_blocked_part, inside.parts)):
            denied(
                f"File '{shown}' is never available to flows (secrets and run history).",
                "Keep data the flow needs in another folder.",
                node,
            )
        if mode == "write" and _code_path(inside.parts):
            denied(
                f"File '{shown}' may not be written by a flow: it is code or settings that "
                "run later.",
                "Write results to a data folder, like out/report.md.",
                node,
            )
        for layer, label in zip(self.layers, self.labels, strict=True):
            patterns = layer.files.read if mode == "read" else layer.files.write
            readable = mode == "read" and path_matches(shown, layer.files.write)
            if not (path_matches(shown, patterns) or readable):
                denied(
                    f"The {label} may not {mode} '{shown}': it is not in permissions.files.{mode}.",
                    f"Add '{shown}' (or a folder or pattern covering it) to "
                    f"permissions.files.{mode} of the {label}.",
                    node,
                )
        if not self.layers:
            denied(f"Files may not be {mode}: no permissions.", "Declare permissions.files.", node)
        return resolved


_SECRET_NAMES = frozenset(
    {".git", ".texo", ".ssh", ".aws", ".gnupg", ".npmrc", ".pypirc", ".netrc", ".git-credentials"}
)
_SECRET_SUFFIXES = (".env", ".pem", ".key", ".p12", ".pfx", ".jks", ".keystore")

# Files a flow may never write, whatever its permissions say: code and settings that run
# later (a tool module, texo.toml, an agent file, CI) would turn a write into code execution.
_CODE_SUFFIXES = (
    ".py",
    ".pyw",
    ".pth",
    ".pyc",
    ".sh",
    ".bash",
    ".ps1",
    ".bat",
    ".cmd",
    ".exe",
    ".dll",
    ".so",
    ".dylib",
    ".js",
    ".mjs",
    ".cjs",
    ".ts",
)
_CODE_FOLDERS = frozenset(
    {
        "agents",
        "workflows",
        "prompts",
        ".github",
        ".gitlab",
        ".vscode",
        ".idea",
        ".devcontainer",
        ".circleci",
        ".husky",
        "node_modules",
        ".venv",
        "venv",
    }
)
_CODE_FILES = frozenset(
    {
        "texo.toml",
        "pyproject.toml",
        "setup.py",
        "setup.cfg",
        "requirements.txt",
        "package.json",
        "makefile",
        "dockerfile",
        ".gitignore",
        ".gitattributes",
        ".gitmodules",
        ".pre-commit-config.yaml",
        "tox.ini",
        "noxfile.py",
        "conftest.py",
        ".gitlab-ci.yml",
        ".travis.yml",
        "justfile",
    }
)


def _windows_name(part: str) -> str:
    """How Windows reads a name: no case, no trailing dots or spaces, no ``:stream``."""
    return part.split(":", 1)[0].rstrip(". ").lower()


def _blocked_part(part: str) -> bool:
    """A path part that names secrets or run history, however Windows would spell it.

    ``.ENV``, ``.env.`` and ``.env::$DATA`` all open ``.env`` on Windows.
    """
    name = _windows_name(part)
    return (
        name in _SECRET_NAMES
        or name.startswith((".env", "id_rsa", "id_ed25519", "id_ecdsa"))
        or name.endswith(_SECRET_SUFFIXES)
    )


def _code_path(parts: tuple[str, ...]) -> bool:
    """Whether writing here could change code or settings that run later."""
    names = [_windows_name(p) for p in parts]
    if not names:
        return True
    return (
        any(n in _CODE_FOLDERS for n in names[:-1])
        or (len(names) == 1 and names[0] in _CODE_FOLDERS)
        or names[-1] in _CODE_FILES
        or names[-1].endswith(_CODE_SUFFIXES)
        or (names[-1].startswith("requirements") and names[-1].endswith(".txt"))
    )


def always_blocked(project: Project, path: Path) -> bool:
    """Whether a resolved project path is one flows may never read (secrets, run history)."""
    inside = PurePosixPath(path.relative_to(project.root.resolve()).as_posix())
    return path_matches(inside.as_posix(), ALWAYS_BLOCKED) or any(map(_blocked_part, inside.parts))


def denied(message: str, fix: str, node: str | None) -> NoReturn:
    """Log a blocked call, then raise it."""
    log.warning("texoflow: blocked: %s%s", message, f" (node '{node}')" if node else "")
    raise PermissionDenied(message, fix, node=node)


__all__ = ["ALWAYS_BLOCKED", "Grant", "denied", "host_allowed", "path_matches"]
