"""``texo doctor``: check the setup and scan the project for API keys that leaked into files.

A found key is reported by file, line and kind only; the key itself is never printed. ``.env``
files are not opened (Texo Flow keeps keys in the OS keychain), but their presence is noted.
"""

from __future__ import annotations

import codecs
import os
import sys
from collections.abc import Iterator
from dataclasses import dataclass, field
from pathlib import Path

from texoflow.cli import output as out
from texoflow.cli.commands import plural
from texoflow.cli.output import escape
from texoflow.errors import SpecError, TexoError
from texoflow.project import CONFIG_NAME, Project
from texoflow.security.redact import key_kind, key_matches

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


def scan(root: Path) -> Scan:
    """Look for leaked keys in the text files under ``root``."""
    found = Scan()
    for path in _files(root, found):
        relative = path.relative_to(root).as_posix()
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
    from texoflow.cli.commands import EXIT_OK, EXIT_PROBLEMS, flow_files  # noqa: PLC0415

    problems = 0
    version = ".".join(map(str, sys.version_info[:3]))
    out.status("ok", "ok", f"Python {version}")
    start = (path or Path.cwd()).resolve()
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
        problems += _check_keys(project)
        problems += _check_flows(project, flow_files(project))
        _check_gitignore(project.root)
    found = scan(root)
    leaks = found.leaks
    for env in found.env_files:
        out.status(
            "note",
            "warning",
            f"{escape(env)} exists. Texo Flow never reads it; keep keys in the OS keychain "
            "(texo secrets set <name>) and keep .env files out of git.",
        )
    _say_unread(found)
    if leaks:
        problems += len(leaks)
        for leak in leaks:
            out.status(
                "leak",
                "blocked",
                f"{escape(leak.path)}:{leak.line}: looks like {escape(leak.kind)}",
            )
        out.say(
            "  Fix: remove the key from the file, revoke it with its provider (it may already "
            "be in git history), then store a new one with: texo secrets set <name>"
        )
    else:
        where = escape(root.name or root.as_posix())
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


def _check_keys(project: Project) -> int:
    from texoflow.security.secrets import stored_secrets  # noqa: PLC0415

    needed = {
        name: config.secret
        for name, config in project.config.providers.items()
        if config.secret is not None
    }
    if not needed:
        out.status("ok", "ok", "no provider needs a key (local models)")
        return 0
    try:
        stored = stored_secrets()
    except TexoError as exc:
        out.status("problem", "error", escape(exc.message))
        out.say(f"  Fix: {escape(exc.fix)}")
        return 1
    missing = 0
    for provider, secret in sorted(needed.items()):
        if secret in stored:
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
    return missing


def _check_flows(project: Project, paths: list[Path]) -> int:
    from texoflow.compile import compile_document  # noqa: PLC0415
    from texoflow.spec.yamlio import load_flow  # noqa: PLC0415

    broken = 0
    for path in paths:
        try:
            broken += bool(compile_document(load_flow(path), project).errors)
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
