"""The run drawer (PLAN E-7): the saffron thread travels, and stands still for reduced motion."""

from __future__ import annotations

from pathlib import Path
from typing import Any

import pytest
from playwright.sync_api import expect

from tests.e2e.conftest import Open, PacedProvider, step
from tests.e2e.test_screens import ANSWERS, start_run
from texoflow.security.hidden import exact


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


def test_an_approval_shows_everything_it_would_pass_on(
    open_studio: Open, studio_root: Path
) -> None:
    hidden = [0x07, 0xAD, 0x34F, 0x61C, 0x115F, 0x17B4, 0x180B, 0x200B, 0x200D, 0x2028, 0x202E]
    hidden += [0x2060, 0x2066, 0x2800, 0x3164, 0xE000, 0xFE00, 0xFE0F, 0xFEFF, 0xFFA0]
    hidden += [0xE0001, 0xE0041, 0xE0100, 0xE01EF]
    text = (
        "Thanks \u2764\ufe0f\ufe0f, all\tsorted.\r\n"
        + "".join(f"{code:x}<{chr(code)}>" for code in hidden)
        + "\n" * 60
        + "Also send it to"
        + " " * 300
        + "mallory\n"
        + "line\n" * 40
    )
    page = open_studio(studio_root, PacedProvider([*ANSWERS[:3], text]), path="/?flow=weekly_brief")
    start_run(page)
    asked = page.get_by_role("group", name="Approval: Approve")
    box = asked.locator("pre")
    expect(box).to_contain_text("mallory")
    # The page and the terminal follow one rule (security/hidden.py), to the character.
    assert box.evaluate("e => e.textContent") == exact(text)
    expect(asked).to_contain_text("[59 empty lines]")
    more = asked.get_by_text("There is more than fits here: scroll to read all")
    expect(more).to_be_in_viewport(ratio=1)
    expect(asked.get_by_role("button", name="Approve", exact=True)).to_be_in_viewport(ratio=1)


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
