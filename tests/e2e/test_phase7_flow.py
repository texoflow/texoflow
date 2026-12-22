"""The Phase 7 exit check (PLAN E-9): build a workflow in the Studio and run it."""

from __future__ import annotations

import json
import re
from pathlib import Path

from playwright.sync_api import expect

from tests.e2e.conftest import Open, PacedProvider, join, step
from texoflow.spec.yamlio import load_agent, load_flow


def test_create_an_agent_drag_it_in_connect_save_and_run(
    open_studio: Open, studio_root: Path
) -> None:
    provider = PacedProvider(["All three claims hold."])
    page = open_studio(studio_root, provider, path="/?flow=weekly_brief")
    library = page.get_by_label("Library")

    # 1. A new agent, from the library.
    library.get_by_role("button", name="New agent").click()
    form = page.get_by_role("form", name="New agent")
    form.get_by_label("Name", exact=True).fill("Fact checker")
    form.get_by_label("Description", exact=True).fill("Checks each claim against its sources.")
    form.get_by_label("Task", exact=True).fill("List every claim and say whether it holds.")
    expect(form.get_by_label("File name")).to_have_value("fact_checker")
    form.get_by_role("button", name="Create agent").click()
    entry = library.get_by_role("button", name=re.compile("^Fact checker"))
    expect(entry).to_be_visible()
    agent = load_agent(studio_root / "agents" / "fact_checker.agent.yaml").model
    assert (agent.name, agent.model) == ("Fact checker", "fast")  # the first model in texo.toml

    # 2. A new, blank workflow.
    page.get_by_role("banner").get_by_role("button", name="New workflow").click()
    page.get_by_label("Workflow name").fill("fact_check")
    page.get_by_role("button", name="Create workflow").click()
    expect(step(page, "Start")).to_be_visible()

    # 3. The agent dragged onto the canvas, and an approval step added.
    canvas = page.get_by_role("region", name="Canvas")
    entry.drag_to(canvas, target_position={"x": 520, "y": 260})
    expect(step(page, "Fact checker")).to_be_visible()
    page.get_by_role("tab", name="Steps").click()
    library.get_by_role("button", name="Add approval step").click()
    expect(step(page, "Approval")).to_be_visible()

    # 4. Threads pulled by mouse: start -> fact checker -> approval.
    join(page, "start", "fact_checker")
    expect(page.get_by_label("Thread from Start to Fact checker")).to_have_count(1)
    join(page, "fact_checker", "approval")
    expect(page.get_by_label("Thread from Fact checker to Approval")).to_have_count(1)

    # 5. Saved: the YAML holds what the canvas shows; positions go to the layout file.
    expect(page.get_by_role("button", name="Save", exact=True)).to_be_enabled()
    page.keyboard.press("Control+s")
    expect(page.get_by_role("button", name="Saved")).to_be_visible()
    flow = load_flow(studio_root / "workflows" / "fact_check.flow.yaml").model
    nodes = {
        k: v.model_dump(exclude_none=True, exclude_defaults=True) for k, v in flow.nodes.items()
    }
    assert nodes["fact_checker"] == {"type": "agent", "agent": "fact_checker", "input": "$start"}
    assert nodes["approval"]["type"] == "human_approval"
    assert nodes["approval"]["input"] == "$fact_checker"
    assert flow.edges == [("start", "fact_checker"), ("fact_checker", "approval")]
    layout = json.loads((studio_root / "workflows" / "fact_check.layout.json").read_text("utf-8"))
    assert set(layout["positions"]) == {"start", "fact_checker", "approval"}

    # 6. Run with the fake provider, and approve.
    page.get_by_role("banner").get_by_role("button", name="Run").click()
    asked = page.get_by_role("group", name="Approval: Approval")
    expect(asked).to_contain_text("All three claims hold.")
    asked.get_by_role("button", name="Approve", exact=True).click()
    expect(page.get_by_text("Run finished", exact=True)).to_be_visible()
    assert len(provider.calls) == 1
    assert "List every claim" in provider.calls[0].messages[0].content
