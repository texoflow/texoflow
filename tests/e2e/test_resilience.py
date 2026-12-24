"""The page copes with many tabs, late answers, odd names, broken files and its own faults."""

from __future__ import annotations

import json
from pathlib import Path

import pytest
from playwright.sync_api import Page, Route, expect

from tests.e2e.conftest import Open, PacedProvider, step
from tests.e2e.test_screens import shoot
from texoflow.cli.scaffold import init_project

FLOW = "/?flow=weekly_brief"
SHOW = """(hidden) => {
  Object.defineProperty(document, 'hidden', { configurable: true, get: () => hidden });
  document.dispatchEvent(new Event('visibilitychange'));
}"""


def test_a_seventh_tab_opens(open_studio: Open, studio_root: Path) -> None:
    """A browser allows six connections to one address; a tab out of sight gives its own back."""
    open_studio.requests_may_fail = True
    first = open_studio(studio_root, path=FLOW)
    tabs = [first]
    for _ in range(6):
        expect(step(tabs[-1], "Approve")).to_be_visible()
        # A headless browser calls every tab visible, so say what a real one would.
        tabs[-1].evaluate(SHOW, True)
        tab = first.context.new_page()
        tab.set_default_timeout(10_000)
        tab.goto(first.url)
        tabs.append(tab)
    expect(step(tabs[-1], "Approve")).to_be_visible()

    # The first one missed a change, and has it as soon as somebody looks.
    path = studio_root / "workflows" / "weekly_brief.flow.yaml"
    path.write_text(path.read_text("utf-8").replace("Send this", "Mail this"), "utf-8")
    expect(step(tabs[-1], "Approve")).to_contain_text("Mail this")
    expect(step(first, "Approve")).to_contain_text("Send this")
    first.evaluate(SHOW, False)
    expect(step(first, "Approve")).to_contain_text("Mail this")


def test_a_late_answer_does_not_replace_a_newer_one(open_studio: Open, studio_root: Path) -> None:
    page = open_studio(studio_root, path=FLOW)
    expect(step(page, "Approve")).to_contain_text("Send this")
    path = studio_root / "workflows" / "weekly_brief.flow.yaml"
    text = path.read_text("utf-8")
    late: list[tuple[Route, bytes]] = []
    first = iter([True])

    def hold(route: Route) -> None:
        # Decided before the fetch: other requests may come in while it waits for the answer.
        if next(first, False):
            late.append((route, route.fetch().body()))
        else:
            route.continue_()

    page.route("**/api/flows/weekly_brief", hold)
    path.write_text(text.replace("Send this", "Mail this"), "utf-8")
    page.wait_for_timeout(1000)
    assert len(late) == 1
    path.write_text(text.replace("Send this", "Print this"), "utf-8")
    expect(step(page, "Approve")).to_contain_text("Print this")
    route, body = late[0]
    route.fulfill(status=200, content_type="application/json", body=body)
    page.wait_for_timeout(300)
    expect(step(page, "Approve")).to_contain_text("Print this")


def test_a_broken_project_file_is_shown(open_studio: Open, studio_root: Path) -> None:
    open_studio.requests_may_fail = True  # nothing can be checked without the file
    page = open_studio(studio_root, path=FLOW)
    step(page, "Approve").click()
    page.get_by_label("Message", exact=True).fill("Mine")
    (studio_root / "texo.toml").write_text("[models\n", "utf-8")
    page.get_by_role("banner").get_by_role("button", name="error").click()
    problems = page.get_by_role("list", name="Problems")
    expect(problems.get_by_text("texo.toml").first).to_be_visible()


def test_a_broken_project_file_is_shown_without_a_workflow(
    open_studio: Open, tmp_path: Path
) -> None:
    root = tmp_path / "corner-shop"
    init_project(root, None)
    (root / "texo.toml").write_text("[models\n", "utf-8")
    page = open_studio(root)
    expect(page.get_by_role("heading", name="No workflows yet")).to_be_visible()
    expect(page.locator(".welcome .notice")).to_contain_text("texo.toml")


