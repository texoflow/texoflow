"""A11Y-1: the outline is an editor of its own, and works with the keyboard alone."""

from __future__ import annotations

from pathlib import Path

from playwright.sync_api import Locator, Page, expect

from tests.e2e.conftest import Open, step
from texoflow.cli.scaffold import add_template
from texoflow.spec.yamlio import load_flow


def outline_of(page: Page) -> Locator:
    page.get_by_role("radio", name="Canvas").press("ArrowRight")
    return page.get_by_role("region", name="Outline")


def tab_to(page: Page, target: Locator, limit: int = 60) -> None:
    """Reach a control with Tab only, as a person without a mouse does."""
    for _ in range(limit):
        if target.evaluate("node => node === document.activeElement"):
            return
        page.keyboard.press("Tab")
    raise AssertionError(f"Tab never reached {target}")


def add(page: Page, opener: Locator, kind: str) -> None:
    tab_to(page, opener)
    page.keyboard.press("Enter")
    expect(page.get_by_label("Step", exact=True)).to_be_focused()
    page.keyboard.type(kind)
    tab_to(page, page.get_by_role("button", name="Add", exact=True))
    page.keyboard.press("Enter")


def test_build_a_workflow_with_the_keyboard_only(open_studio: Open, studio_root: Path) -> None:
    page = open_studio(studio_root, path="/?flow=weekly_brief")
    page.get_by_role("button", name="New workflow").press("Enter")
    page.get_by_label("Workflow name").press_sequentially("review_notes")
    page.keyboard.press("Enter")
    expect(page.get_by_role("group", name="Start, Input")).to_be_visible()
    outline = outline_of(page)

    # A loop after the start: its settings open in place, with its first step listed inside it.
    add(page, outline.get_by_role("button", name="Add step", exact=True), "Loop")
    loop = outline.get_by_role("button", name="Repeat Loop")
    expect(loop).to_be_focused()
    expect(loop).to_have_attribute("aria-expanded", "true")
    expect(outline.get_by_role("button", name="Draft Model call")).to_be_visible()

    # A second step inside the loop runs after the first.
    add(page, outline.get_by_role("button", name="Add step to Repeat"), "Brief writer")
    inner = outline.get_by_role("button", name="Brief writer Agent")
    expect(inner).to_be_focused()
    expect(inner).to_contain_text("After Draft")
    settings = outline.get_by_role("group", name="Brief writer settings")
    tab_to(page, settings.get_by_label("Task", exact=True))
    page.keyboard.type("Shorten it.")

    # The arrow keys go from step to step.
    inner.focus()
    page.keyboard.press("ArrowUp")
    expect(outline.get_by_role("button", name="Draft Model call")).to_be_focused()
    page.keyboard.press("Home")
    expect(outline.get_by_role("button", name="Start Input")).to_be_focused()
    page.keyboard.press("End")
    expect(inner).to_be_focused()

    page.keyboard.press("Control+s")
    expect(page.get_by_role("button", name="Saved")).to_be_visible()
    flow = load_flow(studio_root / "workflows" / "review_notes.flow.yaml").model
    loop_node = flow.nodes["repeat"]
    assert list(loop_node.nodes) == ["draft", "brief_writer"]
    assert loop_node.edges == [("draft", "brief_writer")]
    assert loop_node.nodes["brief_writer"].task == "Shorten it."
    assert loop_node.nodes["brief_writer"].input == "$draft"
    assert flow.edges == [("start", "repeat")]


def test_removing_a_step_moves_the_focus_to_its_neighbour(
    open_studio: Open, studio_root: Path
) -> None:
    page = open_studio(studio_root, path="/?flow=weekly_brief")
    outline = outline_of(page)
    row = outline.get_by_role("button", name="Combine Merge")
    row.press("Enter")
    remove = outline.get_by_role("button", name="Remove step")
    tab_to(page, remove)
    page.keyboard.press("Enter")
    expect(row).to_have_count(0)
    expect(page.get_by_role("status").filter(has_text="Removed Combine.")).to_have_count(1)
    expect(outline.get_by_role("button", name="Customer researcher Agent")).to_be_focused()


def test_steps_are_joined_and_parted_in_place(open_studio: Open, studio_root: Path) -> None:
    add_template(studio_root, "review_loop")
    page = open_studio(studio_root, path="/?flow=review_loop")
    outline = outline_of(page)
    critic = outline.get_by_role("button", name="Draft critic Agent")
    critic.press("Enter")
    settings = outline.get_by_role("group", name="Draft critic settings")
    after = settings.get_by_role("checkbox", name="Draft writer")
    after.press("Space")
    expect(critic).to_contain_text("Starts first")
    expect(page.get_by_role("button", name="1 error")).to_be_visible()
    after.press("Space")
    expect(critic).to_contain_text("After Draft writer")
    expect(page.get_by_role("button", name="Checks passed")).to_be_visible()


def test_a_problem_inside_a_loop_marks_the_step_and_leads_to_it(
    open_studio: Open, studio_root: Path
) -> None:
    add_template(studio_root, "review_loop")
    file = studio_root / "workflows" / "review_loop.flow.yaml"
    text = file.read_text("utf-8")
    file.write_text(text.replace("$draft_writer.draft}", "$draft_writer.text}"), "utf-8")
    page = open_studio(studio_root, path="/?flow=review_loop")
    page.get_by_role("button", name="1 error").click()
    page.get_by_role("button", name="Show Draft critic").click()
    inspector = page.get_by_role("complementary", name="Inspector")
    expect(inspector.get_by_role("heading", name="Draft critic")).to_be_visible()
    inspector.get_by_role("button", name="Back to Review").click()
    expect(inspector.get_by_role("heading", name="Review", exact=True)).to_be_visible()
    outline = outline_of(page)
    expect(outline.get_by_role("button", name="Draft critic Agent")).to_contain_text("Error")
    expect(outline.get_by_role("button", name="Draft writer Agent")).not_to_contain_text("Error")


