"""Parts for files that call functions of their own project."""

from __future__ import annotations

import sys
from pathlib import Path

from texoflow.export.parts.files import ROOT


def only_from(module: str, file: str) -> None:
    """Stop if Python took ``module`` from anywhere else than this file of the project."""
    found = getattr(sys.modules.get(module), "__file__", None) or "somewhere else"
    if Path(found).resolve() != (ROOT / file).resolve():
        raise ImportError(
            f"'{module}' came from {found}, not from {ROOT / file}. Rename the module in your "
            "project, or run this file where the other one is not installed."
        )
