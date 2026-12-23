"""Saves the key screens to .texo/screens/ for review: light and dark, 1440 and 1024 px."""

from __future__ import annotations

import re
from pathlib import Path

import pytest
from playwright.sync_api import Page, expect

from tests.e2e.conftest import SCREENS, Open, PacedProvider, join, step
from texoflow.cli.scaffold import add_template, init_project

ANSWERS = [
    "1. How large is the market?\n2. What do people pay?\n3. What stops them from buying?",
    "Repair kits sold 14% more than last year. A basic kit costs 18 to 25 euros.",
    "Customers ask for spare needles, clearer instructions and a smaller case.",
    "Stock the small repair kit this spring.\n\nSales of repair kits grew 14% last year and most "
    "sell for 18 to 25 euros. Customers want three things: spare needles, clearer instructions "
    "and a smaller case. A 20 euro kit with all three would be the first in the shop.",
]
SIZES = [(1440, 900), (1024, 768)]


@pytest.fixture(params=["light", "dark"])
def scheme(request: pytest.FixtureRequest) -> str:
    return str(request.param)


def shoot(
    page: Page,
    name: str,
    scheme: str,
    *,
    both: bool = True,
    full: bool = False,
    inspector: bool = False,
    focus: str = "",
) -> None:
    """``inspector``: the state is in the inspector, which a narrow window opens on request.

    ``focus``: the heading to scroll to.
    """
    SCREENS.mkdir(parents=True, exist_ok=True)
    for width, height in SIZES if both else SIZES[:1]:
        page.set_viewport_size({"width": width, "height": height})
        if inspector and width < 1200:  # the narrow layout has closed it by itself
            page.get_by_role("button", name="Show inspector").click()
        if focus:
            page.get_by_role("heading", name=focus).scroll_into_view_if_needed()
        page.mouse.move(0, 0)
        page.wait_for_timeout(100)
        page.screenshot(path=SCREENS / f"{name}-{scheme}-{width}.png", full_page=full)
    page.set_viewport_size({"width": 1440, "height": 900})


def start_run(page: Page) -> None:
    page.get_by_role("banner").get_by_role("button", name="Run").click()
    page.get_by_label("Topic").fill("Clothes repair kits")
    page.get_by_role("region", name="Inputs").get_by_role("button", name="Run").click()


def test_no_workflows(open_studio: Open, tmp_path: Path, scheme: str) -> None:
    root = tmp_path / "corner-shop"
    init_project(root, None)
    page = open_studio(root, scheme=scheme)
    # In sight, not only on the page: a long page once grew past the top of the window.
    expect(page.get_by_role("heading", name="No workflows yet")).to_be_in_viewport(ratio=1)
    shoot(page, "01-empty", scheme)


def test_workflow(open_studio: Open, studio_root: Path, scheme: str) -> None:
    page = open_studio(studio_root, path="/?flow=weekly_brief", scheme=scheme)
    expect(page.get_by_role("button", name="Checks passed")).to_be_visible()
    shoot(page, "02-canvas", scheme)
    page.get_by_label("Library").get_by_role("button", name=re.compile("^Brief writer")).click()
    shoot(page, "03-agent", scheme, both=False)
    page.get_by_role("tab", name="Steps").click()
    step(page, "Plan").click()
    shoot(page, "04-step", scheme, both=False)
    page.get_by_label("Outline").check(force=True)
    shoot(page, "05-outline", scheme)


def test_run(open_studio: Open, studio_root: Path, scheme: str) -> None:
    provider = PacedProvider(ANSWERS)
    provider.hold_at = 3
    page = open_studio(studio_root, provider, path="/?flow=weekly_brief", scheme=scheme)
    start_run(page)
    expect(step(page, "Brief writer, Agent, running")).to_be_visible()
    shoot(page, "06-running", scheme)


def test_approval_and_result(open_studio: Open, studio_root: Path, scheme: str) -> None:
    page = open_studio(
        studio_root, PacedProvider(ANSWERS), path="/?flow=weekly_brief", scheme=scheme
    )
    start_run(page)
    expect(page.get_by_role("button", name="Approve", exact=True)).to_be_enabled()
    # Every thread stays drawn while run events redraw the steps.
    expect(page.locator("path.thread")).to_have_count(6)
    shoot(page, "07-approval", scheme)
    page.get_by_role("button", name="Approve", exact=True).click()
    expect(page.get_by_text("Run finished", exact=True)).to_be_visible()
    shoot(page, "08-finished", scheme, both=False)


def test_failed_run(open_studio: Open, studio_root: Path, scheme: str) -> None:
    page = open_studio(
        studio_root, PacedProvider(ANSWERS[:3]), path="/?flow=weekly_brief", scheme=scheme
    )
    start_run(page)
    expect(page.get_by_text("Run failed", exact=True)).to_be_visible()
    shoot(page, "09-failed", scheme, both=False)


