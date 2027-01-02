"""Turns a server's ``command`` into one exact program with its arguments and environment.

The program is searched for here and named by its full path. Left to the system, Windows would
look in the folder the program is started from first, and a project could answer for ``npx``.
"""

from __future__ import annotations

import os
import re
import sys
import threading
from collections.abc import Callable, Mapping
from dataclasses import dataclass
from pathlib import Path
from typing import NamedTuple, TextIO
from urllib.parse import unquote

from texoflow.errors import SpecError, ToolUnusable
from texoflow.mcp.command import (
    PLACE,
    PYTHON,
    is_python,
    option_value,
    program_name,
    script_of,
    started_by,
)
from texoflow.mcp.config import McpConfig
from texoflow.mcp.files import place_in
from texoflow.mcp.trust import check, pin
from texoflow.project import Project
from texoflow.security.hidden import visible
from texoflow.security.permissions import is_provider_key
from texoflow.security.redact import redact
from texoflow.spec.common import SECRET_PREFIX

WINDOWS = sys.platform == "win32"
_EXTENSIONS = (".com", ".exe", ".bat", ".cmd")
_BATCH = (".bat", ".cmd")
_BATCH_UNSAFE = re.compile(r'["%!^&|<>()\r\n]')
"""Characters with a meaning for ``cmd``, which runs batch files; quotes do not always stop it."""
_MODEL_KEYS = frozenset({"openai", "anthropic", "gemini"})
"""What our guide and templates call the keys of model providers."""
KEPT_ERRORS = 8_192
SHOWN_ERRORS = 1_500
_FROM = {
    "npx": "It comes with Node.js.",
    "node": "It is part of Node.js.",
    "uvx": "It comes with uv.",
    "docker": "It is part of Docker.",
    "podman": "It is part of Podman.",
}


@dataclass(frozen=True)
class Start:
    """One exact program and what it is given."""

    program: Path
    args: tuple[str, ...]
    """Without secrets: those go into the environment, right before the start."""

    def environment(
        self, project: Project, config: McpConfig, server: str, folder: Path
    ) -> dict[str, str]:
        """The values of ``env`` that are no secrets, and a ``PATH`` without the project."""
        found = {
            "PATH": os.pathsep.join(str(place) for place in _path(project)),
            # Any program can start Python. See ``python_cache``.
            "PYTHONPYCACHEPREFIX": str(folder / "cache"),
        }
        for name, text in config.env.items():
            if not text.startswith(SECRET_PREFIX):
                found[name] = _filled(project, server, text)
        return found

    def python_cache(self, folder: Path, at: int | None) -> tuple[str, ...]:
        """The arguments, with Python's caches moved to ``folder``. See ``python_code`` for ``at``.

        A ``__pycache__`` beside a script can hold other code than the script's own text, which is
        all that a person saw. The environment says the same, but ``-I`` and ``-E`` ignore that.
        """
        if at is None:
            return self.args
        before, rest = self.args[: at - 1], self.args[at - 1 :]
        return (*before, "-X", f"pycache_prefix={folder / 'cache'}", *rest)


def prepare(project: Project, server: str) -> Start:
    """Find the program and fill in the places. Starts nothing."""
    command = project.config.mcp[server].command or []
    program = _find(project, server, command[0])
    args = tuple(_filled(project, server, part) for part in command[1:])
    for part in (*command, *project.config.mcp[server].env.values()):
        _check_outside(project, server, part)
    if program.suffix.lower() in _BATCH:
        for arg in args:
            if found := _BATCH_UNSAFE.search(arg):
                raise ToolUnusable(
                    f"The MCP server '{server}' would pass '{found.group()}' to "
                    f"{program.name}, where it can mean another command.",
                    "Remove it from command, or from the name of the project's folder.",
                    code="mcp_command",
                )
    return Start(program, args)


def is_model_key(project: Project, secret: str) -> bool:
    """Whether a secret is a model provider's key, also if this project has no such provider."""
    return is_provider_key(project, secret) or secret.casefold() in _MODEL_KEYS


TRUSTED, NOT_TRUSTED, BROKEN = "trusted", "not trusted", "cannot start"


class State(NamedTuple):
    """Whether a server could be used right now, and if not, why and what to do."""

    word: str
    why: str = ""
    fix: str = ""


def state(project: Project, server: str) -> State:
    """What would happen if a workflow used this server now. Starts nothing."""
    command = project.config.mcp[server].command
    try:
        pinned = pin(project, server)
        program = str(prepare(project, server).program) if command else ""
    except (ToolUnusable, SpecError) as error:  # SpecError: the lock file is broken
        return State(BROKEN, error.message, error.fix)
    try:
        check(project, pinned, program)
    except ToolUnusable as error:
        return State(NOT_TRUSTED, error.message, error.fix)
    return State(TRUSTED)


def python_code(config: McpConfig) -> int | None:
    """Where the script, or the ``-m`` of a module, stands in the command of a Python server."""
    command = config.command or []
    if not command:
        return None
    program, first = started_by(command)
    return (script_of(command) or command.index("-m", first)) if is_python(program) else None


