"""Agent Skills: folders of instructions that an agent loads when its work calls for them.

An agent names a skill, and only ``.agents/skills/<name>`` of the project is read, as the open
format at agentskills.io says. The model sees each skill's name and description. It loads the text,
or another text file of the folder, with a built-in tool.

A skill often comes from somebody else, so it is held to more than a prompt of one's own. Nothing
in it is ever run, its ``allowed-tools`` is ignored, and text that does not show on screen is
refused. Links are refused too: what they lead to could be written by a workflow.
"""

from __future__ import annotations

import os
import re
from collections.abc import Iterator, Mapping
from dataclasses import dataclass
from pathlib import Path

from texoflow.errors import Diagnostic, SpecError
from texoflow.security.hidden import easily_missed, hidden_in
from texoflow.security.redact import written_key
from texoflow.spec.common import SKILL_TOOL, is_skill_name
from texoflow.spec.yamlio import parse_yaml, read_text, to_plain

FOLDER = ".agents/skills"
MAIN = "SKILL.md"
TEXT_ENDINGS = (".md", ".txt", ".json", ".yaml", ".yml", ".csv")
MAX_CHARS = 60_000
"""In one file: about 15,000 tokens, three times what the format advises for a whole skill."""
MAX_FILES = 100
"""With folders, which cost time too."""
MAX_DESCRIPTION = 1_024
_SCRIPTS = "scripts"
_PARTS = re.compile(r"\A---[^\S\n]*\n(.*?)^---[^\S\n]*(?:\n|\Z)", re.DOTALL | re.MULTILINE)


@dataclass(frozen=True)
class Skill:
    """One skill, read and checked."""

    name: str
    description: str
    files: Mapping[str, str]
    """What can be loaded: ``SKILL.md`` without its header, and the other texts, by path."""
    left_out: tuple[str, ...] = ()
    """What the folder brings and Texo Flow does not use."""
    easily_missed: tuple[tuple[str, str], ...] = ()
    """Each file in which a person can overlook something, and what."""

    def text(self, path: str) -> str | None:
        """A file as the model gets it, or None if the skill has no such text."""
        name = path.strip().replace("\\", "/").removeprefix("./") or MAIN
        found = self.files.get(name)
        others = ", ".join(other for other in self.files if other != MAIN)
        if found is None or name != MAIN or not others:
            return found
        return f"{found}\n\nOther files of this skill that {SKILL_TOOL} can load: {others}"


def skill_names(root: Path) -> list[str]:
    """The names of the skills in a project, without looking into them."""
    folder = root / FOLDER
    try:
        entries = sorted(entry.name for entry in os.scandir(folder) if entry.is_dir())
    except OSError:  # none
        return []
    return [name for name in entries if is_skill_name(name) and (folder / name / MAIN).is_file()]


def read_skill(root: Path, name: str) -> Skill:
    """Read one skill. A ``SpecError`` if it is missing, broken or holds what it must not."""
    root = root.resolve()
    folder = root / FOLDER / name
    main = folder / MAIN
    if not is_skill_name(name) or name not in _listed(folder.parent) or not main.is_file():
        there = ", ".join(skill_names(root)) or "none yet"
        raise _error(
            f"There is no skill '{name}' in {FOLDER}/.",
            f"Create {FOLDER}/{name}/{MAIN}, or fix the name. Skills in this project: {there}.",
            main,
            "unknown_skill",
        )
    texts, left_out = _read_all(folder)
    header, files = _split(texts[MAIN], main), dict(texts)
    files[MAIN] = files[MAIN][header.end :].strip()
    if not files[MAIN]:
        raise _error(
            f"The skill '{name}' has no instructions.",
            f"Write them below the header of {MAIN}.",
            main,
        )
    if "allowed-tools" in header.values:
        left_out.append("allowed-tools")
    found = ((path, easily_missed(text)) for path, text in texts.items())  # with the header
    missed = tuple((path, what) for path, what in found if what)
    return Skill(name, _description(header.values, name, main), files, tuple(left_out), missed)


# ------------------------------------------------------------------ the folder


def _listed(folder: Path) -> set[str]:
    """The names as they are on the disk: Windows would open ``House`` for ``house`` too."""
    try:
        return {entry.name for entry in folder.iterdir()}
    except OSError:
        return set()


