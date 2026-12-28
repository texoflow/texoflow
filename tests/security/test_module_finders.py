"""The finders of a project's modules may not import anything while they search.

Python asks them about every import, so that would never end. ``Path.glob`` did it on Python 3.15.
"""

from __future__ import annotations

import sys
from importlib.abc import MetaPathFinder
from pathlib import Path

import pytest

from texoflow.export.parts import modules
from texoflow.security import own_code


@pytest.mark.parametrize("kind", ["texo", "exported file"])
def test_a_search_imports_nothing(
    kind: str, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    (tmp_path / "town_helper.py").write_text("", encoding="utf-8")
    finder: MetaPathFinder
    if kind == "texo":
        finder = own_code._OwnFinder()
        finder.roots.add(tmp_path.resolve())
    else:
        monkeypatch.setattr(modules, "ROOT", tmp_path.resolve())
        finder = modules.OwnModules()
    monkeypatch.syspath_prepend(tmp_path)
    monkeypatch.setattr(sys, "meta_path", [finder, *sys.meta_path])
    for lazy in ("glob", "fnmatch"):  # as in a program that has not used them yet
        monkeypatch.delitem(sys.modules, lazy, raising=False)
    found = finder.find_spec("town_helper", None, None)
    assert found is not None
    assert Path(found.origin or "") == tmp_path.resolve() / "town_helper.py"
    assert "glob" not in sys.modules
