from __future__ import annotations

import shutil
from pathlib import Path

import pytest

from texoflow.project import Project

FIXTURE_PROJECT = Path(__file__).parent / "fixtures" / "project"


@pytest.fixture
def project() -> Project:
    """The read-only fixture project (texo.toml, agents, prompts)."""
    return Project.load(FIXTURE_PROJECT)


@pytest.fixture
def project_copy(tmp_path: Path) -> Path:
    """A writable copy of the fixture project."""
    target = tmp_path / "project"
    shutil.copytree(FIXTURE_PROJECT, target)
    return target
