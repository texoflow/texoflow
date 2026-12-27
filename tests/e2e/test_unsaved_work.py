"""Unsaved work survives what happens to the files, and "Saved" is only said of all of it."""

from __future__ import annotations

import json
from pathlib import Path

import pytest
from playwright.sync_api import APIResponse, Locator, Page, Route, expect

from tests.e2e.conftest import Open, step
from texoflow.spec.yamlio import load_flow

FLOW = "/?flow=weekly_brief"
MINE = "Hours of my work"


def flow_file(root: Path) -> Path:
    return root / "workflows" / "weekly_brief.flow.yaml"


def inspector(page: Page) -> Locator:
    return page.get_by_role("complementary", name="Inspector")


def message(page: Page) -> Locator:
    return inspector(page).get_by_label("Message", exact=True)


def save_button(page: Page) -> Locator:
    return page.locator(".topbar-save")


def edit(page: Page) -> None:
    """Change the approval's message and wait until the change is checked."""
    step(page, "Approve").click()
    with page.expect_response("**/api/check/flow"):
        message(page).fill(MINE)
    expect(page.get_by_role("button", name="Checks passed")).to_be_visible()


class Held:
    """Requests kept waiting until the test lets them, and all later ones, through."""

    def __init__(self, page: Page, url: str) -> None:
        self.page = page
        self.routes: list[Route] = []
        self.holding = True
        page.route(url, self._take)

    def _take(self, route: Route) -> None:
        if self.holding:
            self.routes.append(route)
        else:
            route.continue_()

    def wait(self, count: int) -> None:
        for _ in range(100):
            if len(self.routes) >= count:
                break
            self.page.wait_for_timeout(50)
        assert len(self.routes) == count

    def release(self) -> None:
        self.holding = False
        for route in self.routes:
            route.continue_()


def other_file_changes(root: Path) -> None:
    """News from the disk, so the page loads everything again."""
    prompt = root / "prompts" / "classify.md"
    prompt.write_text(prompt.read_text("utf-8") + "\n", "utf-8")


def test_a_missing_file_does_not_take_the_changes(open_studio: Open, studio_root: Path) -> None:
    """`git stash` and a branch switch take the file away for a moment."""
    open_studio.requests_may_fail = True
    page = open_studio(studio_root, path=FLOW)
    edit(page)
    path = flow_file(studio_root)
    content = path.read_bytes()
    path.unlink()
    gone = page.get_by_text("The file of this workflow is not in the project any more.")
    expect(gone).to_be_visible()
    # No other workflow opened in its place.
    expect(page.get_by_label("Workflow", exact=True)).to_have_value("weekly_brief")
    expect(message(page)).to_have_value(MINE)

    path.write_bytes(content)
    expect(gone).to_have_count(0)
    expect(message(page)).to_have_value(MINE)
    page.keyboard.press("Control+s")
    expect(save_button(page)).to_have_text("Saved")
    assert MINE in path.read_text("utf-8")


def test_a_workflow_whose_file_is_gone_is_saved_again(open_studio: Open, studio_root: Path) -> None:
    open_studio.requests_may_fail = True
    page = open_studio(studio_root, path=FLOW)
    edit(page)
    path = flow_file(studio_root)
    path.unlink()
    page.get_by_role("button", name="Save it again").click()
    expect(save_button(page)).to_have_text("Saved")
    expect(page.get_by_text("not in the project any more")).to_have_count(0)
    expect(page.get_by_label("Workflow", exact=True)).to_have_value("weekly_brief")
    expect(message(page)).to_have_value(MINE)
    assert load_flow(path).model.nodes["approve"].message == MINE


def test_a_file_that_cannot_be_read_does_not_take_the_changes(
    open_studio: Open, studio_root: Path
) -> None:
    """Another program can hold a lock on the file. Only the workflow's own request fails."""
    open_studio.requests_may_fail = True
    page = open_studio(studio_root, path=FLOW)
    edit(page)
    body = json.dumps({"error": {"message": "It is locked.", "fix": "Wait."}})
    page.route(
        "**/api/flows/weekly_brief",
        lambda route: route.fulfill(status=500, content_type="application/json", body=body),
    )
    other_file_changes(studio_root)
    notice = page.get_by_text("The project's files could not be read just now.")
    expect(notice).to_be_visible()
    expect(message(page)).to_have_value(MINE)
    page.unroute("**/api/flows/weekly_brief")
    page.get_by_role("button", name="Try again").click()
    expect(notice).to_have_count(0)
    expect(message(page)).to_have_value(MINE)
    expect(save_button(page)).to_be_enabled()


