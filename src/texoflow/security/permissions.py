"""What a running node may reach: hosts, files and secrets, checked at the moment of use.

A ``Grant`` is a stack of permission layers: the flow's, then (inside an agent node) the agent's
own. A call is allowed only when every layer allows it, so an agent placed in a flow can never
reach more than both the flow and the agent declared. Every refusal is logged and raised as
``PermissionDenied`` with the line to add if the access is intended.
"""

from __future__ import annotations

from collections.abc import Iterable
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
DEPENDENCY_FOLDERS = frozenset(
    {"node_modules", "bower_components", "venv", "site-packages", "__pycache__"}
)
"""Installed packages: code that runs later, and far too many files to look through."""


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


_STAR, _ANY, _ONE, _FOLDERS, _INSIDE = "*", "**", "?", "**/", "**/ entered"


@cache
def _pattern_parts(pattern: str) -> tuple[tuple[str, bool], ...]:
    """The pattern as (wildcard or character, whether it is a wildcard)."""
    parts: list[tuple[str, bool]] = []
    i = 0
    while i < len(pattern):
        if pattern.startswith(_FOLDERS, i):
            parts += [(_FOLDERS, True), (_INSIDE, True)]
            i += 3
        elif pattern.startswith(_ANY, i):
            parts.append((_ANY, True))
            i += 2
        else:
            parts.append((pattern[i], pattern[i] in "*?"))
            i += 1
    return tuple(parts)


def _reach(parts: tuple[tuple[str, bool], ...], places: Iterable[int]) -> set[int]:
    """These places in the pattern, and the ones after wildcards that may stand for nothing."""
    found: set[int] = set()
    waiting = list(places)
    while waiting:
        at = waiting.pop()
        if at in found:
            continue
        found.add(at)
        if at < len(parts) and parts[at] in {(_STAR, True), (_ANY, True)}:
            waiting.append(at + 1)
        elif at < len(parts) and parts[at] == (_FOLDERS, True):
            waiting += [at + 1, at + 2]
    return found


def _after(part: tuple[str, bool], character: str) -> tuple[int, ...]:
    """How far ``character`` moves a match on from this part: 0 stays, 1 is the next part."""
    text, wildcard = part
    if not wildcard:
        return (1,) if text == character else ()
    if text == _ANY:
        return (0,)
    if text == _INSIDE:
        return (0, 1) if character == "/" else (0,)
    if character == "/" or text == _FOLDERS:
        return ()
    return (0,) if text == _STAR else (1,)


def _glob_matches(pattern: str, path: str) -> bool:
    """``*`` within one folder, ``**`` across folders, ``?`` one character.

    All places the match could be at are followed together, one character at a time. A regular
    expression tries them one after the other, which takes minutes for a pattern with many stars.
    """
    parts = _pattern_parts(pattern)
    places = _reach(parts, [0])
    for character in path:
        places = _reach(
            parts,
            [at + n for at in places if at < len(parts) for n in _after(parts[at], character)],
        )
        if not places:
            return False
    return len(parts) in places


