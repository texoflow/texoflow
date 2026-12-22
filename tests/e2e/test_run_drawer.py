"""The run drawer (PLAN E-7): the saffron thread travels, and stands still for reduced motion."""

from __future__ import annotations

from pathlib import Path
from typing import Any

import pytest
from playwright.sync_api import expect

from tests.e2e.conftest import Open, PacedProvider, step
from tests.e2e.test_screens import ANSWERS, start_run


@pytest.mark.parametrize(
    ("motion", "animation"), [("no-preference", "thread-travel"), ("reduce", "none")]
)
def test_the_live_thread_follows_the_motion_setting(
    open_studio: Open, studio_root: Path, motion: Any, animation: str
) -> None:
    provider = PacedProvider(ANSWERS)
    provider.hold_at = 1  # the market researcher keeps working until the test ends
    page = open_studio(studio_root, provider, path="/?flow=weekly_brief")
    page.emulate_media(reduced_motion=motion)
    start_run(page)
    expect(step(page, "Market researcher, Agent, running")).to_be_visible()
    travel = page.locator(".thread-travel").first
    expect(travel).to_be_attached()
    assert travel.evaluate("p => getComputedStyle(p).animationName") == animation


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
