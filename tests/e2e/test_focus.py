"""Somebody without a mouse is never sent back to the top of the page by a button."""

from __future__ import annotations

from pathlib import Path
from typing import Any

import pytest
from playwright.sync_api import Locator, Page, expect

from tests.e2e.conftest import Open, PacedProvider
from tests.e2e.test_screens import ANSWERS, shoot, start_run
from texoflow.providers.base import ChatResponse


def expect_focus(page: Page) -> None:
    """Something has the focus, and keeps it."""
    page.wait_for_timeout(300)
    assert page.evaluate("document.activeElement !== document.body")


def press_when_ready(button: Locator) -> None:
    """A button can show a moment before the last request has ended; until then it ignores keys."""
    expect(button).to_be_enabled()
    button.press("Enter")


def test_from_run_to_the_end_with_the_keyboard(open_studio: Open, studio_root: Path) -> None:
    page = open_studio(studio_root, PacedProvider(ANSWERS), path="/?flow=weekly_brief")
    page.get_by_role("banner").get_by_role("button", name="Run").press("Enter")
    drawer = page.get_by_role("region", name="Run", exact=True)
    page.get_by_label("Topic").fill("Bees")
    run = drawer.get_by_role("button", name="Run", exact=True)
    run.press("Enter")
    expect(run).to_be_focused()  # it cannot be used now, but it is still where the person is
    run.press("Enter")
    approve = drawer.get_by_role("button", name="Approve", exact=True)
    expect(approve).to_be_visible()
    expect(run).to_be_focused()
    press_when_ready(approve)
    expect(drawer).to_contain_text("Run finished")
    expect(drawer.get_by_role("heading", name="Run", exact=True)).to_be_focused()


def test_continue_hands_the_focus_on(open_studio: Open, studio_root: Path) -> None:
    provider = PacedProvider(ANSWERS[:3])
    page = open_studio(studio_root, provider, path="/?flow=weekly_brief")
    start_run(page)
    drawer = page.get_by_role("region", name="Run", exact=True)
    expect(drawer).to_contain_text("Run failed")
    provider._queue = list(ANSWERS[3:])
    press_when_ready(drawer.get_by_role("button", name="Continue"))
    expect(drawer.get_by_role("button", name="Approve", exact=True)).to_be_visible()
    expect(drawer.get_by_role("heading", name="Run", exact=True)).to_be_focused()


def test_cancel_goes_back_to_where_it_began(open_studio: Open, studio_root: Path) -> None:
    page = open_studio(studio_root, path="/?flow=weekly_brief")
    new = page.get_by_role("banner").get_by_role("button", name="New workflow")
    new.press("Enter")
    page.get_by_role("button", name="Cancel").press("Enter")
    expect(new).to_be_focused()

    page.get_by_role("button", name="New agent").press("Enter")
    form = page.get_by_role("form", name="New agent")
    form.get_by_role("button", name="Cancel").press("Enter")
    expect(form).to_be_hidden()
    expect(
        page.get_by_role("complementary", name="Inspector").get_by_role("heading", level=2)
    ).to_be_focused()


def test_a_template_that_was_added(open_studio: Open, studio_root: Path) -> None:
    page = open_studio(studio_root, path="/?flow=weekly_brief")
    page.get_by_role("tab", name="Templates").click()
    add = page.get_by_role("button", name="Add Parallel contract review")
    add.press("Enter")
    expect(add).to_be_hidden()
    expect_focus(page)


@pytest.mark.parametrize("scheme", ["light", "dark"])
def test_an_answer_that_was_cut_off_is_said(
    open_studio: Open, studio_root: Path, scheme: Any
) -> None:
    half = ChatResponse(text="Dear reader, this week", stop_reason="length")
    page = open_studio(
        studio_root,
        PacedProvider([*ANSWERS[:3], half]),
        path="/?flow=weekly_brief",
        scheme=scheme,
    )
    start_run(page)
    drawer = page.get_by_role("region", name="Run", exact=True)
    drawer.get_by_role("button", name="Approve", exact=True).click()
    expect(drawer).to_contain_text("Run finished")
    said = drawer.get_by_role("status").filter(has_text="With a warning at 1 step.")
    expect(said).to_be_attached()
    writer = drawer.get_by_role("button", name="Brief writer")
    expect(writer).to_contain_text("Warning")
    writer.click()
    result = drawer.get_by_role("region", name="Result")
    expect(result).to_contain_text("was cut off at the model's length limit")
    expect(result).to_contain_text("Dear reader, this week")
    shoot(page, "40-run-warning", scheme)
