"""The agent library: search, edit, draft from a description, try, one-off agents."""

from __future__ import annotations

import json
import re
from pathlib import Path

import pytest
from playwright.sync_api import Dialog, Locator, Page, expect

from tests.e2e.conftest import Open, PacedProvider, step
from texoflow.spec.yamlio import load_agent, load_flow


def library(page: Page) -> Locator:
    return page.get_by_label("Library")


def test_search_narrows_the_list(open_studio: Open, studio_root: Path) -> None:
    page = open_studio(studio_root, path="/?flow=weekly_brief")
    agents = library(page)
    agents.get_by_label("Search agents").fill("market")
    expect(agents.get_by_role("button", name=re.compile("^Market researcher"))).to_be_visible()
    expect(agents.get_by_role("button", name=re.compile("^Brief writer"))).to_have_count(0)


def test_editing_a_shared_agent_asks_first(open_studio: Open, studio_root: Path) -> None:
    page = open_studio(studio_root, path="/?flow=weekly_brief")
    library(page).get_by_role("button", name=re.compile("^Brief writer")).click()
    page.get_by_role("button", name="Edit agent").click()
    form = page.get_by_role("form", name="Edit Brief writer")
    form.get_by_label("Task", exact=True).fill("Write the brief in five lines.")
    form.get_by_role("button", name="Save agent").click()

    # Saving changes every workflow that uses it, so the Studio names them and asks.
    expect(form.get_by_role("alert")).to_contain_text("Used in 1 workflow: Weekly brief.")
    path = studio_root / "agents" / "brief_writer.agent.yaml"
    assert "five lines" not in path.read_text("utf-8")
    form.get_by_role("button", name="Save in 1 workflow").click()
    expect(form).to_have_count(0)
    assert load_agent(path).model.task == "Write the brief in five lines."


def test_an_agents_look_is_chosen_by_eye(open_studio: Open, studio_root: Path) -> None:
    page = open_studio(studio_root, path="/?flow=weekly_brief")
    library(page).get_by_role("button", name=re.compile("^Brief writer")).click()
    page.get_by_role("button", name="Edit agent").click()
    form = page.get_by_role("form", name="Edit Brief writer")
    icons = form.get_by_role("group", name="Icon")
    # Without a choice the icon follows the name.
    expect(icons.get_by_role("radio", name="Fits its name (pen)")).to_be_checked()

    icons.get_by_title("Megaphone").click()
    expect(icons.get_by_role("radio", name="Megaphone")).to_be_checked()
    colours = form.get_by_role("group", name="Colour")
    expect(colours.get_by_role("radio", name="Plum")).to_be_checked()
    colours.get_by_role("radio", name="Plum").press("ArrowRight")
    expect(colours.get_by_role("radio", name="Slate")).to_be_checked()
    form.get_by_role("button", name="Save agent").click()
    form.get_by_role("button", name="Save in 1 workflow").click()
    expect(form).to_have_count(0)
    agent = load_agent(studio_root / "agents" / "brief_writer.agent.yaml").model
    assert (agent.icon, agent.color) == ("megaphone", "slate")


def test_draft_from_description_fills_the_form(open_studio: Open, studio_root: Path) -> None:
    draft = {
        "name": "Price watcher",
        "description": "Notes price changes on a list of products.",
        "task": "Compare today's prices with last week's.",
        "instructions": "",
        "tools": ["price_feed"],
        "color": "weld",
    }
    page = open_studio(studio_root, PacedProvider([json.dumps(draft)]), path="/?flow=weekly_brief")
    library(page).get_by_role("button", name="New agent").click()
    form = page.get_by_role("form", name="New agent")
    form.get_by_label("What should the agent do?").fill("Watch prices of our products.")
    form.get_by_role("button", name="Draft", exact=True).click()

    expect(form.get_by_label("Name", exact=True)).to_have_value("Price watcher")
    expect(form.get_by_label("Task", exact=True)).to_have_value(draft["task"])
    expect(form.get_by_label("File name")).to_have_value("price_watcher")
    status = form.get_by_role("status")
    expect(status).to_contain_text("Check every field before you create it.")
    expect(status).to_contain_text("Left out tools this project does not have: price_feed.")
    # Not the drafted colour: the first one that no agent in this project has.
    expect(form.get_by_role("radio", name="Slate")).to_be_checked()
    # A draft is only a draft: nothing is written until the person creates the agent.
    assert not (studio_root / "agents" / "price_watcher.agent.yaml").exists()


