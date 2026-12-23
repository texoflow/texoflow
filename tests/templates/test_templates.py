"""T-1: every template lints clean, passes its own tests and runs with ``--demo``."""

from __future__ import annotations

import json
import tomllib
from pathlib import Path

import pytest

from tests.cli.conftest import Texo, texo, workdir  # noqa: F401 - fixtures used by name
from texoflow.cli.scaffold import add_template, init_project, templates
from texoflow.project import Project

NAMES = sorted(templates())
PHASE_8 = {"support_triage", "research_write", "review_loop", "contract_review", "folder_qa"}


def test_the_five_starter_templates_ship() -> None:
    assert set(NAMES) >= PHASE_8


@pytest.mark.parametrize("name", NAMES)
def test_lint_and_its_own_tests_pass(name: str, texo: Texo) -> None:  # noqa: F811
    assert texo("init", "--template", name).exit_code == 0
    lint = texo("lint")
    assert lint.exit_code == 0, lint.stdout + lint.stderr
    assert "0 errors, 0 warnings" in lint.stdout
    result = texo("test")
    assert result.exit_code == 0, result.stdout + result.stderr


@pytest.mark.parametrize("name", NAMES)
def test_demo_completes_without_a_key(name: str, texo: Texo) -> None:  # noqa: F811
    result = texo("run", "--demo", name, "--approve", "--json")
    assert result.exit_code == 0, result.stdout + result.stderr
    run = json.loads(result.stdout)
    assert run["status"] == "completed"
    assert run["cost_usd"] == 0
    assert all(run["outputs"].values())


def test_all_templates_fit_in_one_project(texo: Texo, workdir: Path) -> None:  # noqa: F811
    init_project(workdir, None)
    for name in NAMES:
        assert add_template(workdir, name).kept == [], name
    lint = texo("lint")
    assert lint.exit_code == 0, lint.stdout + lint.stderr


# ------------------------------------------------------------ tools in texo.toml


def test_a_template_registers_its_tool(tmp_path: Path) -> None:
    written = init_project(tmp_path, "folder_qa")
    assert "texo.toml (added read_folder)" in written.created
    assert Project.load(tmp_path).config.tools["read_folder"].reads_private is True


def test_adding_twice_changes_nothing(tmp_path: Path) -> None:
    init_project(tmp_path, "folder_qa")
    before = (tmp_path / "texo.toml").read_bytes()
    add_template(tmp_path, "folder_qa")
    assert (tmp_path / "texo.toml").read_bytes() == before


def test_a_tool_of_the_same_name_is_kept(tmp_path: Path) -> None:
    init_project(tmp_path, None)
    toml = tmp_path / "texo.toml"
    mine = toml.read_text("utf-8") + '\n[tools.read_folder]\nfunction = "mine:read"'
    toml.write_text(mine, "utf-8")
    add_template(tmp_path, "folder_qa")
    assert toml.read_text("utf-8") == mine


def test_a_file_without_a_final_newline_stays_valid(tmp_path: Path) -> None:
    (tmp_path / "texo.toml").write_text('[project]\nname = "x"', "utf-8")
    add_template(tmp_path, "folder_qa")
    data = tomllib.loads((tmp_path / "texo.toml").read_text("utf-8"))
    assert data["project"]["name"] == "x"
    assert data["tools"]["read_folder"]["function"] == "texoflow.tools:read_folder"


def test_a_broken_or_missing_config_is_reported_not_changed(tmp_path: Path) -> None:
    toml = tmp_path / "texo.toml"
    toml.write_text("[broken", "utf-8")
    assert any("add the tools" in line for line in add_template(tmp_path, "folder_qa").kept)
    assert toml.read_text("utf-8") == "[broken"
    toml.unlink()
    written = add_template(tmp_path, "folder_qa")
    assert "texo.toml (add the tools read_folder yourself)" in written.kept
    assert not toml.exists()