def path_matches(relative: str, patterns: tuple[str, ...] | list[str]) -> bool:
    """Whether a project-relative POSIX path matches any pattern (a folder grants its contents).

    ``./data`` is ``data``, and ``.`` is the project folder: the same as ``**``.
    """
    for pattern in patterns:
        clean = pattern.strip("/")
        while clean.startswith("./"):
            clean = clean[2:].strip("/")
        if clean == ".":
            clean = "**"
        if not any(c in clean for c in "*?"):
            if relative == clean or relative.startswith(clean + "/"):
                return True
        elif _glob_matches(clean, relative):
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
        """A grant with one layer."""
        return cls((permissions,), (label,))

    def narrow(self, permissions: Permissions, label: str) -> Grant:
        """This grant, further limited by an agent's own permissions."""
        return Grant((*self.layers, permissions), (*self.labels, label))

    @property
    def private_network(self) -> bool:
        """Whether every layer allows addresses on this computer and in the local network."""
        return bool(self.layers) and all(layer.private_network for layer in self.layers)

    def hosts(self) -> tuple[str, ...]:
        """The first layer's hosts (for display; checks use ``allows_host``)."""
        return tuple(self.layers[0].network) if self.layers else ()

    def allows_host(self, host: str) -> bool:
        """Whether every layer lists ``host``."""
        return bool(self.layers) and all(host_allowed(host, layer.network) for layer in self.layers)

    def allows_file(self, relative: str, mode: FileMode) -> bool:
        """Whether every layer lists this path of the project. What may be written may be read."""
        if not self.layers:
            return False
        return all(
            path_matches(relative, layer.files.read if mode == "read" else layer.files.write)
            or (mode == "read" and path_matches(relative, layer.files.write))
            for layer in self.layers
        )

    def refuses_read(self, relative: str) -> str:
        """Who refuses this file ("flow", "agent 'researcher'"), when ``allows_file`` is False."""
        for layer, label in zip(self.layers, self.labels, strict=True):
            if not path_matches(relative, [*layer.files.read, *layer.files.write]):
                return label
        return "flow"

    def check_host(self, host: str, *, node: str | None, what: str) -> None:
        """Raise ``PermissionDenied``, naming the layer that refuses, unless all allow ``host``."""
        for layer, label in zip(self.layers, self.labels, strict=True):
            if not host_allowed(host, layer.network):
                denied(
                    f"{what} may not reach {host}: it is not in the {label}'s permissions.network.",
                    f"Add {host} to permissions.network of the {label} if this is intended.",
                    node,
                )
        if not self.layers:
            denied(
                f"{what} may not reach {host}: nothing here allows network access.",
                f"Add permissions: {{network: [{host}]}} to the flow or agent file.",
                node,
            )

    def check_secret(self, name: str, *, node: str | None) -> None:
        """Raise ``PermissionDenied`` unless every layer declares this secret."""
        if not self.layers:
            denied(
                f"Secret '{name}' is not declared.",
                f"Add permissions: {{secrets: [{name}]}} to the flow or agent file.",
                node,
            )
        for layer, label in zip(self.layers, self.labels, strict=True):
            if name not in layer.secrets:
                denied(
                    f"Secret '{name}' is not declared by the {label}.",
                    f"Add '{name}' to permissions.secrets of the {label}.",
                    node,
                )

    def check_file(
        self,
        project: Project,
        path: str,
        mode: FileMode,
        *,
        node: str | None,
        prompts: Iterable[str] = (),
    ) -> Path:
        """The real path to read or write, after every check; raises PermissionDenied.

        ``prompts`` are the prompt and instructions files in use, which are never writable.
        """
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
                f"File '{shown}' may not be written by a flow: it is code, settings or "
                "instructions that something runs or reads later.",
                "Write results to a data folder, like out/report.md.",
                node,
            )
        if mode == "write" and any(_same_file(resolved, project, name) for name in prompts):
            denied(
                f"File '{shown}' may not be written: the project uses it as a prompt or "
                "instructions.",
                "Write results to another file, like out/report.md.",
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
            denied(
                f"The file '{shown}' may not be used: nothing here allows file access.",
                f"Add permissions: {{files: {{{mode}: ['{shown}']}}}} to the flow or agent file.",
                node,
            )
        return resolved


_SECRET_NAMES = frozenset(
    {
        ".git", ".texo", ".ssh", ".aws", ".azure", ".gnupg", ".kube", ".docker",
        ".npmrc", ".pypirc", ".netrc", "_netrc", ".git-credentials", ".pgpass", ".vault-token",
    }
)  # fmt: skip
_SECRET_PREFIXES = (".env", "id_rsa", "id_ed25519", "id_ecdsa", "id_dsa")
_SECRET_SUFFIXES = (
    ".env", ".pem", ".key", ".ppk", ".p12", ".pfx", ".pkcs12", ".jks", ".keystore", ".gpg", ".kdbx",
)  # fmt: skip

# Files a flow may never write, whatever its permissions say: code and settings that run
# later (a tool module, texo.toml, an agent file, CI) would turn a write into code execution,
# and instructions for a coding agent (CLAUDE.md) would steer it. Names are compared in lower
# case. Every path with a part starting with "." is refused too (.github, .claude, .mcp.json).
_CODE_SUFFIXES = (
    ".py", ".pyw", ".pyc", ".pyd", ".pyx", ".pyz", ".pth", ".ipynb",
    ".sh", ".bash", ".zsh", ".fish", ".ksh", ".csh", ".command", ".ps1", ".psm1", ".psd1", ".bat",
    ".cmd",
    ".vbs", ".vbe", ".jse", ".wsf", ".wsh", ".hta", ".exe", ".dll", ".so", ".dylib",
    ".lnk", ".url", ".desktop", ".reg",
    ".js", ".mjs", ".cjs", ".jsx", ".ts", ".mts", ".cts", ".tsx", ".vue", ".svelte",
    ".rb", ".pl", ".php", ".lua", ".go", ".rs", ".java", ".kt", ".cs", ".swift", ".c", ".cc",
    ".cpp", ".h", ".hpp",
    ".mk", ".cmake", ".gradle", ".kts", ".dockerfile", ".tf", ".tf.json", ".lock",
    ".props", ".targets", ".csproj", ".vbproj", ".fsproj", ".vcxproj", ".ex", ".exs", ".nix",
    ".msc", ".ps1xml",
    ".flow.yaml", ".flow.yml", ".agent.yaml", ".agent.yml", ".test.yaml", ".test.yml",
    ".recording.json",
)  # fmt: skip
_CODE_FOLDERS = frozenset({"agents", "workflows", "prompts", *DEPENDENCY_FOLDERS})
_CODE_FILES = frozenset(
    {
        "texo.toml", "claude.md", "claude.local.md", "agents.md", "agents.override.md", "gemini.md",
        "skill.md",
        "pyproject.toml", "setup.cfg", "pipfile", "poetry.toml", "pdm.toml", "uv.toml",
        "pyvenv.cfg", "manifest.in",
        "environment.yml", "environment.yaml",
        "tox.ini", "tox.toml", "pytest.ini", "pytest.toml", "mypy.ini", "ruff.toml", "alembic.ini",
        "package.json", "package-lock.json", "npm-shrinkwrap.json", "pnpm-lock.yaml",
        "pnpm-workspace.yaml",
        "bun.lockb", "bunfig.toml", "deno.json", "deno.jsonc", "tsconfig.json", "jsconfig.json",
        "turbo.json", "nx.json",
        "lerna.json", "vercel.json", "netlify.toml", "wrangler.toml", "fly.toml",
        "cargo.toml", "go.mod", "go.sum", "go.work", "gemfile", "rakefile", "composer.json",
        "pom.xml",
        "makefile", "gnumakefile", "cmakelists.txt", "meson.build", "justfile", "taskfile.yml",
        "taskfile.yaml",
        "dockerfile", "containerfile", "docker-compose.yml", "docker-compose.yaml", "compose.yml",
        "compose.yaml",
        "docker-bake.hcl", "procfile", "vagrantfile",
        "jenkinsfile", "azure-pipelines.yml", "bitbucket-pipelines.yml", "appveyor.yml",
        "cloudbuild.yaml",
        "buildspec.yml", "action.yml", "action.yaml", "codeowners",
        "lefthook.yml", "lefthook.yaml",
    }
)  # fmt: skip
_CODE_PREFIXES = ("dockerfile.", "docker-compose.", "compose.override.")
"""Variants of a file above: ``Dockerfile.dev``, ``docker-compose.prod.yml``."""


def _windows_name(part: str) -> str:
    """How Windows reads a name: no case, no trailing dots or spaces, no ``:stream``.

    ``casefold`` also covers macOS, where a long s (U+017F) in a name opens the file with an s.
    """
    return part.split(":", 1)[0].rstrip(". ").casefold()


def _blocked_part(part: str) -> bool:
    """A path part that names secrets or run history, however Windows would spell it.

    ``.ENV``, ``.env.`` and ``.env::$DATA`` all open ``.env`` on Windows.
    """
    name = _windows_name(part)
    return (
        name in _SECRET_NAMES
        or name.startswith(_SECRET_PREFIXES)
        or name.endswith(_SECRET_SUFFIXES)
    )


def _code_path(parts: tuple[str, ...]) -> bool:
    """Whether writing here could change code, settings or instructions used later."""
    names = [_windows_name(p) for p in parts]
    if not names:
        return True
    last = names[-1]
    return (
        any(n.startswith(".") or n in _CODE_FOLDERS for n in names[:-1])
        or last.startswith((".", *_CODE_PREFIXES))
        or (len(names) == 1 and last in _CODE_FOLDERS)
        or last in _CODE_FILES
        or last.endswith(_CODE_SUFFIXES)
        or (last.startswith(("requirements", "constraints")) and last.endswith((".txt", ".in")))
    )


def _same_file(path: Path, project: Project, name: str) -> bool:
    """Whether ``path`` is the project file ``name``, however either is spelled or linked."""
    other = project.resolve_path(name)
    if other is None:
        return False
    try:
        return path == other or path.samefile(other)
    except OSError:  # one of them does not exist
        return False


def always_blocked(project: Project, path: Path) -> bool:
    """Whether a resolved project path is one flows may never read (secrets, run history)."""
    inside = PurePosixPath(path.relative_to(project.root.resolve()).as_posix())
    return path_matches(inside.as_posix(), ALWAYS_BLOCKED) or any(map(_blocked_part, inside.parts))


def is_provider_key(project: Project, name: str) -> bool:
    """Whether a secret is a configured model provider's key, which only that provider gets.

    Compared without case: a keychain may find ``openai`` under ``OpenAI`` too.
    """
    keys = (p.secret for p in project.config.providers.values())
    return any(key is not None and key.casefold() == name.casefold() for key in keys)


def denied(message: str, fix: str, node: str | None) -> NoReturn:
    """Log a blocked call, then raise it."""
    log.warning("texoflow: blocked: %s%s", message, f" (node '{node}')" if node else "")
    raise PermissionDenied(message, fix, node=node)


__all__ = [
    "ALWAYS_BLOCKED",
    "DEPENDENCY_FOLDERS",
    "Grant",
    "always_blocked",
    "denied",
    "host_allowed",
    "is_provider_key",
    "path_matches",
]
