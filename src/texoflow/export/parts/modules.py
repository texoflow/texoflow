"""Parts for files that call functions of their own project."""

from __future__ import annotations

import sys
from importlib.abc import MetaPathFinder
from importlib.machinery import ModuleSpec, PathFinder, SourceFileLoader
from importlib.util import spec_from_file_location
from pathlib import Path
from typing import Any

from texoflow.export.parts.files import ROOT


class FromText(SourceFileLoader):
    """Loads a module from its text: a file in ``__pycache__`` can hold other code than that."""

    def get_code(self, fullname: str) -> Any:
        return self.source_to_code(self.get_data(self.path), self.path)


class OwnModules(MetaPathFinder):
    """Loads every module of the project from its text. All others are left to Python."""

    def find_spec(self, fullname: str, path: Any, target: Any = None) -> ModuleSpec | None:
        *folders, name = fullname.split(".")
        home = ROOT.joinpath(*folders)
        # Not with glob(): it may import a module itself, and so ask this again.
        entries = list(home.iterdir()) if home.is_dir() else []
        if not any(entry.name.partition(".")[0] == name for entry in entries):
            return None
        spec = PathFinder.find_spec(fullname, path, target)
        if spec is None or not spec.has_location or not spec.origin:
            return None
        origin = Path(spec.origin).resolve()
        texts = [home / name / "__init__.py", home / f"{name}.py"]
        texts = [text for text in texts if text.is_file()]
        for text in texts:
            if text.resolve().parent == origin.parent:  # it, or a compiled file next to it
                inside = [str(text.parent)] if text.name == "__init__.py" else None
                loader = FromText(fullname, str(text))
                return spec_from_file_location(
                    fullname, text, loader=loader, submodule_search_locations=inside
                )
        in_project = origin.parent in {home, home / name}
        if in_project and (texts or origin.suffix == ".pyc"):
            raise ImportError(f"Python would load {origin}, which nobody can read. Delete it.")
        return None


def only_from(module: str, file: str) -> None:
    """Stop if Python took ``module`` from anywhere else than this file of the project."""
    found = getattr(sys.modules.get(module), "__file__", None) or "somewhere else"
    if Path(found).resolve() != (ROOT / file).resolve():
        raise ImportError(
            f"'{module}' came from {found}, not from {ROOT / file}. Rename the module in your "
            "project, or run this file where the other one is not installed."
        )