def test_try_it_shows_the_answer(open_studio: Open, studio_root: Path) -> None:
    provider = PacedProvider(["Slow delivery, missing parts, rude support."])
    page = open_studio(studio_root, provider, path="/?flow=weekly_brief")
    library(page).get_by_role("button", name=re.compile("^Customer researcher")).click()
    trial = page.get_by_role("region", name="Try it")
    trial.get_by_label("Test input").fill("Reviews of the corner shop")
    trial.get_by_role("button", name="Try it").click()
    expect(trial.get_by_role("heading", name="Answer")).to_be_visible()
    expect(trial).to_contain_text("Slow delivery, missing parts, rude support.")
    assert "Reviews of the corner shop" in provider.calls[0].messages[-1].content


@pytest.mark.parametrize(
    ("cost", "shown"),
    [
        ((1234 * 0.15 + 567 * 0.6) / 1e6, "$0.0005"),
        (0.027768, "$0.0278"),
        ((6 * 0.1) / 1e6, "under $0.0001"),
        (0.0, "$0"),
    ],
)
def test_what_an_answer_cost_is_written_as_an_amount(
    open_studio: Open, studio_root: Path, cost: float, shown: str
) -> None:
    provider = PacedProvider(["Rude support."], cost_per_call=cost)
    page = open_studio(studio_root, provider, path="/?flow=weekly_brief")
    library(page).get_by_role("button", name=re.compile("^Customer researcher")).click()
    trial = page.get_by_role("region", name="Try it")
    trial.get_by_label("Test input").fill("Reviews")
    trial.get_by_role("button", name="Try it").click()
    expect(trial).to_contain_text(f"1 step · {shown} · ")


def test_two_steps_with_one_agent_can_be_told_apart(open_studio: Open, studio_root: Path) -> None:
    page = open_studio(studio_root, path="/?flow=weekly_brief")
    expect(page.locator(".step-id")).to_have_count(0)
    library(page).get_by_role("button", name="Add Brief writer to the workflow").click()
    # Both say what they are called in the file.
    expect(step(page, "Brief writer, Agent, brief_writer")).to_contain_text("brief_writer")
    expect(step(page, "Brief writer, Agent, write")).to_contain_text("write")


def test_a_paid_answer_outlives_the_panel(open_studio: Open, studio_root: Path) -> None:
    provider = PacedProvider(["Slow delivery.", "Rude support."])
    page = open_studio(studio_root, provider, path="/?flow=weekly_brief")
    customer = library(page).get_by_role("button", name=re.compile("^Customer researcher"))
    customer.click()
    trial = page.get_by_role("region", name="Try it")
    trial.get_by_label("Test input").fill("Reviews")
    trial.get_by_role("button", name="Try it").click()
    expect(trial).to_contain_text("Slow delivery.")

    # Another agent has its own, empty panel; a narrow window closes the inspector altogether.
    library(page).get_by_role("button", name=re.compile("^Brief writer")).click()
    expect(trial.get_by_label("Test input")).to_have_value("")
    expect(trial.get_by_role("heading", name="Answer")).to_have_count(0)
    page.set_viewport_size({"width": 1024, "height": 900})
    expect(trial).to_have_count(0)
    page.set_viewport_size({"width": 1440, "height": 900})
    customer.click()
    expect(trial).to_contain_text("Slow delivery.")
    expect(trial.get_by_label("Test input")).to_have_value("Reviews")

    # An answer that arrives while the panel is closed is there when it opens again.
    provider.hold_at = 1
    trial.get_by_role("button", name="Try it").click()
    expect(trial.get_by_role("button", name="Waiting for the answer")).to_be_disabled()
    page.get_by_role("button", name="Hide inspector").click()
    provider.hold_at = None
    page.get_by_role("button", name="Show inspector").click()
    expect(trial).to_contain_text("Rude support.")

    # The agent file changes: the answer stays, marked as the older version's.
    path = studio_root / "agents" / "customer_researcher.agent.yaml"
    path.write_text(path.read_text("utf-8") + "# edited by hand\n", "utf-8")
    expect(trial).to_contain_text("The agent has changed since it gave this answer.")
    expect(trial).to_contain_text("Rude support.")


def test_a_one_off_agent_goes_to_the_library(open_studio: Open, studio_root: Path) -> None:
    page = open_studio(studio_root, path="/?flow=weekly_brief")
    page.get_by_role("tab", name="Steps").click()
    library(page).get_by_role("button", name="Add agent step").click()
    one_off = page.get_by_role("group", name="One-off agent")
    expect(one_off).to_be_visible()
    one_off.get_by_label("Task", exact=True).fill("Name the riskiest claim in the brief.")
    one_off.get_by_role("button", name="Save to library").click()

    form = page.get_by_role("form", name="New agent")
    expect(form.get_by_label("Task", exact=True)).to_have_value(
        "Name the riskiest claim in the brief."
    )
    form.get_by_label("Name", exact=True).fill("Risk reader")
    form.get_by_role("button", name="Create agent").click()

    # The step now uses the library agent; saving the workflow keeps that.
    expect(page.get_by_label("Agent", exact=True)).to_have_value("risk_reader")
    page.keyboard.press("Control+s")
    expect(page.get_by_role("button", name="Saved")).to_be_visible()
    flow = load_flow(studio_root / "workflows" / "weekly_brief.flow.yaml").model
    assert flow.nodes["new_agent"].agent == "risk_reader"
    assert load_agent(studio_root / "agents" / "risk_reader.agent.yaml").model.name == "Risk reader"


