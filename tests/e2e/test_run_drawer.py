"""The run drawer: the saffron thread travels, and stands still for reduced motion."""

from __future__ import annotations

import dataclasses
import sqlite3
import time
from contextlib import closing
from pathlib import Path
from typing import Any

import pytest
from playwright.sync_api import expect

from tests.e2e.conftest import Open, PacedProvider, step
from tests.e2e.test_screens import ANSWERS, shoot, start_run
from texoflow.runtime.checkpoints import RunRecord, SqliteStore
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


ELSEWHERE = "Interrupted, or running in another program"


def left_running(root: Path) -> None:
    """A run whose program is gone, as a crash leaves it in the history."""
    (root / ".texo").mkdir(exist_ok=True)
    now = time.time() - 86_400
    SqliteStore(root / ".texo" / "runs.sqlite").start(
        RunRecord(
            "ab" * 8, "weekly_brief", "f", "running", {"topic": "x"}, started=now, updated=now
        )
    )


def test_a_run_left_running_does_not_block_the_next(open_studio: Open, studio_root: Path) -> None:
    left_running(studio_root)
    page = open_studio(studio_root, PacedProvider(ANSWERS), path="/?flow=weekly_brief")
    drawer = page.get_by_role("region", name="Run", exact=True)
    expect(drawer.locator(".drawer-head")).to_contain_text(ELSEWHERE)
    start_run(page)
    expect(page.get_by_text("Waiting for approval", exact=True)).to_be_visible()


@pytest.mark.parametrize("scheme", ["light", "dark"])
def test_an_interrupted_run_goes_on(open_studio: Open, studio_root: Path, scheme: str) -> None:
    provider = PacedProvider(ANSWERS)
    page = open_studio(studio_root, provider, path="/?flow=weekly_brief", scheme=scheme)
    provider.hold_at = 3
    start_run(page)
    expect(step(page, "Brief writer, Agent, running")).to_be_visible()
    page.get_by_role("banner").get_by_role("button", name="Stop").click()
    expect(page.get_by_text("Run failed", exact=True)).to_be_visible()

    # As if its program had crashed just now: the server cannot tell yet that nobody runs it.
    store = SqliteStore(studio_root / ".texo" / "runs.sqlite")
    store.update(dataclasses.replace(store.recent()[0], status="running", error=None))
    page.reload()
    page.get_by_role("button", name="Show run details").click()
    result = page.get_by_role("region", name="Result")
    expect(page.locator(".drawer-head")).to_contain_text(ELSEWHERE)
    shoot(page, "34-interrupted", scheme)
    open_studio.requests_may_fail = True
    result.get_by_role("button", name="Continue").click()
    expect(result.get_by_role("alert")).to_contain_text("10 minutes after its last step")

    # Ten minutes later it goes on from the step that did not finish.
    with closing(sqlite3.connect(studio_root / ".texo" / "runs.sqlite")) as history, history:
        history.execute("UPDATE runs SET updated = updated - 700")
    provider.hold_at = None
    result.get_by_role("button", name="Continue").click()
    expect(page.get_by_text("Waiting for approval", exact=True)).to_be_visible()
    assert len(provider.calls) == 4


def test_a_failed_run_goes_on(open_studio: Open, studio_root: Path) -> None:
    provider = PacedProvider(ANSWERS)
    provider.hold_at = 3
    page = open_studio(studio_root, provider, path="/?flow=weekly_brief")
    start_run(page)
    expect(step(page, "Brief writer, Agent, running")).to_be_visible()
    page.get_by_role("banner").get_by_role("button", name="Stop").click()
    provider.hold_at = None
    page.get_by_role("button", name="Continue").click()
    expect(page.get_by_text("Waiting for approval", exact=True)).to_be_visible()
    # A run that waits or has ended well has nothing to go on with.
    expect(page.get_by_role("button", name="Continue")).to_have_count(0)


def test_a_run_of_an_older_version_does_not_come_back(open_studio: Open, studio_root: Path) -> None:
    page = open_studio(studio_root, PacedProvider(ANSWERS * 2), path="/?flow=weekly_brief")
    waiting = page.get_by_text("Waiting for approval", exact=True)
    start_run(page)
    expect(waiting).to_be_visible()
    path = studio_root / "workflows" / "weekly_brief.flow.yaml"
    text = path.read_text("utf-8")
    path.write_text(text.replace("Send this brief to the team?", "Send it?"), "utf-8")
    shown = step(page, "Approve")
    shown.click()
    settings = page.get_by_role("complementary", name="Inspector")
    expect(settings.get_by_label("Message", exact=True)).to_have_value("Send it?")

    # It is still the latest run, so a reload shows it.
    page.reload()
    expect(waiting).to_be_visible()
    # Once another one has finished, it is not: nobody could answer it.
    start_run(page)
    asked = page.get_by_role("group", name="Approval: Approve")
    expect(asked).to_contain_text("Send it?")
    asked.get_by_role("button", name="Approve", exact=True).click()
    expect(page.get_by_text("Run finished", exact=True)).to_be_visible()
    page.reload()
    expect(page.get_by_text("Nothing has run yet")).to_be_visible()
    page.wait_for_load_state("networkidle")
    expect(waiting).to_have_count(0)


def test_a_text_that_is_there_already_can_be_sent(open_studio: Open, studio_root: Path) -> None:
    (studio_root / "workflows" / "greet.flow.yaml").write_text(
        "version: 1\nname: greet\ninputs: {greeting: {default: hello}}\n"
        "nodes: {say: {type: transform, input: $inputs.greeting, template: hi}}\n",
        "utf-8",
    )
    page = open_studio(studio_root, path="/?flow=greet")
    page.get_by_role("button", name="Show run details").click()
    # An input without a type takes any JSON value, so its text is written as JSON too.
    expect(page.get_by_label("Greeting")).to_have_value('"hello"')
    page.get_by_role("region", name="Inputs").get_by_role("button", name="Run").click()
    expect(page.get_by_text("Run finished", exact=True)).to_be_visible()
    sent = SqliteStore(studio_root / ".texo" / "runs.sqlite").recent()[0].inputs
    assert sent == {"greeting": "hello"}


NUMBERS = """version: 1
name: numbers
inputs:
  order: {type: integer}
  note: {type: string}
nodes:
  start: {type: input}
  write: {type: transform, input: $inputs.order, template: hi}
edges: [[start, write]]
"""


def test_typed_inputs_stay_and_are_sent_as_they_are(open_studio: Open, studio_root: Path) -> None:
    (studio_root / "workflows" / "numbers.flow.yaml").write_text(NUMBERS, "utf-8")
    page = open_studio(studio_root, path="/?flow=numbers")
    page.get_by_role("button", name="Show run details").click()
    order, note = page.get_by_label("Order"), page.get_by_label("Note")
    order.fill("1234567890123456789")
    note.fill("a long note")
    page.get_by_role("button", name="Hide run details").click()
    expect(order).to_be_hidden()
    page.get_by_role("button", name="Show run details").click()
    expect(note).to_have_value("a long note")

    # A browser would send 1234567890123456800.
    run = page.get_by_role("region", name="Inputs").get_by_role("button", name="Run")
    run.click()
    expect(order).to_be_focused()
    expect(order).to_have_accessible_description(
        "This whole number is too large to keep exact. The largest is 9,007,199,254,740,991."
    )
    order.fill("9007199254740991")
    run.click()
    expect(page.get_by_text("Run finished", exact=True)).to_be_visible()
    sent = SqliteStore(studio_root / ".texo" / "runs.sqlite").recent()[0].inputs
    assert sent == {"order": 9007199254740991, "note": "a long note"}
