"""Parts for files that call functions of their own project."""

from __future__ import annotations

import sys
from importlib.machinery import FileFinder, SourceFileLoader
from pathlib import Path
from typing import Any

from texoflow.export.parts.files import ROOT


class FromText(SourceFileLoader):
    """Loads a module from its text: a file in ``__pycache__`` can hold other code than that."""

    def get_code(self, fullname: str) -> Any:
        return self.source_to_code(self.get_data(self.path), self.path)


def only_text_from(*folders: str) -> None:
    """From now on, modules in these folders of the project come from their text."""
    for folder in [str(ROOT / name) for name in folders]:
        sys.path_importer_cache[folder] = FileFinder(folder, (FromText, [".py"]))


def only_from(module: str, file: str) -> None:
    """Stop if Python took ``module`` from anywhere else than this file of the project."""
    found = getattr(sys.modules.get(module), "__file__", None) or "somewhere else"
    if Path(found).resolve() != (ROOT / file).resolve():
        raise ImportError(
            f"'{module}' came from {found}, not from {ROOT / file}. Rename the module in your "
            "project, or run this file where the other one is not installed."
        )