def test_a_workflow_that_cannot_be_loaded_says_so(open_studio: Open, studio_root: Path) -> None:
    open_studio.requests_may_fail = True
    page = open_studio(studio_root, path="/?flow=support_triage")
    expect(step(page, "Classify")).to_be_visible()
    body = json.dumps({"error": {"message": "It is locked.", "fix": "Wait."}})
    refused: list[str] = []

    def refuse(route: Route) -> None:
        route.fulfill(status=500, content_type="application/json", body=body)
        refused.append(route.request.url)

    page.route("**/api/flows/weekly_brief", refuse)
    page.goto(page.url.replace("support_triage", "weekly_brief"))
    problem = page.locator(".middle").get_by_role("alert")
    expect(problem).to_contain_text("It is locked.")
    # The page loads everything once more when it is connected. The rest answers later than the
    # workflow, and must not wipe its problem.
    for _ in range(100):
        if len(refused) > 1:
            break
        page.wait_for_timeout(50)
    assert len(refused) == 2
    page.wait_for_timeout(300)
    expect(problem).to_contain_text("It is locked.")
    page.unroute("**/api/flows/weekly_brief")
    page.get_by_role("button", name="Try again").click()
    expect(step(page, "Approve")).to_be_visible()


def test_two_quick_joins_are_both_made(open_studio: Open, studio_root: Path) -> None:
    page = open_studio(studio_root, path=FLOW)
    step(page, "Approve").click()
    checks = Held(page, "**/api/check/flow")
    after = inspector(page).get_by_role("group", name="Runs after")
    plan = after.get_by_role("checkbox", name="Plan")
    combine = after.get_by_role("checkbox", name="Combine")
    plan.click()
    combine.click()
    checks.wait(2)
    checks.release()
    expect(plan).to_be_checked()
    expect(combine).to_be_checked()
    page.keyboard.press("Control+s")
    expect(save_button(page)).to_have_text("Saved")
    edges = [tuple(edge) for edge in load_flow(flow_file(studio_root)).model.edges]
    assert {("plan", "approve"), ("combine", "approve")} <= set(edges)


def test_a_change_on_disk_that_is_undone_no_longer_counts(
    open_studio: Open, studio_root: Path
) -> None:
    page = open_studio(studio_root, path=FLOW)
    edit(page)
    path = flow_file(studio_root)
    content = path.read_bytes()
    path.write_bytes(content + b"# a note\n")
    notice = page.get_by_text("The file changed on disk while you were editing.")
    expect(notice).to_be_visible()
    path.write_bytes(content)
    expect(notice).to_have_count(0)
    page.keyboard.press("Control+s")
    expect(save_button(page)).to_have_text("Saved")
    assert MINE in path.read_text("utf-8")


def test_the_studio_does_not_take_its_own_save_for_a_change(
    open_studio: Open, studio_root: Path
) -> None:
    """The workflow is written, and then the positions are refused."""
    open_studio.requests_may_fail = True
    page = open_studio(studio_root, path=FLOW)
    edit(page)
    body = json.dumps({"error": {"message": "The layout is locked.", "fix": "Wait."}})
    page.route(
        "**/api/flows/weekly_brief/layout",
        lambda route: route.fulfill(status=400, content_type="application/json", body=body),
    )
    with page.expect_response(lambda r: r.url.endswith("/api/flows/weekly_brief") and r.ok):
        page.keyboard.press("Control+s")
    expect(page.get_by_text("The layout is locked.")).to_be_visible()
    assert MINE in flow_file(studio_root).read_text("utf-8")
    page.wait_for_timeout(1000)  # the news of the write arrives
    expect(page.get_by_text("The file changed on disk")).to_have_count(0)
    page.unroute("**/api/flows/weekly_brief/layout")
    expect(save_button(page)).to_be_enabled()
    page.keyboard.press("Control+s")
    expect(save_button(page)).to_have_text("Saved")


def test_a_step_moved_during_a_save_stays_where_it_was_put(
    open_studio: Open, studio_root: Path
) -> None:
    page = open_studio(studio_root, path=FLOW)
    edit(page)
    layout = Held(page, "**/api/flows/weekly_brief/layout")
    page.keyboard.press("Control+s")
    layout.wait(1)
    card = step(page, "Approve")
    card.focus()
    page.keyboard.press("Shift+ArrowDown")
    page.keyboard.press("Shift+ArrowDown")
    moved = card.bounding_box()
    layout.release()
    # Not saved yet, and it says so.
    expect(save_button(page)).to_have_text("Save")
    page.wait_for_timeout(1000)
    assert card.bounding_box() == moved
    page.keyboard.press("Control+s")
    expect(save_button(page)).to_have_text("Saved")
    assert card.bounding_box() == moved


PLACES = """() => {
  const card = document.querySelector('.react-flow__node[data-id="approve"]');
  window.places = new Set();
  const look = () => { window.places.add(card.style.transform); requestAnimationFrame(look); };
  look();
}"""
"""Every place where the step is drawn from now on, if only for one frame."""


