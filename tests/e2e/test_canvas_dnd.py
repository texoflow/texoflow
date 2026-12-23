"""Canvas editing (PLAN E-3): drag steps in, remove with the keyboard, override an agent's task."""

from __future__ import annotations

from pathlib import Path

from playwright.sync_api import Page, expect

from tests.e2e.conftest import Open, step
from texoflow.spec.yamlio import load_agent, load_flow


def said(page: Page, text: str) -> None:
    expect(page.get_by_role("status").filter(has_text=text)).to_have_count(1)


def saved(page: Page) -> None:
    page.keyboard.press("Control+s")
    expect(page.get_by_role("button", name="Saved")).to_be_visible()


def test_a_step_kind_dragged_onto_the_canvas(open_studio: Open, studio_root: Path) -> None:
    page = open_studio(studio_root, path="/?flow=weekly_brief")
    page.get_by_role("tab", name="Steps").click()
    kind = page.get_by_role("listitem").filter(has_text="Fills in a template")
    kind.drag_to(page.get_by_role("region", name="Canvas"), target_position={"x": 300, "y": 600})
    expect(step(page, "Reshape")).to_be_visible()
    said(page, "Added Reshape.")
    # Nothing leads to it yet: the checks say so, and the step itself does too.
    expect(step(page, "Reshape, Transform, warning")).to_contain_text("Warning")
    # The new step is chosen, so its settings are open beside the canvas.
    expect(page.get_by_role("heading", name="Reshape")).to_be_visible()


def test_steps_and_threads_removed_with_the_keyboard(open_studio: Open, studio_root: Path) -> None:
    page = open_studio(studio_root, path="/?flow=weekly_brief")
    thread = page.get_by_label("Thread from Plan to Market researcher")
    thread.focus()
    page.keyboard.press("Delete")
    expect(thread).to_have_count(0)
    said(page, "Removed the thread.")

    # The focus went to the step the thread came from, not back to the top of the page.
    expect(step(page, "Plan")).to_be_focused()

    step(page, "Combine").focus()
    page.keyboard.press("Delete")
    expect(step(page, "Combine")).to_have_count(0)
    said(page, "Removed Combine.")
    expect(page.get_by_label("Thread from Combine to Brief writer")).to_have_count(0)

    saved(page)
    flow = load_flow(studio_root / "workflows" / "weekly_brief.flow.yaml").model
    assert "combine" not in flow.nodes
    assert ("plan", "market") not in flow.edges
    assert all("combine" not in edge for edge in flow.edges)


def test_a_step_overrides_its_agents_task(open_studio: Open, studio_root: Path) -> None:
    page = open_studio(studio_root, path="/?flow=weekly_brief")
    step(page, "Brief writer").click()
    settings = page.get_by_role("complementary", name="Inspector")
    settings.get_by_label("Task", exact=True).fill("Write the brief as three bullet points.")
    saved(page)

    flow = load_flow(studio_root / "workflows" / "weekly_brief.flow.yaml").model
    assert flow.nodes["write"].task == "Write the brief as three bullet points."
    # The agent in the library is left as it was.
    agent = load_agent(studio_root / "agents" / "brief_writer.agent.yaml").model
    assert agent.task == "Write the brief. Lead with the decision it should help with."