def test_problems(open_studio: Open, studio_root: Path, scheme: str) -> None:
    file = studio_root / "workflows" / "weekly_brief.flow.yaml"
    text = file.read_text(encoding="utf-8").replace("agent: brief_writer", "agent: brief_writr")
    file.write_text(text.replace("model: smart", "model: smrt", 1), encoding="utf-8")
    page = open_studio(studio_root, path="/?flow=weekly_brief", scheme=scheme)
    expect(page.get_by_role("button", name="2 errors")).to_be_visible()
    shoot(page, "10-problems", scheme)
    page.set_viewport_size({"width": 1024, "height": 768})  # far away, a card leaves things out
    expect(page.get_by_text("This agent is not in the library.")).to_be_visible()
    page.set_viewport_size({"width": 1440, "height": 900})
    page.get_by_role("button", name="2 errors").click()
    expect(page.get_by_role("button", name="Show Brief writr")).to_be_visible()
    shoot(page, "13-problem-list", scheme, both=False)
    file.write_text(text.replace("nodes:", "nodes: [", 1), encoding="utf-8")
    expect(page.get_by_role("heading", name="cannot be shown")).to_be_visible()
    shoot(page, "11-unreadable", scheme, both=False)


DRAFT = (
    '{"name": "Price watcher", "description": "Notes price changes on a list of products.", '
    '"task": "Compare today\'s prices with last week\'s and list each change.", '
    '"instructions": "", "tools": [], "color": "weld"}'
)


def test_agent_forms(open_studio: Open, studio_root: Path, scheme: str) -> None:
    provider = PacedProvider([DRAFT, "Slow delivery, missing parts and rude support."])
    page = open_studio(studio_root, provider, path="/?flow=weekly_brief", scheme=scheme)
    library = page.get_by_label("Library")
    library.get_by_role("button", name="New agent").click()
    form = page.get_by_role("form", name="New agent")
    form.get_by_label("What should the agent do?").fill("Watch the prices of our products.")
    form.get_by_role("button", name="Draft", exact=True).click()
    expect(form.get_by_label("Name", exact=True)).to_have_value("Price watcher")
    shoot(page, "14-new-agent", scheme, both=False)
    form.get_by_role("button", name="Cancel").click()

    library.get_by_role("button", name=re.compile("^Brief writer")).click()
    page.get_by_role("button", name="Edit agent").click()
    edit = page.get_by_role("form", name="Edit Brief writer")
    edit.get_by_label("Task", exact=True).fill("Write the brief in five lines.")
    edit.get_by_role("button", name="Save agent").click()
    expect(edit.get_by_role("alert")).to_be_visible()
    shoot(page, "15-agent-shared", scheme, both=False)
    edit.get_by_role("button", name="Keep editing").click()
    edit.get_by_role("button", name="Cancel").click()

    library.get_by_role("button", name=re.compile("^Customer researcher")).click()
    trial = page.get_by_role("region", name="Try it")
    trial.get_by_label("Test input").fill("Reviews of the corner shop")
    trial.get_by_role("button", name="Try it").click()
    expect(trial.get_by_role("heading", name="Answer")).to_be_visible()
    shoot(page, "16-try", scheme, both=False, focus="Answer")


def test_editing(open_studio: Open, studio_root: Path, scheme: str) -> None:
    page = open_studio(studio_root, path="/?flow=weekly_brief", scheme=scheme)
    page.get_by_label("Library").get_by_role(
        "button", name="Add Brief writer to the workflow"
    ).click()
    expect(page.get_by_role("button", name="Save", exact=True)).to_be_enabled()
    shoot(page, "17-editing", scheme, both=False)
    join(page, "approve", "write")
    # Two steps have this title: the name in the file says which one was refused.
    refusal = "Could not join Approve and Brief writer (write)."
    expect(page.get_by_role("alert").filter(has_text=refusal)).to_be_visible()
    shoot(page, "18-refused", scheme, both=False)
    path = studio_root / "workflows" / "weekly_brief.flow.yaml"
    path.write_text(path.read_text("utf-8").replace("Send this", "Mail this"), "utf-8")
    expect(page.get_by_text("The file changed on disk while you were editing.")).to_be_visible()
    shoot(page, "19-outdated", scheme, inspector=True)


def test_new_workflow(open_studio: Open, studio_root: Path, scheme: str) -> None:
    page = open_studio(studio_root, path="/?flow=weekly_brief", scheme=scheme)
    page.get_by_role("banner").get_by_role("button", name="New workflow").click()
    page.get_by_label("Workflow name").fill("fact_check")
    shoot(page, "20-new-workflow", scheme, both=False)
    page.get_by_role("button", name="Create workflow").click()
    expect(step(page, "Start")).to_be_visible()
    page.get_by_role("tab", name="Steps").click()
    shoot(page, "21-blank", scheme, both=False)