ONE_OFF = """version: 1
name: {name}
nodes:
  new_agent:
    type: agent
    agent: {{name: {agent}, description: Writes., task: Write about {name}., model: fast}}
    input: hi
"""


def test_a_kept_agent_form_stays_with_its_step(open_studio: Open, studio_root: Path) -> None:
    folder = studio_root / "workflows"
    for name, agent in (("alpha", "Ann"), ("beta", "Ben")):
        text = ONE_OFF.format(name=name, agent=agent)
        (folder / f"{name}.flow.yaml").write_text(text, "utf-8")
    page = open_studio(studio_root, path="/?flow=alpha")
    inspector = page.get_by_role("complementary", name="Inspector")
    form = page.get_by_role("form", name="New agent")
    to_library = inspector.get_by_role("button", name="Save to library")
    step(page, "Ann").click()
    to_library.click()
    form.get_by_label("Description", exact=True).fill("Half written.")

    # The step of another workflow has the same name in its file, but not the same agent.
    page.get_by_label("Workflow", exact=True).select_option("beta")
    step(page, "Ben").click()
    to_library.click()
    expect(form.get_by_label("Name", exact=True)).to_have_value("Ben")
    expect(form.get_by_label("Task", exact=True)).to_have_value("Write about beta.")

    # What was typed for the first one is still there.
    page.get_by_label("Workflow", exact=True).select_option("alpha")
    step(page, "Ann").click()
    to_library.click()
    expect(form.get_by_label("Description", exact=True)).to_have_value("Half written.")

    # A new step takes the name of the removed one. It starts afresh.
    step(page, "Ann").click()
    page.keyboard.press("Delete")
    expect(step(page, "Ann")).to_have_count(0)
    page.get_by_role("tab", name="Steps").click()
    library(page).get_by_role("button", name="Add agent step").click()
    assert page.locator(".react-flow__node").get_attribute("data-id") == "new_agent"
    to_library.click()
    expect(form.get_by_label("Name", exact=True)).to_have_value("New agent")


def test_an_agent_changed_on_disk_is_not_overwritten(open_studio: Open, studio_root: Path) -> None:
    path = studio_root / "agents" / "brief_writer.agent.yaml"
    open_studio.requests_may_fail = True
    page = open_studio(studio_root, path="/?flow=weekly_brief")
    library(page).get_by_role("button", name=re.compile("^Brief writer")).click()
    page.get_by_role("button", name="Edit agent").click()
    form = page.get_by_role("form", name="Edit Brief writer")
    form.get_by_label("Description", exact=True).fill("Mine.")
    save = form.get_by_role("button", name="Save agent")

    # The page has not heard of the change yet: the server refuses it.
    page.route("**/api/agents", lambda route: route.abort())
    path.write_text(path.read_text("utf-8").replace("Write the brief.", "Theirs."), "utf-8")
    save.click()
    form.get_by_role("button", name="Save in 1 workflow").click()
    notice = form.get_by_text("The file changed on disk while you were editing.")
    expect(notice).to_be_visible()
    assert "Theirs." in path.read_text("utf-8")
    form.get_by_role("button", name="Load the file").click()
    expect(notice).to_have_count(0)
    expect(form.get_by_label("Task", exact=True)).to_have_value(re.compile("^Theirs[.]"))
    page.unroute("**/api/agents")

    # The page has heard of it: it says so before anybody saves.
    form.get_by_label("Description", exact=True).fill("Mine.")
    path.write_text(path.read_text("utf-8").replace("Theirs.", "Theirs again."), "utf-8")
    expect(notice).to_be_visible()
    expect(save).to_be_disabled()
    form.get_by_role("button", name="Load the file").click()
    expect(form.get_by_label("Task", exact=True)).to_have_value(re.compile("^Theirs again[.]"))
    form.get_by_label("Description", exact=True).fill("Mine, on top of theirs.")
    save.click()
    form.get_by_role("button", name="Save in 1 workflow").click()
    expect(form).to_have_count(0)
    agent = load_agent(path).model
    assert agent.description == "Mine, on top of theirs."
    assert agent.task.startswith("Theirs again.")


