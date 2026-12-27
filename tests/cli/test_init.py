"""``texo init`` and ``texo templates``."""

from __future__ import annotations

import re
import shlex
import sys
from pathlib import Path

import pytest

from tests.cli.conftest import Texo
from texoflow.cli.scaffold import add_template, init_project, project_toml, templates
from texoflow.compile import compile_document
from texoflow.errors import TexoError
from texoflow.project import Project
from texoflow.spec import load_flow


def test_init_creates_a_working_project(texo: Texo, workdir: Path) -> None:
    result = texo("init")
    assert result.exit_code == 0
    for item in ["texo.toml", "agents", "workflows", "prompts", ".gitignore"]:
        assert (workdir / item).exists(), item
    assert (workdir / "workflows" / "hello.flow.yaml").is_file()
    assert ".texo/" in (workdir / ".gitignore").read_text(encoding="utf-8")
    assert "texo run --demo" in result.stdout
    project = Project.load(workdir)
    assert project.config.models["fast"] == "ollama:llama3.2"
    assert project.config.limits.max_cost_usd_per_day == 5.0


def test_init_never_overwrites(texo: Texo, workdir: Path) -> None:
    (workdir / "texo.toml").write_text('[project]\nname = "mine"\n', encoding="utf-8")
    (workdir / "workflows").mkdir()
    (workdir / "workflows" / "hello.flow.yaml").write_text("# my own\n", encoding="utf-8")
    result = texo("init")
    assert result.exit_code == 0
    assert (workdir / "texo.toml").read_text(encoding="utf-8") == '[project]\nname = "mine"\n'
    assert (workdir / "workflows" / "hello.flow.yaml").read_text(encoding="utf-8") == "# my own\n"
    assert "kept" in result.stdout
    assert "texo.toml" in result.stdout


def test_init_twice_adds_the_gitignore_line_once(texo: Texo, workdir: Path) -> None:
    (workdir / ".gitignore").write_text("node_modules/", encoding="utf-8")
    texo("init")
    texo("init")
    text = (workdir / ".gitignore").read_text(encoding="utf-8")
    assert text.startswith("node_modules/\n")
    assert text.count(".texo/") == 1


def test_init_bare(texo: Texo, workdir: Path) -> None:
    assert texo("init", "--bare").exit_code == 0
    assert (workdir / "texo.toml").is_file()
    assert list((workdir / "workflows").iterdir()) == []


def test_init_into_a_new_folder_with_a_template(texo: Texo, workdir: Path) -> None:
    result = texo("init", "support", "--template", "support_triage")
    assert result.exit_code == 0
    root = workdir / "support"
    assert (root / "agents" / "billing_agent.agent.yaml").is_file()
    assert 'name = "support"' in (root / "texo.toml").read_text(encoding="utf-8")


def next_steps(printed: str) -> list[str]:
    lines = printed.partition("Next:\n")[2].splitlines()
    return [re.split(r"\s{3,}", line.strip())[0] for line in lines]


def test_the_next_steps_start_in_the_new_folder(texo: Texo) -> None:
    steps = next_steps(texo("init", "my shop", "--bare").stdout)
    assert steps == ['cd "my shop"', "texo run --demo", "texo lint", "texo studio"]
    assert next_steps(texo("init", "--bare").stdout)[0] == "texo run --demo", "already there"


@pytest.mark.parametrize("name", sorted(templates()))
def test_the_next_steps_give_the_inputs_a_run_needs(name: str, texo: Texo, workdir: Path) -> None:
    """Copied as they are, the commands get as far as asking the model."""
    steps = next_steps(texo("init", "-t", name).stdout)
    (command,) = [s for s in steps if s.startswith("texo run ") and "--demo" not in s]
    (workdir / "empty.json").write_text('{"version": 1, "responses": {}}', encoding="utf-8")
    result = texo(*shlex.split(command)[1:], "--replay", "empty.json")
    assert "No recorded response" in result.stderr, result.stderr


def test_init_with_an_unknown_template_writes_nothing(texo: Texo, workdir: Path) -> None:
    result = texo("init", "--template", "nope")
    assert result.exit_code == 1
    assert "There is no template named 'nope'." in result.stderr
    assert list(workdir.iterdir()) == []


def test_project_name_cannot_break_out_of_its_string() -> None:
    text = project_toml('evil"\n[x]')
    assert 'name = "evilx"' in text
    assert "\n[x]" not in text