def test_outline_editor(open_studio: Open, studio_root: Path, scheme: str) -> None:
    add_template(studio_root, "review_loop")
    page = open_studio(studio_root, path="/?flow=review_loop", scheme=scheme)
    step(page, "Review").click()
    shoot(page, "22-loop-inspector", scheme, inspector=True)
    page.get_by_role("radio", name="Outline").check(force=True)
    page.get_by_role("button", name="Draft critic Agent").click()
    shoot(page, "23-outline-step", scheme)
    page.get_by_role("button", name="Draft critic Agent").click()
    page.get_by_role("button", name="Add step to Review").click()
    shoot(page, "24-outline-add", scheme, both=False)
    page.goto(page.url.replace("review_loop", "support_triage"))
    page.get_by_role("radio", name="Outline").check(force=True)
    page.get_by_role("button", name="Route Router").click()
    shoot(page, "25-outline-router", scheme, both=False)


def test_wizard(open_studio: Open, studio_root: Path, scheme: str) -> None:
    page = open_studio(studio_root, path="/?flow=weekly_brief", scheme=scheme)
    page.get_by_role("tab", name="Templates").click()
    page.get_by_label("Library").get_by_role("button", name="Help me choose").click()
    expect(page.get_by_role("button", name="Recommend a template")).to_be_enabled()
    page.get_by_role("radio", name="Answer questions from my files").check()
    page.get_by_role("radio", name="Personal or confidential").check()
    page.get_by_role("button", name="Recommend a template").click()
    shoot(page, "26-wizard", scheme)
    page.get_by_role("radio", name="Nothing: run").check()
    page.get_by_role("button", name="Recommend a template").click()
    expect(page.get_by_role("heading", name="Single agent with a tool")).to_be_visible()
    shoot(page, "27-advice", scheme)


def test_templates(open_studio: Open, studio_root: Path, scheme: str) -> None:
    add_template(studio_root, "contract_review")
    page = open_studio(studio_root, path="/?flow=contract_review", scheme=scheme)
    expect(page.get_by_role("button", name="Checks passed")).to_be_visible()
    shoot(page, "28-template", scheme, both=False)


def test_keyboard_help_and_zoom(open_studio: Open, studio_root: Path, scheme: str) -> None:
    page = open_studio(studio_root, path="/?flow=weekly_brief", scheme=scheme)
    step(page, "Plan").focus()
    page.keyboard.press("ArrowRight")
    shoot(page, "29-canvas-focus", scheme, both=False)
    page.keyboard.press("Control+/")
    shoot(page, "30-shortcuts", scheme, both=False)
    page.keyboard.press("Escape")
    # 200% zoom on a 1440 x 900 window.
    page.set_viewport_size({"width": 720, "height": 450})
    page.screenshot(path=SCREENS / f"31-zoom-canvas-{scheme}-720.png")
    page.get_by_role("radio", name="Outline").check(force=True)
    page.get_by_role("button", name="Plan Model call").click()
    page.screenshot(path=SCREENS / f"32-zoom-outline-{scheme}-720.png")


def picture(page: Page, name: str) -> None:
    """A picture for guide/images. Small window, double resolution: GitHub shows 840 px.

    After a visible change to the Studio, copy .texo/screens/guide/*.png to guide/images/.
    """
    folder = SCREENS / "guide"
    folder.mkdir(parents=True, exist_ok=True)
    page.set_viewport_size({"width": 1024, "height": 768})
    show_all = page.get_by_role("button", name="Show the whole workflow")
    if show_all.is_visible():
        show_all.click()
    page.mouse.move(0, 0)
    page.wait_for_timeout(400)
    page.screenshot(path=folder / f"{name}.png")


def test_guide_approval(open_studio: Open, studio_root: Path) -> None:
    page = open_studio(studio_root, PacedProvider(ANSWERS), path="/?flow=weekly_brief", scale=2)
    start_run(page)
    expect(page.get_by_role("button", name="Approve", exact=True)).to_be_enabled()
    picture(page, "approval-light")


def test_guide_running(open_studio: Open, studio_root: Path) -> None:
    provider = PacedProvider(ANSWERS)
    provider.hold_at = 3
    page = open_studio(studio_root, provider, path="/?flow=weekly_brief", scheme="dark", scale=2)
    start_run(page)
    expect(step(page, "Brief writer, Agent, running")).to_be_visible()
    picture(page, "running-dark")


def test_guide_editing(open_studio: Open, studio_root: Path) -> None:
    provider = PacedProvider([DRAFT])
    page = open_studio(studio_root, provider, path="/?flow=weekly_brief", scale=2)
    page.get_by_role("radio", name="Outline").check(force=True)
    picture(page, "outline-light")
    page.get_by_role("radio", name="Canvas").check(force=True)
    page.get_by_role("button", name="Show library").click()
    page.get_by_role("button", name="New agent").click()
    form = page.get_by_role("form", name="New agent")
    form.get_by_label("What should the agent do?").fill("Watch the prices of our products.")
    form.get_by_role("button", name="Draft", exact=True).click()
    expect(form.get_by_label("Name", exact=True)).to_have_value("Price watcher")
    page.get_by_role("button", name="Hide library").click()
    picture(page, "new-agent-light")
    form.get_by_role("button", name="Cancel").click()
    step(page, "Plan").click()
    picture(page, "step-light")


def test_styleguide(open_studio: Open, studio_root: Path) -> None:
    page = open_studio(studio_root, path="/styleguide")
    shoot(page, "12-styleguide", "both", both=False, full=True)
