"""Which program is started, and with what."""

from __future__ import annotations

import os
import sys
from pathlib import Path

import pytest

from texoflow.errors import ToolUnusable
from texoflow.mcp import launch
from texoflow.project import Project

WINDOWS = sys.platform == "win32"
SCRIPT = "x.cmd" if WINDOWS else "x"


def program(folder, name="npx"):
    """A program that could be found under this name."""
    folder.mkdir(parents=True, exist_ok=True)
    path = folder / (f"{name}.cmd" if WINDOWS else name)
    path.write_text("@echo off\n" if WINDOWS else "#!/bin/sh\n", encoding="utf-8")
    path.chmod(0o755)
    return path


def project(root, command, extra=""):
    root.mkdir(exist_ok=True)
    (root / "texo.toml").write_text(f"[mcp.s]\ncommand = {command}\n{extra}\n", encoding="utf-8")
    return Project.load(root)


NPX = '["npx", "-y", "server@1.2.3", "{project}/notes", "--root={project}"]'


@pytest.fixture
def places(tmp_path, monkeypatch):
    root = tmp_path / "project"
    good = program(tmp_path / "bin")
    monkeypatch.chdir(tmp_path)
    monkeypatch.setenv("PATH", str(good.parent))
    return root, good


def test_the_full_path_and_the_places(places):
    root, good = places
    start = launch.prepare(project(root, NPX), "s")
    assert start.program == good
    assert start.args == ("-y", "server@1.2.3", str(root / "notes"), f"--root={root}")


def test_a_program_in_the_project_or_the_current_folder_is_never_found(places, monkeypatch):
    root, good = places
    program(root / "bin")
    program(root.parent / "here")
    monkeypatch.chdir(root.parent / "here")
    path = [root / "bin", root.parent / "here", Path(), Path("bin"), good.parent]
    monkeypatch.setenv("PATH", os.pathsep.join(map(str, path)))
    start = launch.prepare(project(root, NPX), "s")
    assert start.program == good
    config = Project.load(root)
    environment = start.environment(config, config.config.mcp["s"], "s", root.parent)
    assert environment["PATH"] == str(good.parent)
    monkeypatch.setenv("PATH", str(root / "bin"))
    with pytest.raises(ToolUnusable, match="in the project's own folder, which is not searched"):
        launch.prepare(config, "s")


@pytest.mark.skipif(not WINDOWS, reason="only Windows looks for endings")
def test_only_endings_of_programs_count(places):
    root, good = places
    for ending in (".ps1", ".js", ""):
        (good.parent / f"other{ending}").write_text("x", encoding="utf-8")
    with pytest.raises(ToolUnusable, match="was not found"):
        launch.prepare(project(root, '["other"]'), "s")


@pytest.mark.skipif(not WINDOWS, reason="only Windows has batch files")
@pytest.mark.parametrize("arg", ["a&calc", "%PATH%", "a|b", 'x"y', "^", "!x!", "(a)", "a>b"])
def test_nothing_with_a_meaning_for_cmd_reaches_a_batch_file(places, arg):
    root, _ = places
    with pytest.raises(ToolUnusable, match="where it can mean another command"):
        launch.prepare(project(root, f'["npx", "server@1.2.3", \'{arg}\']'), "s")
    (root.parent / "a & b").mkdir()
    with pytest.raises(ToolUnusable, match="name of the project's folder"):
        launch.prepare(project(root.parent / "a & b", NPX), "s")


def test_a_full_path_into_the_project(places):
    root, good = places
    program(good.parent, "server")
    inside = (root / "data.txt").as_posix()
    command = f'["server", "--file={inside}"]'
    with pytest.raises(ToolUnusable, match=r"Write \{project\}"):
        launch.prepare(project(root, command), "s")
    for spelling in (f"file:///{inside}", f"x;{inside}", inside.replace("data", "d%61ta")):
        with pytest.raises(ToolUnusable, match="by its full path"):
            launch.prepare(project(root, f'["server", "{spelling}"]'), "s")
        with pytest.raises(ToolUnusable, match="by its full path"):
            launch.prepare(project(root, '["server"]', f'env = {{ A = "{spelling}" }}'), "s")
    beside = f"{root.as_posix()}-other/data.txt"  # a neighbour with a longer name
    assert launch.prepare(project(root, f'["server", "{beside}"]'), "s").args == (beside,)


def test_programs_that_are_not_there(places):
    root, good = places
    for command in ('["nowhere"]', f'["{good.as_posix()}x"]', '["{project}/bin/x"]'):
        with pytest.raises(ToolUnusable, match=r"was not found|is not there"):
            launch.prepare(project(root, command), "s")


def test_python_is_ours_and_keeps_no_cache_beside_the_script(places, tmp_path):
    root, _ = places
    (root / "servers").mkdir(parents=True)
    (root / "servers" / "a.py").write_text("", encoding="utf-8")
    made = project(root, '["{python}", "-u", "{project}/servers/a.py", "x"]')
    config = made.config.mcp["s"]
    start = launch.prepare(made, "s")
    assert start.program == Path(sys.executable)
    args = start.python_cache(tmp_path, launch.python_code(config))
    assert args == (
        "-u",
        "-X",
        f"pycache_prefix={tmp_path / 'cache'}",
        str(root / "servers" / "a.py"),
        "x",
    )
    made = project(root, '["{python}", "-I", "-m", "my_server"]')  # -I ignores the environment
    args = launch.prepare(made, "s").python_cache(
        tmp_path, launch.python_code(made.config.mcp["s"])
    )
    assert args == ("-I", "-X", f"pycache_prefix={tmp_path / 'cache'}", "-m", "my_server")
    made = project(root, '["uvx", "python@3.12", "-E", "{project}/servers/a.py"]')
    assert launch.python_code(made.config.mcp["s"]) == 3  # right before the script
    other = project(root, '["server", "-m", "my_server"]')
    assert launch.python_code(other.config.mcp["s"]) is None


def test_secrets_are_added_last(places):
    root, _ = places
    made = project(root, NPX, 'env = { LOG = "warn", K_KEY = "secret:k", DB = "{project}/a.db" }')
    config = made.config.mcp["s"]
    plain = launch.prepare(made, "s").environment(made, config, "s", root)
    assert {k: v for k, v in plain.items() if k != "PATH"} == {
        "PYTHONPYCACHEPREFIX": str(root / "cache"),  # whatever program starts a Python
        "LOG": "warn",
        "DB": str(root / "a.db"),
    }
    assert launch.add_secrets(plain, config, {"k": "value"}.__getitem__)["K_KEY"] == "value"


def test_the_error_output_is_masked_then_cut():
    from texoflow.security.redact import remember

    remember("k", "a-secret-of-some-length")
    errors = launch.ErrorOutput()
    errors.writer.write("x" * 20_000 + "a-secret-of-some-length\x1b[31m red\x07\n")
    errors.release()
    text = errors.text()
    assert "a-secret" not in text
    assert text.endswith("red[U+0007]")
    assert len(text) < 1_600