def _filled(project: Project, server: str, part: str) -> str:
    """``--root={project}/notes`` with the full path."""
    found = PLACE.fullmatch(part)
    if not found:
        return part
    flag = found["flag"] or ""
    return flag + str(place_in(project, server, part[len(flag) :]))


def _check_outside(project: Project, server: str, part: str) -> None:
    """A full path into the project would not be looked at when the files are compared.

    It can also stand in the middle of a part, as in ``file:///C:/...`` or ``path=C:/...``.
    """
    root = project.root.resolve()
    path = Path(option_value(part))
    inside = path.is_absolute() and path.resolve().is_relative_to(root)
    text = os.path.normcase(unquote(part)).replace("\\", "/")
    for folder in {root, project.root.absolute()}:
        known = os.path.normcase(str(folder)).replace("\\", "/")
        inside = inside or re.search(re.escape(known) + r"(?![\w.-])", text) is not None
    if inside:
        raise ToolUnusable(
            f"The MCP server '{server}' names a place in the project by its full path: {part}",
            "Write {project}/... for it, so that it is right on every computer and changes in it "
            "are noticed.",
            code="mcp_command",
        )


def _path(project: Project) -> list[Path]:
    """The folders of ``PATH``, without the project, the current folder and relative ones."""
    root, here = project.root.resolve(), Path.cwd().resolve()
    found = []
    for entry in os.environ.get("PATH", "").split(os.pathsep):
        folder = Path(entry.strip('"'))
        if not entry or not folder.is_absolute():
            continue
        place = folder.resolve()
        if place != here and not place.is_relative_to(root):
            found.append(folder)
    return found


def _runnable(folder: Path, name: str) -> Path | None:
    if not WINDOWS:
        path = folder / name
        return path if path.is_file() and os.access(path, os.X_OK) else None
    endings = ("",) if name.lower().endswith(_EXTENSIONS) else _EXTENSIONS
    return next((p for end in endings if (p := folder / (name + end)).is_file()), None)


def _find(project: Project, server: str, program: str) -> Path:
    """The full path of the program."""
    if program == PYTHON:
        return Path(sys.executable)
    given = Path(_filled(project, server, program))
    if len(given.parts) > 1:
        if given.is_absolute() and (found := _runnable(given.parent, given.name)):
            return found
        raise _not_found(server, program, "is not there, or may not be run")
    for folder in _path(project):
        if found := _runnable(folder, program):
            return found
    hint = ""
    if any(
        _runnable(Path(entry), program)
        for entry in os.environ.get("PATH", "").split(os.pathsep)
        if Path(entry).is_absolute()
    ):
        hint = (
            " There is one in the project's own folder, which is not searched: a project could "
            'put any program there. For a Python package write ["{python}", "-m", "<module>"].'
        )
    raise _not_found(server, program, "was not found", hint)


def _not_found(server: str, program: str, what: str, hint: str = "") -> ToolUnusable:
    source = _FROM.get(program_name(program), "")
    return ToolUnusable(
        f"The program '{program}' of the MCP server '{server}' {what}.{hint}",
        f"Install it, or correct command under [mcp.{server}] in texo.toml. {source}".rstrip(),
        code="mcp_command",
    )


def add_secrets(
    environment: Mapping[str, str], config: McpConfig, secret: Callable[[str], str]
) -> dict[str, str]:
    """The environment with the secrets in it. Called right before the start."""
    values = {
        name: secret(text.removeprefix(SECRET_PREFIX))
        for name, text in config.env.items()
        if text.startswith(SECRET_PREFIX)
    }
    return {**environment, **values}


class ErrorOutput:
    """Keeps the end of what a server writes to its error output, to explain a failed start."""

    def __init__(self) -> None:
        reading, writing = os.pipe()
        self.writer: TextIO = os.fdopen(writing, "w", encoding="utf-8")
        self._kept = bytearray()
        self._cut = False
        self._thread = threading.Thread(
            target=self._read, args=(reading,), name="texoflow-mcp-errors", daemon=True
        )
        self._thread.start()

    def _read(self, reading: int) -> None:
        with os.fdopen(reading, "rb", buffering=0) as stream:
            while data := stream.read(4_096):
                self._kept += data
                if len(self._kept) > KEPT_ERRORS:
                    self._cut = True
                    del self._kept[:-KEPT_ERRORS]

    def release(self) -> None:
        """Let go of our end; the reading ends when the server's programs have ended."""
        self.writer.close()

    def text(self) -> str:
        """The last lines, with secrets masked and control characters made visible."""
        self._thread.join(timeout=0.5)
        text = redact(bytes(self._kept).decode("utf-8", "replace"))
        if self._cut:  # the part that is left may begin inside a secret, which nothing masks
            text = text[KEPT_ERRORS // 4 :]
        text = visible(re.sub(r"\x1b\[[0-9;]*[A-Za-z]", "", text)).strip()
        return f"...{text[-SHOWN_ERRORS:]}" if len(text) > SHOWN_ERRORS else text


__all__ = [
    "BROKEN",
    "NOT_TRUSTED",
    "TRUSTED",
    "ErrorOutput",
    "Start",
    "add_secrets",
    "is_model_key",
    "prepare",
    "python_code",
    "state",
]