def test_a_half_written_agent_is_kept(open_studio: Open, studio_root: Path) -> None:
    page = open_studio(studio_root, path="/?flow=weekly_brief")
    empty_canvas = page.locator(".react-flow__pane")
    library(page).get_by_role("button", name="New agent").click()
    new = page.get_by_role("form", name="New agent")
    new.get_by_label("Task", exact=True).fill("Ten minutes of typing")
    empty_canvas.click(position={"x": 20, "y": 20})
    expect(new).to_have_count(0)
    library(page).get_by_role("button", name="New agent").click()
    expect(new.get_by_label("Task", exact=True)).to_have_value("Ten minutes of typing")

    entry = library(page).get_by_role("button", name=re.compile("^Brief writer"))
    entry.click()
    page.get_by_role("button", name="Edit agent").click()
    form = page.get_by_role("form", name="Edit Brief writer")
    form.get_by_label("Task", exact=True).fill("Another ten")
    empty_canvas.click(position={"x": 20, "y": 20})
    expect(entry).to_contain_text("Not saved")
    entry.click()
    expect(form.get_by_label("Task", exact=True)).to_have_value("Another ten")

    # The browser asks before it closes the tab.
    asked: list[str] = []

    def stay(dialog: Dialog) -> None:
        asked.append(dialog.type)
        dialog.accept()

    page.once("dialog", stay)
    page.reload()
    assert asked == ["beforeunload"]


def test_cancel_drops_what_was_typed(open_studio: Open, studio_root: Path) -> None:
    page = open_studio(studio_root, path="/?flow=weekly_brief")
    entry = library(page).get_by_role("button", name=re.compile("^Brief writer"))
    entry.click()
    page.get_by_role("button", name="Edit agent").click()
    form = page.get_by_role("form", name="Edit Brief writer")
    form.get_by_label("Task", exact=True).fill("Never mind")
    form.get_by_role("button", name="Cancel").click()
    expect(entry).not_to_contain_text("Not saved")
    page.get_by_role("button", name="Edit agent").click()
    expect(form.get_by_label("Task", exact=True)).to_have_value(re.compile("^Write the brief."))


def test_an_agent_whose_file_is_gone_is_saved_again(open_studio: Open, studio_root: Path) -> None:
    path = studio_root / "agents" / "brief_writer.agent.yaml"
    page = open_studio(studio_root, path="/?flow=weekly_brief")
    library(page).get_by_role("button", name=re.compile("^Brief writer")).click()
    page.get_by_role("button", name="Edit agent").click()
    form = page.get_by_role("form", name="Edit Brief writer")
    form.get_by_label("Task", exact=True).fill("Mine")
    path.unlink()
    expect(form).to_contain_text("The file of this agent is not in the project any more.")
    form.get_by_role("button", name="Save agent").click()
    form.get_by_role("button", name="Save in 1 workflow").click()
    expect(form).to_have_count(0)
    assert load_agent(path).model.task == "Mine"


COUNTER = """version: 1
id: counter
name: Counter
description: Counts things.
task: Count.
model: smart
input_schema:
  n: {type: integer}
  items: {type: array}
  loud: {type: boolean}
  size: {enum: [small, large]}
  note: {type: string, required: false}
"""


def test_try_it_sends_what_the_agent_asks_for(open_studio: Open, studio_root: Path) -> None:
    (studio_root / "agents" / "counter.agent.yaml").write_text(COUNTER, "utf-8")
    page = open_studio(studio_root, PacedProvider(["Two."]), path="/?flow=weekly_brief")
    sent: list[object] = []
    page.on(
        "request",
        lambda r: sent.append(r.post_data_json["input"]) if r.url.endswith("/try") else None,
    )
    entry = library(page).get_by_role("button", name=re.compile("^Counter"))
    entry.click()
    trial = page.get_by_role("region", name="Try it")
    trial.get_by_label("Items").fill('["a", "b"]')
    trial.get_by_role("button", name="Try it").click()
    # An empty number is not zero.
    expect(trial.get_by_label("N", exact=True)).to_be_focused()
    expect(trial).to_contain_text("Fill this in to try the agent.")
    assert sent == []
    trial.get_by_label("N", exact=True).fill("2")
    trial.get_by_label("Loud").check()
    trial.get_by_label("Size").select_option("large")

    # What was typed is kept, like the answer.
    library(page).get_by_role("button", name=re.compile("^Brief writer")).click()
    entry.click()
    expect(trial.get_by_label("Loud")).to_be_checked()
    trial.get_by_role("button", name="Try it").click()
    expect(trial).to_contain_text("Two.")
    assert sent == [{"n": 2, "items": ["a", "b"], "loud": True, "size": "large"}]
