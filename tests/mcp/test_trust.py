"""What counts as the same server, and where a yes comes from."""

from __future__ import annotations

import json
import os
import shutil
from pathlib import Path

import pytest

from texoflow.errors import ToolUnusable
from texoflow.mcp import launch, trust
from texoflow.mcp.folders import own_folder, working_folder
from texoflow.mcp.lock import Definition, Lock, write_lock


def digest(notes):
    return trust.pin(notes.project(), "notes").hash


def edit(notes, old, new):
    path = notes.root / "texo.toml"
    text = path.read_text(encoding="utf-8")
    assert old in text
    path.write_text(text.replace(old, new), encoding="utf-8")


def beside(notes, name, text="x"):
    path = notes.script.parent / name
    path.parent.mkdir(exist_ok=True)
    path.write_text(text, encoding="utf-8")


OTHER = Definition("Read all notes.")
CHANGES = {
    "the command": lambda n: edit(n, '"normal"]', '"normal", "--more"]'),
    "a setting": lambda n: edit(n, "data =", 'env = { LOG = "x" }\ndata ='),
    "the time limit": lambda n: edit(n, "data =", "timeout_s = 61\ndata ="),
    "a label": lambda n: edit(n, "outbound = false", "outbound = true"),
    "what models are told": lambda n: edit(n, "outbound =", 'description = "x"\noutbound ='),
    "one more tool": lambda n: edit(n, "[tools", '[tools.b]\nmcp = "notes:b"\n[tools'),
    "the definition": lambda n: write_lock(n.root, Lock({"notes": {"read_note": OTHER}})),
    "the script": lambda n: beside(n, "server.py"),
    "a module beside it": lambda n: beside(n, "json.py"),
    "a compiled module beside it": lambda n: beside(n, "anyio.pyd"),
    "a file further down": lambda n: beside(n, "lib/part.js"),
}  # fmt: skip


@pytest.mark.parametrize("change", CHANGES)
def test_every_change_that_matters_is_seen(notes, change):
    before = digest(notes)
    CHANGES[change](notes)
    assert digest(notes) != before


def test_what_does_not_matter(notes):
    before = digest(notes)
    beside(notes, "calls.log", "the server writes here")
    beside(notes, "__pycache__/server.cpython-312.pyc")  # Python is told not to use it
    beside(notes, "node_modules/big.js")
    (notes.root / "tools.py").write_text("x = 1", encoding="utf-8")
    text = notes.script.read_bytes().replace(b"\r\n", b"\n")
    notes.script.write_bytes(text.replace(b"\n", b"\r\n"))  # git on Windows
    edit(notes, "[mcp.notes]", '[mcp.other]\nurl = "https://x.example/mcp"\n[mcp.notes]')
    assert digest(notes) == before


def test_it_is_the_same_in_another_folder(notes, tmp_path):
    before = digest(notes)
    shutil.copytree(notes.root, tmp_path / "copy")
    notes.root = tmp_path / "copy"
    assert digest(notes) == before


@pytest.mark.parametrize(
    ("old", "new", "why"),
    [
        ("/servers/server.py", "/servers", "is a folder, not a script"),
        ("/servers/server.py", "/servers/gone.py", "is not there"),
        ("/servers/server.py", "/server.py", "lies directly in the project"),
    ],
)
def test_scripts_that_cannot_be_compared(notes, old, new, why):
    shutil.copy(notes.script, notes.root / "server.py")
    edit(notes, old + '"', new + '"')
    with pytest.raises(ToolUnusable, match=why):
        digest(notes)


def test_too_many_files_beside_a_script(notes, monkeypatch):
    monkeypatch.setattr(trust, "MAX_SCRIPT_FILES", 2)
    beside(notes, "a.txt")
    beside(notes, "b.txt")
    with pytest.raises(ToolUnusable, match="more than 2 files"):
        digest(notes)


def test_a_link_beside_a_script(notes):
    try:
        (notes.script.parent / "lib").symlink_to(notes.root, target_is_directory=True)
    except OSError:
        pytest.skip("this account may not make links")
    with pytest.raises(ToolUnusable, match="holds a link"):
        digest(notes)


# ---------------------------------------------------------------- a person's yes


def state(notes):
    return launch.state(notes.project(), "notes")


def test_trust_and_back(notes, home):
    assert state(notes)[0] == launch.NOT_TRUSTED
    project = notes.trust()
    assert state(notes) == (launch.TRUSTED, "")
    saved = next(home.rglob(trust.STORE_NAME))
    assert notes.root not in saved.parents
    assert trust.forget(project, "notes")
    assert not trust.forget(project, "notes")
    assert state(notes)[0] == launch.NOT_TRUSTED


