"""axe-core on every kind of screen, in both themes (WCAG 2.2 A and AA rules)."""

from __future__ import annotations

import re
from pathlib import Path
from typing import Any

import pytest
from playwright.sync_api import Page, expect

from tests.e2e.conftest import Open, PacedProvider, step
from tests.e2e.test_screens import ANSWERS, start_run
from texoflow.cli.scaffold import add_template, init_project

AXE = Path(__file__).parents[2] / "frontend" / "node_modules" / "axe-core" / "axe.min.js"
RULES = ["wcag2a", "wcag2aa", "wcag21a", "wcag21aa", "wcag22aa", "best-practice"]


def checked(page: Page) -> None:
    """Wait until the workflow was checked: then Run changes its colours, and they fade in."""
    expect(page.locator(".topbar-run")).to_be_enabled()


@pytest.fixture(params=["light", "dark"])
def scheme(request: pytest.FixtureRequest) -> str:
    return str(request.param)


def check(page: Page) -> None:
    # A colour halfway through its change is not the colour people read.
    page.evaluate(
        "() => Promise.allSettled(document.getAnimations()"
        ".filter(a => a.effect.getComputedTiming().endTime !== Infinity).map(a => a.finished))"
    )
    # evaluate() is not subject to the page's CSP, so the policy stays as users have it.
    page.evaluate(AXE.read_text(encoding="utf-8"))
    result: dict[str, Any] = page.evaluate(
        "tags => axe.run({runOnly: {type: 'tag', values: tags}})", RULES
    )
    found = [
        f"{v['id']}: {v['help']}: {n['target']} {n['any'][0]['message'] if n['any'] else ''}"
        for v in result["violations"]
        for n in v["nodes"]
    ]
    assert result["passes"], "axe checked nothing"
    assert found == []


def test_empty_project(open_studio: Open, tmp_path: Path, scheme: str) -> None:
    init_project(tmp_path / "shop", None)
    page = open_studio(tmp_path / "shop", scheme=scheme)
    expect(page.get_by_role("heading", name="No workflows yet")).to_be_visible()
    check(page)


def test_canvas_and_outline(open_studio: Open, studio_root: Path, scheme: str) -> None:
    page = open_studio(studio_root, path="/?flow=weekly_brief", scheme=scheme)
    checked(page)
    step(page, "Plan").click()
    check(page)
    page.get_by_role("tab", name="Steps").click()
    page.get_by_role("radio", name="Outline").check()
    check(page)
    page.get_by_role("tab", name="Templates").click()
    expect(page.get_by_role("button", name="Hide inspector")).to_have_count(0)
    check(page)


def test_outline_editor(open_studio: Open, studio_root: Path, scheme: str) -> None:
    add_template(studio_root, "review_loop")
    page = open_studio(studio_root, path="/?flow=review_loop", scheme=scheme)
    page.get_by_role("radio", name="Outline").check()
    page.get_by_role("button", name="Draft critic Agent").click()
    page.get_by_role("button", name="Add step to Review").click()
    check(page)
    page.goto(page.url.replace("review_loop", "support_triage"))
    page.get_by_role("radio", name="Outline").check()
    page.get_by_role("button", name="Route Router").click()
    check(page)


def test_wizard_and_new_workflow(open_studio: Open, studio_root: Path, scheme: str) -> None:
    page = open_studio(studio_root, path="/?flow=weekly_brief", scheme=scheme)
    checked(page)
    page.get_by_role("banner").get_by_role("button", name="New workflow").click()
    check(page)
    page.get_by_role("main").get_by_role("button", name="Help me choose").last.click()
    page.get_by_role("button", name="Recommend a template").click()
    expect(page.get_by_text("Choose one.")).to_have_count(3)
    check(page)
    for answer in ("Look at one thing", "Internal to my team", "A few cents"):
        page.get_by_role("radio", name=answer).check()
    page.get_by_role("button", name="Recommend a template").click()
    expect(page.get_by_role("heading", name="Parallel specialists")).to_be_visible()
    check(page)


def test_agent_forms_and_shortcuts(open_studio: Open, studio_root: Path, scheme: str) -> None:
    page = open_studio(studio_root, path="/?flow=weekly_brief", scheme=scheme)
    checked(page)
    page.get_by_role("button", name="New agent").click()
    check(page)
    page.get_by_label("Library").get_by_role("button", name=re.compile("^Brief writer")).click()
    check(page)
    page.get_by_role("button", name="Keyboard shortcuts").click()
    check(page)


def test_narrow_window(open_studio: Open, studio_root: Path, scheme: str) -> None:
    page = open_studio(studio_root, path="/?flow=weekly_brief", scheme=scheme)
    checked(page)
    page.set_viewport_size({"width": 720, "height": 450})
    check(page)
    page.get_by_role("button", name="Show library").click()
    check(page)


def test_errors(open_studio: Open, studio_root: Path, scheme: str) -> None:
    file = studio_root / "workflows" / "weekly_brief.flow.yaml"
    text = file.read_text(encoding="utf-8")
    file.write_text(text.replace("model: smart", "model: smrt", 1), encoding="utf-8")
    page = open_studio(studio_root, path="/?flow=weekly_brief", scheme=scheme)
    expect(page.get_by_role("button", name="1 error")).to_be_visible()
    check(page)


def test_run(open_studio: Open, studio_root: Path, scheme: str) -> None:
    page = open_studio(
        studio_root, PacedProvider(ANSWERS), path="/?flow=weekly_brief", scheme=scheme
    )
    start_run(page)
    approve = page.get_by_role("button", name="Approve", exact=True)
    expect(approve).to_be_enabled()
    check(page)
    approve.click()
    expect(page.get_by_text("Run finished", exact=True)).to_be_visible()
    check(page)


def test_styleguide(open_studio: Open, studio_root: Path) -> None:
    check(open_studio(studio_root, path="/styleguide"))
