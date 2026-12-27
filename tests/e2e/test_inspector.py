"""The inspector: forms built from the JSON Schema, saved without losing comments."""

from __future__ import annotations

from pathlib import Path

from playwright.sync_api import expect

from tests.e2e.conftest import Open, step
from texoflow.spec.yamlio import load_flow


def test_a_form_edit_is_saved_and_keeps_comments(open_studio: Open, studio_root: Path) -> None:
    path = studio_root / "workflows" / "weekly_brief.flow.yaml"
    text = path.read_text("utf-8").replace(
        "  approve:\n", "  # A person reads every brief before it goes out.\n  approve:\n"
    )
    path.write_text(text, "utf-8")
    page = open_studio(studio_root, path="/?flow=weekly_brief")
    step(page, "Approve").click()
    settings = page.get_by_role("complementary", name="Inspector")

    # Each field comes from the schema: text, a choice, and a number with its limits.
    settings.get_by_label("Message", exact=True).fill("Send this brief to the whole team?")
    settings.get_by_label("If rejected").select_option("continue")
    settings.get_by_text("More settings").click()
    limit = settings.get_by_label("Time limit (seconds)")
    limit.fill("-5")
    expect(settings.get_by_text("Enter a number above 0.")).to_be_visible()
    limit.fill("600")
    expect(settings.get_by_text("Enter a number above 0.")).to_have_count(0)

    page.keyboard.press("Control+s")
    expect(page.get_by_role("button", name="Saved")).to_be_visible()
    approve = load_flow(path).model.nodes["approve"]
    assert approve.message == "Send this brief to the whole team?"
    assert approve.on_reject == "continue"
    assert approve.timeout_s == 600
    assert "# A person reads every brief before it goes out.\n  approve:" in path.read_text("utf-8")


def test_the_flow_settings_show_how_predictable_it_is(open_studio: Open, studio_root: Path) -> None:
    page = open_studio(studio_root, path="/?flow=weekly_brief")
    page.get_by_role("button", name="Show inspector").click()
    settings = page.get_by_role("complementary", name="Inspector")
    # Two fixed steps, one model call and three agents: (2 + 0.5) / 6.
    expect(settings.get_by_text("42%")).to_be_visible()
    expect(settings).to_contain_text("2 fixed steps, 1 model call and 3 agents.")


def test_a_workflow_without_inputs_says_so(open_studio: Open, studio_root: Path) -> None:
    (studio_root / "workflows" / "plain.flow.yaml").write_text(
        "version: 1\nname: plain\nnodes: {say: {type: llm, model: fast, prompt: Say hi.}}\n",
        "utf-8",
    )
    page = open_studio(studio_root, path="/?flow=plain")
    page.get_by_role("button", name="Show inspector").click()
    for name in ("Inputs", "Outputs"):
        expect(page.get_by_role("group", name=name, exact=True)).to_contain_text("None yet.")
    # A model that is asked for no fields does answer in plain text.
    step(page, "Say").click()
    answer = page.get_by_role("group", name="Answer fields", exact=True)
    expect(answer).to_contain_text("The answer is plain text.")


TOOLS = """
[tools.read_folder]
function = "texoflow.tools:read_folder"

[tools.write_file]
function = "texoflow.tools:write_file"
"""
LIBRARIAN = """version: 1
id: librarian
name: Librarian
description: Keeps the files.
task: Do as you are told.
model: fast
tools: [read_folder, write_file]
permissions: {files: {read: ["data/**"], write: ["out/**"]}}
"""
SHELVES = """version: 1
name: shelves
nodes:
  sort:
    type: agent
    agent: librarian
    input: hi
    tools: [read_folder]  # it may not write
"""


def test_a_step_without_tools_does_not_get_all_of_its_agents(
    open_studio: Open, studio_root: Path
) -> None:
    config = studio_root / "texo.toml"
    config.write_text(config.read_text("utf-8") + TOOLS, "utf-8")
    (studio_root / "agents" / "librarian.agent.yaml").write_text(LIBRARIAN, "utf-8")
    path = studio_root / "workflows" / "shelves.flow.yaml"
    path.write_text(SHELVES, "utf-8")
    page = open_studio(studio_root, path="/?flow=shelves")
    step(page, "Librarian").click()
    tools = page.get_by_role("group", name="Tools", exact=True)
    reads = tools.get_by_role("checkbox", name="read_folder")
    back = tools.get_by_role("button", name="Use the agent's tools")

    reads.uncheck()
    page.keyboard.press("Control+s")
    expect(page.get_by_role("button", name="Saved")).to_be_visible()
    assert load_flow(path).model.nodes["sort"].tools == []
    expect(tools).to_contain_text("Nothing ticked means no tools.")

    # The way back to the agent's own list; the button goes away, so the focus moves on.
    back.press("Enter")
    expect(back).to_have_count(0)
    expect(reads).to_be_focused()
    expect(tools).to_contain_text("uses the agent's own tools (read_folder, write_file)")
    page.keyboard.press("Control+s")
    expect(page.get_by_role("button", name="Saved")).to_be_visible()
    assert load_flow(path).model.nodes["sort"].tools is None
