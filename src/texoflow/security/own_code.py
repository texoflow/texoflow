"""Runs a project's own modules from the text that can be read, never from a stand-in.

Next to ``tools.py``, Python also accepts ``__pycache__/tools.cpython-312.pyc`` and
``tools.pyd``, and prefers both. In a project that somebody else sent, such a file can hold
other code than the text that a person read and that the fingerprint of a run is made of.
"""

from __future__ import annotations

import sys
from collections.abc import Sequence
from importlib.abc import MetaPathFinder
from importlib.machinery import ModuleSpec, PathFinder, SourceFileLoader
from importlib.util import spec_from_file_location
from pathlib import Path
from types import CodeType, ModuleType


def own_module_file(root: Path, module: str) -> Path | None:
    """The file in ``root`` behind a dotted module name, or None if there is none.

    Only the exact place counts: a virtual environment inside the project holds installed
    packages, not project files.
    """
    *folders, name = module.split(".")
    folder = root.joinpath(*folders)
    for path in (folder / name / "__init__.py", folder / f"{name}.py"):
        if path.is_file() and path.resolve().is_relative_to(root):
            return path
    return None


def _holds(folder: Path, module: str) -> bool:
    """Whether a folder has anything that could be this module.

    Not with ``Path.glob``: it may import a module of Python itself, which would ask this again.
    """
    try:
        return any(entry.name.partition(".")[0] == module for entry in folder.iterdir())
    except OSError:
        return False


class _FromText(SourceFileLoader):
    """Compiles a module each time. It neither reads nor writes ``__pycache__``."""

    def get_code(self, fullname: str) -> CodeType | None:
        path = self.get_filename(fullname)
        return self.source_to_code(self.get_data(path), path)


class _OwnFinder(MetaPathFinder):
    """Finds what Python would find, and answers only when that lies in a project."""

    def __init__(self) -> None:
        self.roots: set[Path] = set()

    def find_spec(
        self, fullname: str, path: Sequence[str] | None, target: ModuleType | None = None
    ) -> ModuleSpec | None:
        """Where a module of a project comes from; None leaves everything else to Python."""
        *folders, name = fullname.split(".")
        homes = [root.joinpath(*folders) for root in self.roots]
        if not any(_holds(home, name) for home in homes):
            return None
        files = [found for root in self.roots if (found := own_module_file(root, fullname))]
        spec = PathFinder.find_spec(fullname, path, target)
        if spec is None or not spec.has_location:
            return None
        origin = Path(spec.origin or "").resolve()
        for file in files:
            if origin.parent == file.resolve().parent:  # it, or a compiled file next to it
                inside = [str(file.parent)] if file.name == "__init__.py" else None
                return spec_from_file_location(
                    fullname,
                    file,
                    loader=_FromText(fullname, str(file)),
                    submodule_search_locations=inside,
                )
        places = {origin.parent, Path(spec.origin or "").parent}  # a link may lead elsewhere
        in_project = any(places & {home, home / name} for home in homes)
        if in_project and (files or origin.suffix == ".pyc"):
            raise ImportError(
                f"Python would load {origin.name} for '{fullname}', which is not the text of the "
                f"module. Delete {origin}, or rename it",
                name=fullname,
            )
        return None


_FINDER = _OwnFinder()


def run_from_text(root: Path) -> None:
    """From now on, this program loads the modules of the project at ``root`` from their text."""
    _FINDER.roots.add(root.resolve())
    if _FINDER not in sys.meta_path:
        # Just before Python's own finder of files: a project's time.py must not replace time.
        place = next(
            (i for i, f in enumerate(sys.meta_path) if f is PathFinder), len(sys.meta_path)
        )
        sys.meta_path.insert(place, _FINDER)


__all__ = ["own_module_file", "run_from_text"]
