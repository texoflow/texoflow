"""Tools of MCP servers in the Studio: where they come from, and what to do until one is trusted."""

from __future__ import annotations

import shutil
from pathlib import Path

import pytest
from playwright.sync_api import expect

from tests.e2e.conftest import SCREENS, Open, step
from tests.e2e.test_screens import shoot
from tests.mcp.conftest import READ, SERVER
from texoflow.mcp import folders, launch, trust
from texoflow.mcp.lock import Lock, write_lock
from texoflow.project import Project

SETTINGS = """
[mcp.notes]
command = ["{python}", "{project}/servers/server.py", "normal"]
data = ["{project}/servers/calls.log"]

[tools.read_note]
mcp = "notes:read_note"
outbound = false
"""
WORKFLOW = """\
version: 1
name: shopping
description: Reads the note with the shopping list.
inputs: {name: {type: string, default: milk}}
nodes:
  read: {type: tool, tool: read_note, input: {name: $inputs.name}}
outputs: {text: {type: string, from: $read.text}}
"""


@pytest.fixture
def root(
    studio_root: Path, tmp_path_factory: pytest.TempPathFactory, monkeypatch: pytest.MonkeyPatch
) -> Path:
    """The shop's project, with a server of its own that nobody has trusted on this computer."""
    home = tmp_path_factory.mktemp("home")
    monkeypatch.setattr(folders, "_home", lambda: home)
    monkeypatch.delenv(trust.ENV_TRUST, raising=False)
    (studio_root / "servers").mkdir()
    shutil.copy(SERVER, studio_root / "servers" / "server.py")
    with (studio_root / "texo.toml").open("a", encoding="utf-8") as settings:
        settings.write(SETTINGS)
    write_lock(studio_root, Lock({"notes": {"read_note": READ}}))
    flow = studio_root / "workflows" / "shopping.flow.yaml"
    flow.write_text(WORKFLOW, encoding="utf-8")
    return studio_root


def agree(root: Path) -> None:
    """What ``texo mcp trust notes`` saves after a yes."""
    project = Project.load(root)
    program = launch.prepare(project, "notes").program
    trust.agree(project, trust.pin(project, "notes"), str(program))


@pytest.mark.parametrize("scheme", ["light", "dark"])
def test_a_server_nobody_trusted_yet(open_studio: Open, root: Path, scheme: str) -> None:
    page = open_studio(root, path="/?flow=shopping", scheme=scheme)
    page.get_by_role("button", name="1 warning").click()
    problems = page.get_by_role("complementary", name="Inspector")
    expect(problems.get_by_text("is not trusted on this computer")).to_be_visible()
    expect(problems.get_by_text("texo mcp trust notes")).to_be_visible()

    page.get_by_role("tab", name="Steps").click()
    library = page.get_by_role("complementary", name="Library")
    library.get_by_role("heading", name="Tools of this project").scroll_into_view_if_needed()
    expect(library.get_by_text("texo mcp trust notes", exact=True)).to_be_visible()
    expect(library.get_by_role("button", name="Copy command")).to_be_visible()
    expect(library.get_by_text("MCP server notes", exact=True)).to_be_visible()
    expect(library.get_by_text("Not trusted yet", exact=True)).to_be_visible()
    shoot(page, "20-tools", scheme, both=False, focus="Tools of this project")
    page.set_viewport_size({"width": 1024, "height": 768})
    page.get_by_role("button", name="Show library").click()
    page.get_by_role("tab", name="Steps").click()
    library.get_by_text("Not trusted yet", exact=True).scroll_into_view_if_needed()
    page.screenshot(path=SCREENS / f"20-tools-{scheme}-1024.png")

    agree(root)
    page.evaluate("window.dispatchEvent(new Event('focus'))")
    expect(page.get_by_role("button", name="Checks passed")).to_be_visible()
    expect(library.get_by_role("button", name="Copy command")).to_have_count(0)
    expect(library.get_by_text("Not trusted yet", exact=True)).to_have_count(0)
    page.set_viewport_size({"width": 1440, "height": 900})
    shoot(page, "21-tools-trusted", scheme, both=False, focus="Tools of this project")


def test_a_tool_becomes_a_step_and_runs(open_studio: Open, root: Path) -> None:
    agree(root)
    page = open_studio(root, path="/?flow=shopping")
    page.get_by_role("banner").get_by_role("button", name="Run").click()
    page.get_by_role("region", name="Inputs").get_by_role("button", name="Run").click()
    result = page.get_by_role("region", name="Result")
    expect(result.get_by_text("Buy milk")).to_be_visible(timeout=20_000)

    page.get_by_role("tab", name="Steps").click()
    page.get_by_role("button", name="Add a step with read_note").click()
    expect(step(page, "Read note")).to_be_visible()
    expect(page.get_by_role("button", name="1 error")).to_be_visible()  # the input is missing


def test_an_agent_form_says_where_a_tool_comes_from(open_studio: Open, root: Path) -> None:
    page = open_studio(root)
    page.get_by_role("button", name="New agent").click()
    tool = page.get_by_role("checkbox", name="read_note from notes, not trusted yet")
    expect(tool).to_be_visible()
    tool.check()
    expect(tool).to_be_checked()