def test_templates_lists_every_template(texo: Texo) -> None:
    result = texo("templates")
    assert result.exit_code == 0
    for name in templates():
        assert name in result.stdout


@pytest.mark.parametrize("name", sorted(templates()))
def test_every_template_compiles_clean(name: str, tmp_path: Path) -> None:
    init_project(tmp_path, name)
    project = Project.load(tmp_path)
    flow = tmp_path / "workflows" / f"{templates()[name].flow}.flow.yaml"
    result = compile_document(load_flow(flow), project)
    assert result.diagnostics == [], [d.render() for d in result.diagnostics]


@pytest.mark.parametrize("name", sorted(templates()))
def test_every_template_has_demo_inputs_and_tests(name: str, tmp_path: Path) -> None:
    info = templates()[name]
    assert info.demo_inputs
    init_project(tmp_path, name)
    assert (tmp_path / "workflows" / f"{info.flow}.test.yaml").is_file()
    assert (tmp_path / "workflows" / f"{info.flow}.recording.json").is_file()


@pytest.mark.parametrize("folder", ["agents", "workflows"])
def test_a_template_never_follows_a_linked_folder(tmp_path: Path, folder: str) -> None:
    root, outside = tmp_path / "shop", tmp_path / "outside"
    root.mkdir()
    outside.mkdir()
    if sys.platform == "win32":
        import _winapi

        _winapi.CreateJunction(str(outside), str(root / folder))
    else:
        (root / folder).symlink_to(outside, target_is_directory=True)
    with pytest.raises(TexoError, match="outside the project"):
        add_template(root, "support_triage")
    assert list(outside.iterdir()) == []


@pytest.mark.parametrize("folder", ["shop", "shop/agents", "shop/workflows"])
def test_init_where_a_file_is_in_the_way(texo: Texo, workdir: Path, folder: str) -> None:
    (workdir / folder).parent.mkdir(exist_ok=True)
    (workdir / folder).write_text("mine", encoding="utf-8")
    result = texo("init", "shop")
    assert result.exit_code == 1
    assert f"{folder} is a file, and a folder is needed there" in result.stderr
    assert (workdir / folder).read_text(encoding="utf-8") == "mine"
    assert not (workdir / "shop" / "texo.toml").exists()  # nothing half done


def test_a_template_with_a_file_in_the_way(tmp_path: Path) -> None:
    init_project(tmp_path, None)
    (tmp_path / "example_notes").write_text("mine", encoding="utf-8")
    with pytest.raises(TexoError, match="example_notes is a file"):
        add_template(tmp_path, "folder_qa")
    assert not any((tmp_path / "workflows").iterdir())  # nothing half done


def test_a_template_adds_its_tools_after_a_byte_order_mark(tmp_path: Path) -> None:
    config = tmp_path / "texo.toml"
    config.write_text('[project]\nname = "x"\n', encoding="utf-8-sig")  # Windows PowerShell
    written = init_project(tmp_path, "folder_qa")
    assert "texo.toml (added read_folder)" in written.created
    assert "read_folder" in Project.load(tmp_path).config.tools


def test_a_template_never_breaks_a_config(tmp_path: Path) -> None:
    config = tmp_path / "texo.toml"
    text = 'tools = {}\n[project]\nname = "x"\n'  # TOML has no way to add to this from outside
    config.write_text(text, encoding="utf-8")
    written = init_project(tmp_path, "folder_qa")
    assert config.read_text(encoding="utf-8") == text
    assert "texo.toml (add the tools read_folder yourself)" in written.kept


def test_the_easiest_template_is_listed_first() -> None:
    assert list(templates())[:2] == ["hello", "support_triage"]


def test_init_only_adds_to_an_existing_gitignore(texo: Texo, workdir: Path) -> None:
    (workdir / ".gitignore").write_bytes(b"dist/\r\nbuild/\r\n")
    assert texo("init").exit_code == 0
    assert (workdir / ".gitignore").read_bytes().startswith(b"dist/\r\nbuild/\r\n")
    assert b".texo/" in (workdir / ".gitignore").read_bytes()


def test_init_leaves_a_gitignore_it_cannot_read(texo: Texo, workdir: Path) -> None:
    before = "dist/\n".encode("utf-16")  # what PowerShell's ">" writes
    (workdir / ".gitignore").write_bytes(before)
    result = texo("init")
    assert result.exit_code == 0
    assert (workdir / ".gitignore").read_bytes() == before
    assert "add .texo/ yourself" in result.stdout.replace("\n", " ")
