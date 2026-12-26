"""Parts for the ready-made file tools: they see only the folders the workflow allows."""

from __future__ import annotations

import os
import re
from pathlib import Path
from typing import Any

from texoflow.export.parts.common import StepFailed
from texoflow.security.permissions import DEPENDENCY_FOLDERS, _blocked_part, _code_path

ROOT = Path.cwd()


def read_file(path: str, *, allowed: list[list[str]]) -> dict[str, Any]:
    """Read a text file from the project."""
    file = _checked(path, allowed)
    if not file.is_file():
        raise StepFailed(f"File '{path}' does not exist.")
    if file.stat().st_size > 5_000_000:
        raise StepFailed(f"File '{path}' is larger than 5,000,000 bytes.")
    return {"path": path, "text": file.read_text(encoding="utf-8", errors="replace")}


def read_folder(folder: str, *, allowed: list[list[str]]) -> dict[str, Any]:
    """Read the text files (.md, .txt) in a project folder and its sub-folders.

    At most 50 files and 400,000 bytes, since all of it usually goes to a model; ``left_out``
    counts the others.
    """
    base = _inside(folder)
    if not base.is_dir():
        raise StepFailed(f"Folder '{folder}' does not exist.")
    names = [name for name in _text_files(base) if _may_use(name, allowed)]
    files: list[dict[str, str]] = []
    room = 400_000
    for name in names:
        file = _checked(name, allowed)
        size = file.stat().st_size
        if len(files) < 50 and size <= room:
            room -= size
            files.append({"path": name, "text": file.read_text(encoding="utf-8", errors="replace")})
    return {"files": files, "left_out": len(names) - len(files)}


def write_file(path: str, text: str, *, allowed: list[list[str]]) -> dict[str, Any]:
    """Write a text file in the project. Never code or settings, which something runs later."""
    file = _checked(path, allowed)
    if _code_path(file.relative_to(ROOT).parts):
        raise StepFailed(f"File '{path}' may not be written: it is code or settings.")
    if len(text.encode("utf-8")) > 5_000_000:
        raise StepFailed("A file may have at most 5,000,000 bytes.")
    file.parent.mkdir(parents=True, exist_ok=True)
    file.write_text(text, encoding="utf-8")
    return {"path": path, "written": len(text)}


def _inside(path: str) -> Path:
    """The real place of a path, which has to lie in the project folder."""
    clean = path.replace("\\", "/")
    real = (ROOT / clean).resolve()
    odd = ":" in clean or any(ord(character) < 32 for character in clean)
    if odd or clean.startswith("/") or not real.is_relative_to(ROOT):
        raise StepFailed(f"'{path}' is outside the project folder.")
    return real


def _checked(path: str, allowed: list[list[str]]) -> Path:
    """The file behind a path, if it may be used."""
    real = _inside(path)
    if not _may_use(real.relative_to(ROOT).as_posix(), allowed):
        raise StepFailed(f"File '{path}' is not one of the files that may be used.")
    return real


def _may_use(name: str, allowed: list[list[str]]) -> bool:
    """Whether every list of patterns allows a file. Files with secrets are never allowed."""
    if any(_blocked_part(part) for part in name.split("/")):
        return False
    return all(any(_matches(name, pattern) for pattern in patterns) for patterns in allowed)


def _matches(name: str, pattern: str) -> bool:
    """A file, everything in a folder, or a pattern: ``*`` in one folder, ``**`` in all."""
    pattern = pattern.strip("/")
    if "*" not in pattern and "?" not in pattern:
        return name == pattern or name.startswith(f"{pattern}/")
    wild = {"**/": "(?:.*/)?", "**": ".*", "*": "[^/]*", "?": "[^/]"}
    parts = re.split(r"(\*\*/|\*\*|\*|\?)", pattern)
    return bool(re.fullmatch("".join(wild.get(p) or re.escape(p) for p in parts), name, re.DOTALL))


def _text_files(base: Path) -> list[str]:
    """The text files under a folder, by name; not in hidden folders or installed packages."""
    found: list[str] = []
    for folder, folders, names in os.walk(base):
        place = Path(folder)
        folders[:] = [
            name
            for name in folders
            if not name.startswith(".")
            and name.lower() not in DEPENDENCY_FOLDERS
            and (place / name).resolve() == place / name  # not a link to somewhere else
        ]
        for name in names:
            file = place / name
            if file.suffix.lower() in {".md", ".txt"} and not file.is_symlink():
                found.append(file.relative_to(ROOT).as_posix())
    return sorted(found)