def test_a_reload_from_before_the_save_does_not_move_a_step_back(
    open_studio: Open, studio_root: Path
) -> None:
    """The news of the written workflow makes the page read it before its positions are written."""
    page = open_studio(studio_root, path=FLOW)
    edit(page)
    step(page, "Approve").focus()
    page.keyboard.press("Shift+ArrowDown")
    layout = Held(page, "**/api/flows/weekly_brief/layout")
    old: list[tuple[Route, APIResponse]] = []
    first = iter([True])

    def hold(route: Route) -> None:
        if route.request.method == "GET" and next(first, False):
            old.append((route, route.fetch()))
        else:
            route.continue_()

    page.route("**/api/flows/weekly_brief", hold)
    page.keyboard.press("Control+s")
    layout.wait(1)
    for _ in range(100):
        if old:
            break
        page.wait_for_timeout(50)
    layout.release()
    expect(save_button(page)).to_have_text("Saved")
    page.evaluate(PLACES)
    route, answer = old[0]
    route.fulfill(response=answer)
    page.wait_for_timeout(500)
    assert len(page.evaluate("[...window.places]")) == 1


def test_text_that_means_nothing_yet_is_an_error(open_studio: Open, studio_root: Path) -> None:
    page = open_studio(studio_root, path=FLOW)
    step(page, "Brief writer").click()
    field = inspector(page).get_by_label("Input", exact=True)
    field.fill('{"notes": "$combine", "extra": "new"')
    checks = page.locator(".topbar-checks")
    expect(checks).to_have_text("1 error")
    expect(save_button(page)).to_have_text("Save")
    inspector(page).get_by_label("Task", exact=True).fill("Something")
    expect(save_button(page)).to_be_disabled()
    # Save and the count both lead to the field.
    page.keyboard.press("Control+s")
    expect(field).to_be_focused()
    inspector(page).get_by_label("Task", exact=True).focus()
    checks.click()
    expect(field).to_be_focused()
    assert "Something" not in flow_file(studio_root).read_text("utf-8")

    field.fill('{"notes": "$combine", "length": "$inputs.length"}')
    expect(checks).to_have_text("Checks passed")
    page.keyboard.press("Control+s")
    expect(save_button(page)).to_have_text("Saved")
    assert "Something" in flow_file(studio_root).read_text("utf-8")


PLAIN = """version: 1
name: plain
nodes:
  title:
    type: llm
    model: fast
    prompt: Choose the best one.
    input: %s
"""


@pytest.mark.parametrize(
    ("value", "shown"),
    [
        ("3 ideas for a title", "3 ideas for a title"),
        ("[draft] A title", '"[draft] A title"'),
        ("42", '"42"'),
        ("true", '"true"'),
        ("0123", "0123"),
        ("1234567890123456789", '"1234567890123456789"'),
        (" 7 ", '" 7 "'),
        ("", '""'),
    ],
)
def test_text_that_looks_like_json_stays_text(
    open_studio: Open, studio_root: Path, value: str, shown: str
) -> None:
    path = studio_root / "workflows" / "plain.flow.yaml"
    path.write_text(PLAIN % json.dumps(value), "utf-8")
    page = open_studio(studio_root, path="/?flow=plain")
    step(page, "Title").click()
    field = inspector(page).get_by_label("Input", exact=True)
    expect(field).to_have_value(shown)
    # Looking at a step is no mistake, and its other settings can be changed and saved.
    expect(page.locator(".topbar-checks")).to_have_text("Checks passed")
    inspector(page).get_by_label("Prompt", exact=True).fill("Choose the shortest one.")
    # Typing leaves it text too.
    field.press("Control+End")
    field.press_sequentially(" ")
    field.press("Backspace")
    page.keyboard.press("Control+s")
    expect(save_button(page)).to_have_text("Saved")
    saved = load_flow(path).model.nodes["title"]
    assert (saved.prompt, saved.input) == ("Choose the shortest one.", value)


def test_a_number_a_browser_would_round_is_refused(open_studio: Open, studio_root: Path) -> None:
    page = open_studio(studio_root, path=FLOW)
    step(page, "Brief writer").click()
    field = inspector(page).get_by_label("Input", exact=True)
    field.fill('{"notes": 1234567890123456789}')
    expect(inspector(page)).to_contain_text("This whole number is too large to keep exact.")
    expect(page.locator(".topbar-checks")).to_have_text("1 error")


def test_backspace_only_removes_a_step_from_the_canvas(
    open_studio: Open, studio_root: Path
) -> None:
    page = open_studio(studio_root, path=FLOW)
    page.get_by_role("button", name="Show run details").click()
    step(page, "Approve").click()
    page.locator(".drawer-head h2").click()  # words: nothing there takes the focus
    page.keyboard.press("Backspace")
    page.wait_for_timeout(200)
    expect(step(page, "Approve")).to_be_visible()


def test_a_failed_check_is_not_checking_for_good(open_studio: Open, studio_root: Path) -> None:
    open_studio.requests_may_fail = True
    page = open_studio(studio_root, path=FLOW)
    page.route("**/api/check/flow", lambda route: route.abort())
    step(page, "Approve").click()
    message(page).fill(MINE)
    checks = page.locator(".topbar-checks")
    expect(checks).to_have_text("Not checked")
    page.unroute("**/api/check/flow")
    expect(checks).to_have_text("Checks passed", timeout=10_000)  # asked again by itself
