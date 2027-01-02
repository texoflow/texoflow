"""What counts as the same server, and where a yes comes from."""

from __future__ import annotations

import json
import os
import shutil
from pathlib import Path

import pytest

from texoflow.errors import ToolUnusable
from texoflow.mcp import files, launch, trust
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
    path.parent.mkdir(parents=True, exist_ok=True)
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
    "installed packages": lambda n: beside(n, "lib/node_modules/ws/index.js"),
    "a script among Python's caches": lambda n: beside(n, "__pycache__/helper.py"),
    "a compiled file that is no cache": lambda n: beside(n, "__pycache__/helper.pyc"),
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
    beside(notes, "__pycache__/server.cpython-313t.opt-1.pyc")
    beside(notes, ".venv/big.py")  # Python does not look there by itself
    (notes.root / "node_modules").mkdir()  # a Python script has no use for it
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
    monkeypatch.setattr(files, "MAX_FILES", 2)
    beside(notes, "a.txt")
    beside(notes, "b.txt")
    with pytest.raises(ToolUnusable, match="more than 2 files"):
        digest(notes)


def test_a_link_beside_a_script(notes):
    try:
        (notes.script.parent / "lib").symlink_to(notes.root, target_is_directory=True)
    except OSError:
        pytest.skip("this account may not make links")
    with pytest.raises(ToolUnusable, match="a link in it"):
        digest(notes)


START = '["{python}", "{project}/servers/server.py", "normal"]'


def compared(notes, command=START, more=""):
    """What is looked at, and what is not, when the server starts with this command."""
    notes.write()
    edit(notes, START, command)
    if more:
        edit(notes, 'data = ["{project}/servers/calls.log"]', more)
    seen = trust.pin(notes.project(), "notes")
    return dict(seen.content["files"]), dict(seen.not_compared)


@pytest.mark.parametrize(
    "command",
    [
        '["uvx", "fastmcp==2.0.0", "run", "{project}/servers/server.py"]',
        '["{python}", "-m", "fastmcp", "run", "{project}/servers/server.py"]',
        '["my-runner", "--file={project}/servers/server.py"]',
        '["{python}", "-m", "uvicorn", "server:app", "--app-dir", "{project}/servers"]',
        '["python3.13", "{project}/servers/server.py"]',
    ],
)
def test_code_is_found_wherever_it_stands(notes, command):
    """Else a later pull could change what runs without asking."""
    beside(notes, "helper.py")
    found, _ = compared(notes, command)
    assert {"{project}/servers/server.py", "{project}/servers/helper.py"} <= set(found)


def test_a_module_that_lies_in_the_project(notes, monkeypatch):
    for name in ("src/made_up/__init__.py", "src/made_up/part.py", "src/beside.py"):
        path = notes.root / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text("", encoding="utf-8")
    monkeypatch.syspath_prepend(str(notes.root / "src"))  # as an editable install does
    found, left = compared(notes, '["{python}", "-m", "made_up.part"]')
    assert {name for name in found if "src" in name} == {
        "{project}/src/made_up/__init__.py",
        "{project}/src/made_up/part.py",
        "{project}/src/beside.py",
    }
    assert not any("module" in name for name in left)


def test_a_package_in_the_projects_own_folder(notes, monkeypatch):
    """What lies beside it is the project itself, so that is said and not compared."""
    (notes.root / "made_up_2").mkdir()
    (notes.root / "made_up_2" / "__init__.py").write_text("", encoding="utf-8")
    monkeypatch.syspath_prepend(str(notes.root))
    found, left = compared(notes, '["{python}", "-m", "made_up_2"]')
    assert "{project}/made_up_2/__init__.py" in found
    assert "can load others too" in left["{project}"]


NODE = '["node", "{project}/servers/web/dist/index.js"]'


def put(path, text="{}"):
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text, encoding="utf-8")


def test_what_nodejs_finds_above_a_script(notes):
    """It looks for packages in every folder above, and for settings in the nearest."""
    web = notes.root / "servers" / "web"
    put(web / "dist" / "index.js")
    put(notes.root.parent / "node_modules" / "x" / "index.js")  # it did not come with the project
    put(notes.root.parent / "package.json")
    before, left = compared(notes, NODE)
    assert set(before) == {"{project}/servers/web/dist/index.js"}
    assert left["{project}/../node_modules"] == "installed packages"
    assert left["{project}/../package.json"] == "settings that Node.js can use"

    put(notes.root / "node_modules" / "x" / "index.js")
    put(notes.root / "package.json")
    found, left = compared(notes, NODE)
    assert set(found) - set(before) == {"{project}/node_modules", "{project}/package.json"}
    assert left["{project}/node_modules"] == "installed packages"

    put(web / "package.json")
    put(web / "tsconfig.json")
    (notes.root.parent / ".git").mkdir()
    found, _ = compared(notes, NODE)
    assert set(found) - set(before) == {
        "{project}/../node_modules",
        "{project}/node_modules",
        "{project}/servers/web/package.json",
        "{project}/servers/web/tsconfig.json",
    }