def _read_all(folder: Path) -> tuple[dict[str, str], list[str]]:
    """The texts of a skill by path, ``SKILL.md`` first, and what was left out."""
    texts: dict[str, str] = {}
    left_out = []
    for path in _walk(folder):
        shown = path.relative_to(folder).as_posix()
        if not shown.isprintable() or hidden_in(shown):  # a model is told the names too
            raise _error(
                f"The skill '{folder.name}' has a file whose name holds characters that do not "
                f"show: {shown!a}.",
                "Rename or delete it. Hidden text can give a model instructions that nobody sees.",
                folder,
                "hidden_characters",
            )
        if not _in_place(path):
            raise _error(
                f"{shown} in the skill '{folder.name}' is a link, or lies behind one.",
                "Put the files themselves into the folder of the skill.",
                path,
                "path_outside",
            )
        if path.is_dir():
            left_out.append(f"{shown}/")
        elif not path.name.lower().endswith(TEXT_ENDINGS) or not path.is_file():
            left_out.append(shown)
        else:
            texts[shown] = _checked(read_text(path), shown, path)
    return texts, left_out


def _walk(folder: Path) -> Iterator[Path]:
    """Every file of a skill, and its folder of scripts as one entry. ``SKILL.md`` comes first."""
    yield folder / MAIN
    seen = 0
    for place, folders, names in os.walk(folder):
        here = Path(place)
        if here == folder and _SCRIPTS in folders:
            folders.remove(_SCRIPTS)
            yield here / _SCRIPTS
        # A link to a folder is not followed, so it is looked at itself and refused.
        yield from (here / name for name in folders if not _in_place(here / name))
        folders[:] = sorted(name for name in folders if not name.startswith("."))
        files = [n for n in sorted(names) if not n.startswith(".") and here / n != folder / MAIN]
        seen += len(folders) + len(files)
        if seen > MAX_FILES:
            raise _error(
                f"The skill '{folder.name}' has more than {MAX_FILES} files and folders.",
                "Keep what the instructions need, and move the rest elsewhere.",
                here,
                "too_large",
            )
        yield from (here / name for name in files)


def _in_place(path: Path) -> bool:
    """Whether a path is what it says, with no link on the way."""
    try:
        return path.resolve() == path
    except (OSError, RuntimeError):  # links that lead in a circle
        return False


def _checked(text: str, shown: str, path: Path) -> str:
    """A text that a person reading the file sees in full, and that holds no key."""
    skill = path.as_posix().partition(f"/{FOLDER}/")[2].partition("/")[0]
    if len(text) > MAX_CHARS:
        raise _error(
            f"{shown} in the skill '{skill}' has {len(text):,} characters; the limit is "
            f"{MAX_CHARS:,}.",
            "Split it into several files. The model loads only those it needs.",
            path,
            "too_large",
        )
    codes = hidden_in(text)
    if codes:
        raise _error(
            f"{shown} in the skill '{skill}' holds characters that do not show on screen "
            f"({', '.join(codes[:5])}).",
            "Remove them. Hidden text can give a model instructions that nobody reading the file "
            "sees.",
            path,
            "hidden_characters",
        )
    key = written_key(text)
    if key is not None:
        raise _error(
            f"{shown} in the skill '{skill}' holds what looks like {key}.",
            "Take it out and replace it at its provider. Keys are stored with: texo secrets set "
            "<name>",
            path,
            "key_in_file",
        )
    return text


# ------------------------------------------------------------------ SKILL.md


@dataclass(frozen=True)
class _Header:
    values: Mapping[str, object]
    end: int


def _split(text: str, path: Path) -> _Header:
    found = _PARTS.match(text)
    if found is None:
        raise _error(
            f"{MAIN} of the skill '{path.parent.name}' does not start with a header.",
            f"Begin it with: ---, name: {path.parent.name}, description: ..., --- (each on a line "
            "of its own).",
            path,
        )
    try:
        # The empty line stands for the first ---, so that a problem names the right line.
        return _Header(to_plain(parse_yaml("\n" + found[1], path)), found.end())
    except UnicodeError:
        raise _error(
            f"The header of {MAIN} of the skill '{path.parent.name}' has an invalid character.",
            "Remove escaped characters such as \\ud800 that do not form a valid pair.",
            path,
            "encoding",
        ) from None


def _description(header: Mapping[str, object], name: str, path: Path) -> str:
    """What the skill is for, in one line. Its name must be that of the folder."""
    if header.get("name") != name:
        raise _error(
            f"{MAIN} in {FOLDER}/{name} has the name {header.get('name')!r}.",
            f"Write name: {name}, as the folder is called, or rename the folder.",
            path,
        )
    words = header.get("description")
    text = " ".join(words.split()) if isinstance(words, str) else ""
    if not text or len(text) > MAX_DESCRIPTION:
        raise _error(
            f"The skill '{name}' needs a description of 1 to {MAX_DESCRIPTION:,} characters.",
            "Say what it is for and when to use it: a model reads this to decide.",
            path,
        )
    return _checked(text, "The description", path)  # only now are its escapes, like \u200b, read


def _error(message: str, fix: str, path: Path, code: str = "skill") -> SpecError:
    return SpecError([Diagnostic(message, fix, file=path, code=code)])


__all__ = ["FOLDER", "MAIN", "Skill", "read_skill", "skill_names"]