TIMERS_WAIT = """
() => {
  const [later, stop] = [window.setTimeout.bind(window), window.clearTimeout.bind(window)];
  const held = new Map();
  let holding = true;
  window.setTimeout = (run, wait, ...rest) => {
    if (wait || !holding) return later(run, wait, ...rest);
    const id = -1 - held.size;
    held.set(id, run);
    return id;
  };
  window.clearTimeout = (id) => (held.has(id) ? held.set(id, () => {}) : stop(id));
  document.addEventListener("submit", () => {
    later(() => { holding = false; for (const id of held.keys()) held.get(id)(); });
  });
}
"""


def test_a_new_step_has_the_focus_on_a_busy_computer(open_studio: Open, studio_root: Path) -> None:
    """A browser handles keys before timers, so what opening the form left behind can run late."""
    page = open_studio(studio_root, path="/?flow=weekly_brief")
    outline = outline_of(page)
    page.evaluate(TIMERS_WAIT)
    add(page, outline.get_by_role("button", name="Add step", exact=True), "Branch")
    expect(outline.get_by_role("button", name="Decide Branch")).to_be_focused()


def test_a_branch_joins_the_steps_it_chooses(open_studio: Open, studio_root: Path) -> None:
    page = open_studio(studio_root, path="/?flow=weekly_brief")
    outline = outline_of(page)
    add(page, outline.get_by_role("button", name="Add step", exact=True), "Branch")
    expect(outline.get_by_role("button", name="Decide Branch")).to_be_focused()
    add(page, outline.get_by_role("button", name="Add step", exact=True), "Transform")
    outline.get_by_role("button", name="Decide Branch").press("Enter")
    settings = outline.get_by_role("group", name="Decide settings")
    settings.get_by_label("Case 1: when").fill('$write.text == "short"')
    # The new step was joined after the branch, so it already fills the open case.
    expect(settings.get_by_label("Case 1: go to")).to_have_value("reshape")
    page.keyboard.press("Control+s")
    expect(page.get_by_role("button", name="Saved")).to_be_visible()
    flow = load_flow(studio_root / "workflows" / "weekly_brief.flow.yaml").model
    assert [(c.when, c.goto) for c in flow.nodes["decide"].cases] == [
        ('$write.text == "short"', "reshape")
    ]
    assert ("decide", "reshape") in flow.edges
    # A branch only chooses: the step after it works on what came before the branch.
    assert flow.nodes["reshape"].input == "$approve"


def test_router_rules_have_a_form(open_studio: Open, studio_root: Path) -> None:
    page = open_studio(studio_root, path="/?flow=support_triage")
    outline = outline_of(page)
    outline.get_by_role("button", name="Route Router").press("Enter")
    settings = outline.get_by_role("group", name="Route settings")
    expect(settings.get_by_label("Rule 1: when")).to_have_value("$classify.category == 'billing'")
    settings.get_by_label("Otherwise").select_option("Tech agent")
    settings.get_by_role("button", name="Remove rule 2").press("Enter")
    page.keyboard.press("Control+s")
    expect(page.get_by_role("button", name="Saved")).to_be_visible()
    route = load_flow(studio_root / "workflows" / "support_triage.flow.yaml").model.nodes["route"]
    assert [r.agent for r in route.rules] == ["billing_agent"]
    assert route.default == "tech_agent"


def test_the_step_of_a_for_each_can_change_kind(open_studio: Open, studio_root: Path) -> None:
    page = open_studio(studio_root, path="/?flow=weekly_brief")
    outline = outline_of(page)
    add(page, outline.get_by_role("button", name="Add step", exact=True), "For each")
    outline.get_by_role("button", name="Each item Model call").press("Enter")
    settings = outline.get_by_role("group", name="Each item settings")
    settings.get_by_label("Kind of step").select_option("Transform")
    expect(outline.get_by_role("button", name="Each item Transform")).to_be_visible()
    expect(outline.get_by_role("button", name="Remove step")).to_have_count(0)
    page.keyboard.press("Control+s")
    expect(page.get_by_role("button", name="Saved")).to_be_visible()
    node = load_flow(studio_root / "workflows" / "weekly_brief.flow.yaml").model.nodes["for_each"]
    assert node.over == "$approve"
    assert node.node.type == "transform"
    assert node.node.input == "$item"


def test_a_step_that_is_called_node_keeps_its_name(open_studio: Open, studio_root: Path) -> None:
    (studio_root / "workflows" / "names.flow.yaml").write_text(
        "version: 1\nname: names\ninputs: {list: {type: array}}\nnodes:\n"
        "  node: {type: transform, template: hi}\n"
        "  each: {type: map, over: $inputs.list, node: {type: transform, template: hi}}\n"
        "edges: [[node, each]]\n",
        "utf-8",
    )
    page = open_studio(studio_root, path="/?flow=names")
    step(page, "Node, Transform").click()
    settings = page.get_by_role("complementary", name="Inspector")
    expect(settings.get_by_role("heading", name="Node", exact=True)).to_be_visible()
    # Only the one step inside a "for each" has no name of its own.
    step(page, "Each, For each").click()
    settings.get_by_role("button", name="Each item").click()
    expect(settings.get_by_role("heading", name="Each item", exact=True)).to_be_visible()
    outline = outline_of(page)
    expect(outline.get_by_role("button", name="Node Transform")).to_be_visible()
    expect(outline.get_by_role("button", name="Each item Transform")).to_be_visible()
