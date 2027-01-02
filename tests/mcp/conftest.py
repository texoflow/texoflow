"""A project with a real server, and a home folder of its own for what is trusted."""

from __future__ import annotations

import shutil
from pathlib import Path

import pytest

from texoflow.mcp import folders, trust
from texoflow.mcp.launch import prepare
from texoflow.mcp.lock import Definition, Lock, write_lock
from texoflow.project import Project

SERVER = Path(__file__).parents[1] / "fixtures" / "mcp" / "server.py"
READ = Definition(
    description="Read one of the notes.",
    input_schema={
        "type": "object",
        "properties": {"name": {"type": "string"}, "lines": {"type": "integer"}},
        "required": ["name"],
    },
    title="Read a note",
    hints={"readOnlyHint": True},
)


@pytest.fixture(autouse=True)
def home(tmp_path_factory, monkeypatch):
    """Nothing in these tests may touch the real folder of the person who runs them."""
    place = tmp_path_factory.mktemp("home")
    monkeypatch.setattr(folders, "_home", lambda: place)
    monkeypatch.delenv(trust.ENV_TRUST, raising=False)
    return place


class Notes:
    """The project, and short ways to change it."""

    def __init__(self, root: Path) -> None:
        self.root = root
        self.script = root / "servers" / "server.py"
        self.calls = root / "servers" / "calls.log"

    def write(self, mode="normal", server="", tool="outbound = false", extra="") -> Project:
        text = (
            f'[mcp.notes]\ncommand = ["{{python}}", "{{project}}/servers/server.py", "{mode}"]\n'
            f'data = ["{{project}}/servers/calls.log"]\n{server}\n'
            f'[tools.read_note]\nmcp = "notes:read_note"\n{tool}\n{extra}\n'
        )
        (self.root / "texo.toml").write_text(text, encoding="utf-8")
        write_lock(self.root, Lock({"notes": {"read_note": READ}}))
        return self.project()

    def project(self) -> Project:
        return Project.load(self.root)

    def trust(self) -> Project:
        project = self.project()
        trust.agree(project, trust.pin(project, "notes"), str(prepare(project, "notes").program))
        return project

    def log(self) -> list[str]:
        return (
            self.calls.read_text(encoding="utf-8").split("\n")[:-1] if self.calls.exists() else []
        )


@pytest.fixture
def notes(tmp_path) -> Notes:
    root = tmp_path / "project"
    (root / "servers").mkdir(parents=True)
    shutil.copy(SERVER, root / "servers" / "server.py")
    made = Notes(root)
    made.write()
    return made
