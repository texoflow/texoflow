"""A11Y-2: the canvas with the keyboard: go along threads, open, move, remove, and find help."""

from __future__ import annotations

import json
from pathlib import Path

from playwright.sync_api import expect

from tests.e2e.conftest import Open, step

FLOW = "/?flow=weekly_brief"


def test_arrows_follow_the_threads(open_studio: Open, studio_root: Path) -> None:
    page = open_studio(studio_root, path=FLOW)
    step(page, "Plan").focus()
    page.keyboard.press("ArrowRight")
    first = page.evaluate("document.activeElement.dataset.id")
    assert first in {"market", "customers"}
    # The two researchers run side by side: up and down go between them.
    page.keyboard.press("ArrowDown" if first == "market" else "ArrowUp")
    assert page.evaluate("document.activeElement.dataset.id") == (
        "customers" if first == "market" else "market"
    )
    page.keyboard.press("ArrowRight")
    expect(step(page, "Combine")).to_be_focused()
    page.keyboard.press("ArrowRight")
    page.keyboard.press("ArrowRight")
    expect(step(page, "Approve")).to_be_focused()
    page.keyboard.press("ArrowRight")  # nothing after it: stay
    expect(step(page, "Approve")).to_be_focused()
    page.keyboard.press("ArrowLeft")
    expect(step(page, "Brief writer")).to_be_focused()
    expect(step(page, "Brief writer")).to_be_in_viewport(ratio=0.99)
    # Going around changes nothing.
    expect(page.get_by_role("button", name="Saved")).to_be_visible()


def test_enter_opens_the_settings_and_escape_goes_back(
    open_studio: Open, studio_root: Path
) -> None:
    page = open_studio(studio_root, path=FLOW)
    step(page, "Combine").focus()
    page.keyboard.press("Enter")
    inspector = page.get_by_role("complementary", name="Inspector")
    expect(inspector.get_by_role("heading", name="Step", exact=True)).to_be_focused()
    expect(inspector).to_contain_text("Combine")
    # Delete means nothing in the panel: it must not remove the step behind it.
    page.keyboard.press("Delete")
    expect(step(page, "Combine")).to_be_visible()
    page.keyboard.press("Escape")
    expect(step(page, "Combine")).to_be_focused()


def test_shift_and_an_arrow_move_a_step(open_studio: Open, studio_root: Path) -> None:
    page = open_studio(studio_root, path=FLOW)
    card = step(page, "Approve")
    before = card.bounding_box()
    card.focus()
    page.keyboard.press("Shift+ArrowDown")
    page.keyboard.press("Shift+ArrowDown")
    expect(page.get_by_role("button", name="Save", exact=True)).to_be_enabled()
    after = card.bounding_box()
    assert before is not None
    assert after is not None
    assert after["y"] > before["y"]
    page.keyboard.press("Control+s")
    expect(page.get_by_role("button", name="Saved")).to_be_visible()
    layout = json.loads((studio_root / "workflows" / "weekly_brief.layout.json").read_text("utf-8"))
    assert "approve" in layout["positions"]


def test_a_clicked_step_is_removed_with_delete(open_studio: Open, studio_root: Path) -> None:
    page = open_studio(studio_root, path=FLOW)
    step(page, "Combine").click()
    page.keyboard.press("Delete")
    expect(step(page, "Combine")).to_have_count(0)


def test_the_shortcuts_are_listed(open_studio: Open, studio_root: Path) -> None:
    page = open_studio(studio_root, path=FLOW)
    step(page, "Plan").focus()
    page.keyboard.press("Control+/")
    help_panel = page.get_by_role("dialog", name="Keyboard shortcuts")
    expect(help_panel).to_contain_text("Go to the step after")
    page.keyboard.press("Escape")
    expect(help_panel).to_have_count(0)
    expect(step(page, "Plan")).to_be_focused()
    page.get_by_role("button", name="Keyboard shortcuts").click()
    expect(help_panel).to_be_visible()
    help_panel.get_by_role("button", name="Close").click()
    expect(help_panel).to_have_count(0)
