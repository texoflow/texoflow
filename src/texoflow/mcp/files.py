"""The files of a project that an MCP server is made of or given, and what they hold.

A person trusts a server as it is. Whatever can be its code is compared, so that a change asks
again: the folder of every script it is started with, a module that lies in the project, the code
inside a folder it is given, and what Node.js finds in the folders above a script. What cannot be
compared is listed, to be shown to the person.
"""

from __future__ import annotations

import hashlib
import importlib.util
import os
import re
from collections.abc import Iterator
from pathlib import Path

from texoflow.errors import ToolUnusable
from texoflow.mcp.command import (
    PROJECT,
    PYTHON,
    is_code,
    is_python,
    module_of,
    script_of,
    started_by,
)
from texoflow.project import CONFIG_NAME, Project
from texoflow.security.hidden import hidden_in

MAX_FILES = 500
MAX_BYTES = 50_000_000
"""For all files of one server together: they are read before every start."""
_NODE_PACKAGES = "node_modules"
_PACKAGES = frozenset({_NODE_PACKAGES, ".venv", "venv"})
"""Installed packages can be a million files."""
_NODE_SETTINGS = ("package.json", "tsconfig.json")
"""Node.js, tsx and ts-node read the nearest one. It can give a module's name to another file."""
_PYTHON_ENDINGS = (".py", ".pyw", ".pyz")
_CACHED = re.compile(r".+\.[a-z]+-?\d+\w*(?:\.opt-\w+)?\.pyc")
"""``x.cpython-312.pyc``, as Python names its caches. ``launch.Start.python_cache`` moves them."""
_THE_REST = "except the files that are checked: a server can load others too"
_FOLDER, _DATA, _MISSING, _INSTALLED = "folder", "data", "missing", "installed packages"


def repository(root: Path) -> Iterator[Path]:
    """The project's folder, and those above it that belong to the same repository."""
    above = [root, *root.parents]
    top = next((i for i, folder in enumerate(above) if (folder / ".git").exists()), 0)
    yield from above[: top + 1]


def place_in(project: Project, server: str, place: str) -> Path:
    """The path behind ``{project}/...``; refused if it leaves the project."""
    relative = place.removeprefix(PROJECT).strip("/")
    path = project.resolve_path(relative or ".")
    if path is None:
        raise _refusal(
            f"The MCP server '{server}' names {place}, which leads out of the project.",
            "Name a file or folder inside the project, without links that lead elsewhere.",
        )
    return path


def places_with_workflows(project: Project, server: str) -> list[str]:
    """The folders given to a server in which it could change what workflows do later."""
    root = project.root.resolve()
    functions = [tool.function for tool in project.config.tools.values() if tool.function]
    modules = [root.joinpath(*name.partition(":")[0].split(".")) for name in functions]
    own = [
        *(root / name for name in (CONFIG_NAME, "agents", "workflows", "prompts", ".agents")),
        *modules,
        *(module.with_suffix(".py") for module in modules),
    ]
    found = []
    for _, place in project.config.mcp[server].places():
        try:
            path = place_in(project, server, place)
        except ToolUnusable:  # said, with its reason, when the server is looked at
            continue
        if path.is_dir() and any(path == p or path in p.parents or p in path.parents for p in own):
            found.append(place)
    return found