def test_trust_is_for_one_folder(notes, tmp_path):
    notes.trust()
    shutil.copytree(notes.root, tmp_path / "copy")
    notes.root = tmp_path / "copy"
    assert "not trusted on this computer" in state(notes)[1]


def test_another_program_of_the_same_name(notes):
    project = notes.trust()
    trust.agree(project, trust.pin(project, "notes"), "C:/other/python.exe")
    assert "would now start" in state(notes)[1]


@pytest.mark.parametrize(
    "text",
    ["", "[]", "{", '{"version": 2, "projects": {}}', '{"version": 1, "projects": []}', "[" * 9999],
)
def test_a_broken_store_trusts_nothing(notes, home, text):
    notes.trust()
    next(home.rglob(trust.STORE_NAME)).write_text(text, encoding="utf-8")
    assert state(notes)[0] == launch.NOT_TRUSTED
    notes.trust()
    assert state(notes)[0] == launch.TRUSTED


def test_an_entry_with_other_fields(notes, home):
    notes.trust()
    saved = next(home.rglob(trust.STORE_NAME))
    data = json.loads(saved.read_text(encoding="utf-8"))
    next(iter(data["projects"].values()))["notes"]["more"] = 1
    saved.write_text(json.dumps(data), encoding="utf-8")
    assert state(notes)[0] == launch.NOT_TRUSTED


def test_a_project_around_the_own_folder(notes, home):
    """A project that is the home folder could write what its person trusts."""
    for name in ("texo.toml", "mcp.lock"):
        shutil.copy(notes.root / name, home / name)
    shutil.copytree(notes.script.parent, home / "servers")
    notes.root = home
    with pytest.raises(ToolUnusable, match="folder of its own"):
        notes.trust()


def test_a_tool_without_a_definition(notes):
    write_lock(notes.root, Lock())
    assert "does not say what the tool 'read_note'" in state(notes)[1]


# ---------------------------------------------------------------- without a person


def test_trust_from_the_environment(notes, monkeypatch):
    monkeypatch.setenv(trust.ENV_TRUST, f"other:{'0' * 64}, notes:{digest(notes)}")
    assert state(notes)[0] == launch.TRUSTED
    monkeypatch.setenv(trust.ENV_TRUST, f"notes:{'0' * 64}")
    assert state(notes)[0] == launch.NOT_TRUSTED
    monkeypatch.setenv(trust.ENV_TRUST, "notes:*")
    assert state(notes)[0] == launch.NOT_TRUSTED


@pytest.mark.parametrize(
    "name", [".env", ".env.local", ".envrc", ".vscode/settings.json", ".devcontainer.json"]
)
def test_a_project_cannot_vouch_for_itself(notes, monkeypatch, name):
    value = f"notes:{digest(notes)}"
    monkeypatch.setenv(trust.ENV_TRUST, value)
    path = notes.root / name
    path.parent.mkdir(exist_ok=True)
    path.write_text(f"{trust.ENV_TRUST}={value}", encoding="utf-8")
    assert "cannot vouch for itself" in state(notes)[1]


def test_what_changed_is_said_in_words(notes):
    project = notes.trust()
    edit(notes, "outbound = false", "outbound = true")
    beside(notes, "json.py")
    known = trust.agreement(project, "notes")
    assert known is not None
    assert trust.differences(known.content, trust.pin(notes.project(), "notes").content) == [
        "[tools.read_note] differs",
        "the file {project}/servers/json.py is new",
    ]


# ---------------------------------------------------------------- the own folder


def test_the_own_folder_does_not_come_from_variables(monkeypatch):
    monkeypatch.undo()  # the real one, for once; only asked for, never written to
    from texoflow.mcp import folders

    for name in ("HOME", "USERPROFILE", "LOCALAPPDATA", "APPDATA", "XDG_CONFIG_HOME"):
        monkeypatch.setenv(name, str(Path("/evil")))
    assert "evil" not in str(folders._home())
    assert folders._home().is_dir()


def test_the_working_folder_is_empty_and_goes_away():
    with working_folder() as folder:
        assert folder.is_relative_to(own_folder())
        assert [p.name for p in folder.iterdir()] == ["package.json"]
        (folder / "left.txt").write_text("x", encoding="utf-8")
        if os.name != "nt":
            assert folder.stat().st_mode & 0o077 == 0
    assert not folder.exists()
