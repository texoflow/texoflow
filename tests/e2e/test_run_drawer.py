"""The run drawer (PLAN E-7): the saffron thread travels, and stands still for reduced motion."""

from __future__ import annotations

from pathlib import Path
from typing import Any

import pytest
from playwright.sync_api import expect

from tests.e2e.conftest import Open, PacedProvider, step
from tests.e2e.test_screens import ANSWERS, start_run


@pytest.mark.parametrize(
    ("motion", "names"),
    [("no-preference", ["thread-travel", "orbit", "rise"]), ("reduce", ["none"] * 3)],
)
def test_the_live_thread_follows_the_motion_setting(
    open_studio: Open, studio_root: Path, motion: Any, names: list[str]
) -> None:
    provider = PacedProvider(ANSWERS)
    provider.hold_at = 1  # the market researcher keeps working until the test ends
    page = open_studio(studio_root, provider, path="/?flow=weekly_brief")
    page.emulate_media(reduced_motion=motion)
    start_run(page)
    working = step(page, "Market researcher, Agent, running")
    expect(working).to_be_visible()
    # The thread goes on around the agent's tile, and its icon does the agent's work.
    moving = [
        page.locator(".thread-travel").first,
        working.locator(".orbit-thread"),
        working.locator(".move-rise"),
    ]
    for part, name in zip(moving, names, strict=True):
        expect(part).to_be_attached()
        assert part.evaluate("part => getComputedStyle(part).animationName") == name


def test_a_failed_run_leads_to_the_step_that_failed(open_studio: Open, studio_root: Path) -> None:
    page = open_studio(studio_root, PacedProvider(ANSWERS[:3]), path="/?flow=weekly_brief")
    start_run(page)
    result = page.get_by_role("region", name="Result")
    result.get_by_role("button", name="Show Brief writer").click()
    settings = page.get_by_role("complementary", name="Inspector")
    expect(settings.get_by_role("heading", name="Brief writer")).to_be_visible()


def test_unsaved_changes_are_saved_before_a_run(open_studio: Open, studio_root: Path) -> None:
    page = open_studio(studio_root, path="/?flow=weekly_brief")
    step(page, "Approve").click()
    settings = page.get_by_role("complementary", name="Inspector")
    settings.get_by_label("Message", exact=True).fill("Send it?")
    run = page.get_by_role("banner").get_by_role("button", name="Run")
    expect(run).to_be_disabled()
    expect(page.get_by_role("region", name="Run")).to_contain_text("Save your changes to run them")
    page.keyboard.press("Control+s")
    expect(run).to_be_enabled()