class ServerFiles:
    """Looks at everything a server's settings name in the project. Starts nothing."""

    def __init__(self, project: Project, server: str) -> None:
        self.project = project
        self.server = server
        self.compared: dict[str, str] = {}
        """For each place the hash of its text, or what it is: a folder, data, packages, missing."""
        self.not_compared: dict[str, str] = {}
        """What is used and not compared, with the reason."""
        self._root = project.root.resolve()
        self._files = self._bytes = 0
        self._config = project.config.mcp[server]
        self._data = {self._data_place(place): place for place in self._config.data}
        self._read_all()

    def _read_all(self) -> None:
        command = self._config.command or []
        script = script_of(command) if command else None
        for where, place in self._config.places():
            path = place_in(self.project, self.server, place)
            if where == script:
                self._script(place, path, python=is_python(started_by(command)[0]))
            elif path.is_file() and is_code(path.name):
                self._script(place, path, python=path.name.lower().endswith(_PYTHON_ENDINGS))
            elif self._named_as_data(path):
                self.compared[place] = _DATA
            elif path.is_dir():
                self._folder(place, path)
            elif path.is_file():
                self.compared[place] = self._hash(path)
            else:
                self.compared[place] = _MISSING
                self.not_compared[place] = "not there"
        for place in self._config.data:
            self.not_compared[place] = "named in data: what changes there is not noticed"
        if command and (module := module_of(command)):
            self._module(module, ours=command[0] == PYTHON)

    def _data_place(self, place: str) -> Path:
        """A file or folder named in ``data``; what it really is must not be code."""
        path = place_in(self.project, self.server, place)
        if path != self._root.joinpath(*place.removeprefix(PROJECT).strip("/").split("/")):
            raise _refusal(
                f"data of the MCP server '{self.server}' names {place}, which is a link.",
                "Name the real place, so that nobody is misled about what is not compared.",
            )
        return path

    def _named_as_data(self, path: Path) -> bool:
        return any(path == place or path.is_relative_to(place) for place in self._data)

    def _script(self, place: str, path: Path, *, python: bool) -> None:
        """A script counts with its whole folder.

        It can load any file beside it, and the libraries it uses may find a file there under the
        name of a module they wanted.
        """
        if not path.is_file():
            what = "is a folder, not a script" if path.is_dir() else "is not there"
            raise _refusal(
                f"The MCP server '{self.server}' starts {place}, which {what}.",
                f"Correct command under [mcp.{self.server}] in texo.toml.",
            )
        if path.parent == self._root:
            raise self._in_the_root(place)
        self._compare(path.parent, only_code=False)
        self.not_compared[PROJECT] = _THE_REST
        if not python:
            self._above(path.parent)

    def _above(self, folder: Path) -> None:
        """What Node.js also uses for a script: packages in any folder above, and settings.

        What lies above the repository is only listed. It did not come with the project, and would
        make the hash another one on every computer.
        """
        top = list(repository(self._root))[-1]
        for place in folder.parents:  # the script's own folder was compared
            if (place / _NODE_PACKAGES).is_dir():
                self._packages(place / _NODE_PACKAGES, compared=place.is_relative_to(top))
        for name in _NODE_SETTINGS:
            above = (place / name for place in (folder, *folder.parents))
            nearest = next((path for path in above if path.is_file()), None)
            if nearest is None or nearest.parent == folder:
                continue
            if not nearest.is_relative_to(top):
                self.not_compared[self._name(nearest)] = "settings that Node.js can use"
            elif nearest.resolve() != nearest:
                raise self._link(nearest)
            else:
                self.compared[self._name(nearest)] = self._hash(nearest)

    def _packages(self, folder: Path, *, compared: bool) -> None:
        """Installed packages are not read, but a folder that was not there before asks again."""
        name = self._name(folder)
        self.not_compared[name] = _INSTALLED
        if compared and folder.name == _NODE_PACKAGES:  # the others are not searched by themselves
            self.compared[name] = _INSTALLED

    def _in_the_root(self, what: str) -> ToolUnusable:
        return _refusal(
            f"The MCP server '{self.server}' starts {what}, which lies directly in the project.",
            "Move it into a folder of its own, such as servers/, with the files it needs. All "
            "files beside a server count as its code, so here every change in the project would "
            "ask for trust again.",
        )

    def _folder(self, place: str, folder: Path) -> None:
        """A folder that is given to the program: the code in it may be what the program runs."""
        self._compare(folder, only_code=True)
        self.compared[place] = _FOLDER
        self.not_compared[place] = "only code in it is checked: other changes are not noticed"

    def _module(self, name: str, *, ours: bool) -> None:
        """What ``python -m`` starts: an installed package, or one that lies in the project."""
        top = name.partition(".")[0]
        place = _module_place(top) if ours else None
        if place is None or not place.is_relative_to(self._root) or _installed(place, self._root):
            self.not_compared[f"the Python module '{name}'"] = (
                "installed on this computer: a new version is not noticed"
            )
            return
        # The folder that Python searches holds more that the module can load.
        searched = place.parent
        if searched == self._root:
            if place.is_file():
                raise self._in_the_root(f"the module '{name}'")
            searched = place
            self.not_compared[PROJECT] = _THE_REST
        self._compare(searched, only_code=False)

    def _compare(self, folder: Path, *, only_code: bool) -> None:
        for file in self._inside(folder, only_code=only_code):
            # Code is compared even where data is kept.
            if is_code(file.name) or not self._named_as_data(file):
                self.compared[self._name(file)] = self._hash(file)

    def _name(self, path: Path) -> str:
        name = f"{PROJECT}/{Path(os.path.relpath(path, self._root)).as_posix()}"
        if not name.isprintable() or hidden_in(name):
            raise _refusal(
                f"The MCP server '{self.server}' uses a file whose name has characters that do "
                f"not show: {name!r}.",
                "Rename it; a name like that can imitate other text on the screen.",
            )
        return name

    def _inside(self, folder: Path, *, only_code: bool) -> Iterator[Path]:
        """The files of a folder, however deep."""
        for here, folders, files in os.walk(folder):
            kept = []
            for name in sorted(folders):
                inner = Path(here, name)
                if name in _PACKAGES and not any(inner.glob("__init__.*")):  # not importable itself
                    self._packages(inner, compared=not only_code)
                elif name != ".git":  # git itself never puts anything there
                    kept.append(name)
            folders[:] = kept
            caches = Path(here).name == "__pycache__"
            names = [name for name in files if not (caches and _CACHED.fullmatch(name))]
            for name in [*kept, *sorted(names)]:
                path = Path(here, name)
                if path.resolve() != path:
                    raise self._link(path, self._or_data(only_code))
            for name in sorted(names):
                if only_code and not is_code(name):
                    continue
                self._files += 1
                if self._files > MAX_FILES:
                    raise _refusal(
                        f"The MCP server '{self.server}' uses {self._name(folder)}, which holds "
                        f"more than {MAX_FILES} files" + (" of code." if only_code else "."),
                        "Move the server into a folder of its own, with only the files it needs."
                        + self._or_data(only_code),
                    )
                yield Path(here, name)

    def _link(self, path: Path, more: str = "") -> ToolUnusable:
        return _refusal(
            f"The MCP server '{self.server}' uses a folder with a link in it: {self._name(path)}.",
            f"Copy what it leads to into the folder; changes behind a link are not seen.{more}",
        )

    def _or_data(self, only_code: bool) -> str:
        return (
            f" If the server only reads or writes the folder, and runs nothing from it, name it "
            f"in data under [mcp.{self.server}]."
            if only_code
            else ""
        )

    def _hash(self, path: Path) -> str:
        """The same for both kinds of line ends: git writes files differently on Windows."""
        if not path.is_file():
            raise _refusal(
                f"The MCP server '{self.server}' uses {self._name(path)}, which is no ordinary "
                "file.",
                "Remove it, or move it out of the server's folder.",
            )
        try:
            self._bytes += path.stat().st_size
            if self._bytes > MAX_BYTES:
                raise _refusal(
                    f"The files of the MCP server '{self.server}' are larger than "
                    f"{MAX_BYTES // 1_000_000} MB together ({self._name(path)} and others).",
                    f"Name data that changes in data under [mcp.{self.server}].",
                )
            data = path.read_bytes()
        except OSError as exc:
            raise _refusal(
                f"The MCP server '{self.server}' uses {self._name(path)}, which cannot be read "
                f"({type(exc).__name__}).",
                "Check that the file is not locked and that you may read it.",
            ) from None
        return hashlib.sha256(data.replace(b"\r\n", b"\n")).hexdigest()


def _module_place(name: str) -> Path | None:
    """The folder of a package or the file of a module, as this Python would find it."""
    try:
        spec = importlib.util.find_spec(name)
    except (ImportError, ValueError, AttributeError):
        return None
    if spec is None:
        return None
    if spec.submodule_search_locations:
        return Path(next(iter(spec.submodule_search_locations))).resolve()
    return Path(spec.origin).resolve() if spec.has_location and spec.origin else None


def _installed(place: Path, root: Path) -> bool:
    """Put there by an installer, such as in the project's own ``.venv``."""
    return not {"site-packages", "dist-packages"}.isdisjoint(place.relative_to(root).parts)


def _refusal(message: str, fix: str) -> ToolUnusable:
    return ToolUnusable(message, fix, code="mcp_command")


__all__ = ["ServerFiles", "place_in", "places_with_workflows", "repository"]
