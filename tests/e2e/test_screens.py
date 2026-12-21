"""Saves the key screens to .texo/screens/ for review: light and dark, 1440 and 1024 px."""

from __future__ import annotations

from pathlib import Path

import pytest
from playwright.sync_api import Page, expect

from tests.e2e.conftest import SCREENS, Open, PacedProvider
from texoflow.cli.scaffold import init_project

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


def shoot(page: Page, name: str, scheme: str, *, both: bool = True, full: bool = False) -> None:
    SCREENS.mkdir(parents=True, exist_ok=True)
    for width, height in SIZES if both else SIZES[:1]:
        page.set_viewport_size({"width": width, "height": height})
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
    expect(page.get_by_role("heading", name="No workflows yet")).to_be_visible()
    shoot(page, "01-empty", scheme)


def test_workflow(open_studio: Open, studio_root: Path, scheme: str) -> None:
    page = open_studio(studio_root, path="/?flow=weekly_brief", scheme=scheme)
    expect(page.get_by_role("button", name="Checks passed")).to_be_visible()
    shoot(page, "02-canvas", scheme)
    page.get_by_label("Library").get_by_role("button", name="Brief writer").click()
    shoot(page, "03-agent", scheme, both=False)
    page.get_by_role("tab", name="Steps").click()
    page.get_by_role("group", name="Plan").click()
    shoot(page, "04-step", scheme, both=False)
    page.get_by_label("Outline").check(force=True)
    shoot(page, "05-outline", scheme)


def test_run(open_studio: Open, studio_root: Path, scheme: str) -> None:
    provider = PacedProvider(ANSWERS)
    provider.hold_at = 3
    page = open_studio(studio_root, provider, path="/?flow=weekly_brief", scheme=scheme)
    start_run(page)
    expect(page.get_by_role("group", name="Brief writer, Agent, running")).to_be_visible()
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
    page.get_by_role("button", name="2 errors").click()
    expect(page.get_by_role("button", name="Show Brief writr")).to_be_visible()
    shoot(page, "13-problem-list", scheme, both=False)
    file.write_text(text.replace("nodes:", "nodes: [", 1), encoding="utf-8")
    expect(page.get_by_role("heading", name="cannot be shown")).to_be_visible()
    shoot(page, "11-unreadable", scheme, both=False)


def test_styleguide(open_studio: Open, studio_root: Path) -> None:
    page = open_studio(studio_root, path="/styleguide")
    shoot(page, "12-styleguide", "both", both=False, full=True)