def test_the_picker_marks_a_broken_workflow(open_studio: Open, studio_root: Path) -> None:
    (studio_root / "workflows" / "odd.flow.yaml").write_text("version: 1\nnodes: [\n", "utf-8")
    page = open_studio(studio_root, path=FLOW)
    options = page.get_by_label("Workflow", exact=True).locator("option")
    expect(options.filter(has_text="Odd")).to_have_text("Odd (has a problem)")
    expect(options.filter(has_text="Weekly brief")).to_have_text("Weekly brief")


ODD = """version: 1
name: odd
inputs:
  toString: {type: string}
nodes:
  constructor: {type: input}
  valueOf: {type: transform, template: hi}
edges: [[constructor, valueOf]]
"""


def test_names_that_javascript_uses_too(open_studio: Open, studio_root: Path) -> None:
    (studio_root / "workflows" / "odd.flow.yaml").write_text(ODD, "utf-8")
    page = open_studio(studio_root, PacedProvider(), path="/?flow=odd")
    expect(step(page, "Constructor")).to_be_visible()
    for node in page.locator(".react-flow__node").all():
        assert "NaN" not in (node.get_attribute("style") or "")
    page.get_by_role("banner").get_by_role("button", name="Run").click()
    inputs = page.get_by_role("region", name="Inputs")
    expect(inputs.locator(".field-error")).to_have_count(0)
    inputs.locator("textarea").fill("x")
    inputs.get_by_role("button", name="Run").click()
    expect(page.get_by_text("Run finished", exact=True)).to_be_visible()


def damaged_run(page: Page, status: object, working: object) -> None:
    """The run history says something this page does not know."""
    run = {
        "run_id": "ab" * 8,
        "flow": "weekly_brief",
        "status": "paused",
        "cost_usd": 0,
        "started": 1,
        "updated": 2,
    }
    more = {"inputs": {}, "outputs": {}, "error": None, "active": False, "pending": []}
    node = {"node_id": "plan", "status": status, "output": 1, "cost_usd": 0, "duration_s": 0}
    nodes = {"plan": {**node, "error": None, "meta": {}}}
    page.route("**/api/flows/weekly_brief/runs", lambda r: r.fulfill(json=[run]))
    page.route(
        "**/api/runs/*",
        lambda r: r.fulfill(json={**run, **more, "working": working, "nodes": nodes}),
    )


def test_an_unknown_state_is_shown_as_it_is(open_studio: Open, studio_root: Path) -> None:
    page = open_studio(studio_root, path="/?flow=support_triage")
    damaged_run(page, "odd", [])
    page.goto(page.url.replace("support_triage", "weekly_brief"))
    expect(step(page, "Plan, Model call, odd")).to_be_visible()


def test_a_part_that_fails_leaves_the_rest(open_studio: Open, studio_root: Path) -> None:
    page = open_studio(studio_root, path="/?flow=support_triage")
    damaged_run(page, "completed", None)
    page.goto(page.url.replace("support_triage", "weekly_brief"))
    broken = page.get_by_text("The canvas could not be shown.")
    expect(broken).to_be_visible()
    expect(page.get_by_role("complementary", name="Library")).to_be_visible()
    expect(page.locator(".topbar-save")).to_be_visible()
    assert open_studio.problems  # the browser logs the fault
    open_studio.problems.clear()


@pytest.mark.parametrize("scheme", ["light", "dark"])
def test_a_page_that_fails_says_so(open_studio: Open, studio_root: Path, scheme: str) -> None:
    page = open_studio(studio_root, path="/?flow=support_triage", scheme=scheme)
    entry = {"description": "", "steps": 0, "problem": None}
    flows = json.dumps([{"name": "support_triage", **entry}, {"name": None, **entry}])
    page.route("**/api/flows", lambda r: r.fulfill(body=flows, content_type="application/json"))
    page.reload()
    expect(page.get_by_role("heading", name="could not show this page")).to_be_visible()
    shoot(page, "33-broken-page", scheme, both=False)
    page.unroute("**/api/flows")
    page.get_by_role("button", name="Reload").click()
    expect(step(page, "Classify")).to_be_visible()
    open_studio.problems.clear()