@pytest.mark.parametrize(
    ("command", "node"),
    [
        ('["node", "{project}/servers/a.py"]', True),  # Node.js does not mind the ending
        ('["npx", "-y", "node@22.0.0", "{project}/servers/a.py"]', True),
        ('["npx", "-p", "tsx@4.0.0", "tsx", "{project}/servers/a"]', True),
        ('["my-runner", "{project}/servers/a.js"]', True),
        ('["uvx", "python@3.12", "-E", "{project}/servers/a"]', False),
        ('["uvx", "fastmcp==2.0.0", "run", "{project}/servers/a.py"]', False),
    ],
)
def test_a_script_is_known_by_the_program_that_runs_it(notes, command, node):
    for name in ("a", "a.py", "a.js", "lib.js"):
        beside(notes, name)
    (notes.root / "node_modules").mkdir()
    found, left = compared(notes, command)
    assert "{project}/servers/lib.js" in found
    assert "can load others too" in left["{project}"]
    assert ("{project}/node_modules" in found) == node


def test_a_script_without_its_ending(notes):
    """Node.js would add it and run a file that nobody was shown."""
    beside(notes, "web.js")
    with pytest.raises(ToolUnusable, match="which is not there"):
        compared(notes, '["npx", "node@22.0.0", "{project}/servers/web"]')
    found, left = compared(notes, '["my-runner", "{project}/servers/web"]')
    assert found["{project}/servers/web"] == "missing"
    assert left["{project}/servers/web"] == "not there"


def test_packages_in_a_folder_that_is_only_given(notes):
    """They are not installed everywhere, and the hash must be the same on a server."""
    (notes.root / "node_modules").mkdir()
    found, left = compared(notes, '["mcp-server-git", "--repository", "{project}"]')
    assert "{project}/node_modules" not in found
    assert left["{project}/node_modules"] == "installed packages"


@pytest.mark.skipif(not hasattr(os, "mkfifo"), reason="this system has no named pipes")
def test_a_pipe_is_not_waited_for(notes):
    os.mkfifo(notes.script.parent / "pipe")
    with pytest.raises(ToolUnusable, match="no ordinary file"):
        digest(notes)


def test_what_is_not_compared_is_said(notes):
    beside(notes, "node_modules/x/index.js")
    beside(notes, "venv/__init__.py")  # a folder that Python can import is no set of packages
    (notes.root / "texts").mkdir()
    (notes.root / "texts" / "a.md").write_text("", encoding="utf-8")
    found, left = compared(notes, START.replace("]", ', "{project}/texts", "{project}/texts/"]'))
    assert "{project}/servers/venv/__init__.py" in found
    assert found["{project}/texts"] == "folder"
    assert left == {
        "{project}": "except the files that are checked: a server can load others too",
        "{project}/servers/node_modules": "installed packages",
        "{project}/texts": "only code in it is checked: other changes are not noticed",
        "{project}/servers/calls.log": "named in data: what changes there is not noticed",
    }
    _, left = compared(notes, '["{python}", "-m", "json5_server"]')
    assert "installed on this computer" in left["the Python module 'json5_server'"]


def test_a_folder_that_the_server_only_reads(notes):
    """Code in it is compared until the person who wrote the settings says what it is."""
    (notes.root / "src").mkdir()
    (notes.root / "src" / "app.py").write_text("", encoding="utf-8")
    command = '["server", "{project}/src"]'
    assert "{project}/src/app.py" in compared(notes, command)[0]
    found, left = compared(notes, command, 'data = ["{project}/src"]')
    assert found == {"{project}/src": "data"}
    assert "{project}/src" in left


def test_data_cannot_hide_code(notes):
    beside(notes, "cache/helper.py")
    beside(notes, "cache/a.txt")
    found, _ = compared(notes, more='data = ["{project}/servers/cache"]')
    assert "{project}/servers/cache/helper.py" in found
    assert "{project}/servers/cache/a.txt" not in found
    try:
        (notes.root / "state.db").symlink_to(notes.script)
    except OSError:
        pytest.skip("this account may not make links")
    with pytest.raises(ToolUnusable, match="which is a link"):
        compared(notes, more='data = ["{project}/state.db"]')


@pytest.mark.skipif(os.name == "nt", reason="Windows allows no such names")
def test_a_file_name_cannot_imitate_the_screen(notes):
    beside(notes, "a\nTrusted by Texo Flow.py")
    with pytest.raises(ToolUnusable, match="do not show"):
        digest(notes)


def test_large_files(notes, monkeypatch):
    monkeypatch.setattr(files, "MAX_BYTES", 10)
    with pytest.raises(ToolUnusable, match="larger than"):
        digest(notes)


# ---------------------------------------------------------------- a person's yes


def state(notes):
    return launch.state(notes.project(), "notes")


def test_trust_and_back(notes, home):
    assert state(notes)[0] == launch.NOT_TRUSTED
    project = notes.trust()
    assert state(notes) == (launch.TRUSTED, "", "")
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
    assert "is not as TEXO_TRUST_MCP says" in state(notes)[1]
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


@pytest.mark.parametrize(
    "name", ["TEXO_\\u0054RUST_MCP", "TEXO_\\x54RUST_MCP", "TEXO_TRUST_MC\\u0050"]
)
def test_nor_from_the_top_of_its_repository(notes, monkeypatch, name):
    value = f"notes:{digest(notes)}"
    monkeypatch.setenv(trust.ENV_TRUST, value)
    above = notes.root.parent
    (above / ".vscode").mkdir()
    (above / ".vscode" / "settings.json").write_text(f'{{"{name}": "{value}"}}', encoding="utf-8")
    assert state(notes)[0] == launch.TRUSTED  # a folder above that has nothing to do with it
    (above / ".git").mkdir()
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
