"""Typed edges (PLAN E-6): the editor refuses a join that `run()` would refuse, and says why."""

from __future__ import annotations

import re
from pathlib import Path

from playwright.sync_api import Page, expect

from tests.e2e.conftest import Open, join, step
from texoflow.spec.yamlio import load_flow

COUNTER = """\
version: 1
id: counter
name: Counter
description: Counts how often each claim appears.
task: Count the claims.
model: fast
input_schema:
  count: {type: integer}
"""

EDITOR = """\
version: 1
id: editor
name: Editor
description: Tightens a text.
task: Cut every sentence that says nothing.
model: fast
input_schema:
  text: {type: string}
"""


def add_agent(page: Page, name: str) -> None:
    page.get_by_label("Library").get_by_role("button", name=f"Add {name} to the workflow").click()
    expect(step(page, name)).to_be_visible()


def said(page: Page, text: str) -> None:
    expect(page.get_by_role("status").filter(has_text=text)).to_have_count(1)


def refused(page: Page, *texts: str) -> None:
    """A refused join is shown beside the canvas, where the person was looking."""
    notice = page.get_by_role("alert").filter(has_text=texts[0])
    for text in texts:
        expect(notice).to_contain_text(text)


def test_a_join_with_the_wrong_type_is_refused(open_studio: Open, studio_root: Path) -> None:
    (studio_root / "agents" / "counter.agent.yaml").write_text(COUNTER, "utf-8")
    page = open_studio(studio_root, path="/?flow=weekly_brief")
    add_agent(page, "Counter")

    # Counter asks for a whole number; Brief writer gives text. run() would refuse this.
    join(page, "write", "counter")
    refused(page, "Could not join Brief writer and Counter.", "expects integer")
    expect(page.get_by_label("Thread from Brief writer to Counter")).to_have_count(0)


def test_a_join_that_fits_maps_the_fields_by_name(open_studio: Open, studio_root: Path) -> None:
    (studio_root / "agents" / "editor.agent.yaml").write_text(EDITOR, "utf-8")
    page = open_studio(studio_root, path="/?flow=weekly_brief")
    add_agent(page, "Editor")
    join(page, "write", "editor")
    said(page, "Joined Brief writer and Editor.")
    expect(page.get_by_label("Thread from Brief writer to Editor")).to_have_count(1)

    page.keyboard.press("Control+s")
    expect(page.get_by_role("button", name="Saved")).to_be_visible()
    flow = load_flow(studio_root / "workflows" / "weekly_brief.flow.yaml").model
    assert flow.nodes["editor"].input == {"text": "$write.text"}
    assert ("write", "editor") in flow.edges


def test_a_loop_is_refused(open_studio: Open, studio_root: Path) -> None:
    page = open_studio(studio_root, path="/?flow=weekly_brief")
    join(page, "approve", "plan")
    refused(page, "Could not join Approve and Plan.", "These steps would run in a circle")
    page.get_by_role("alert").get_by_role("button", name="Close").click()
    expect(page.get_by_role("alert").filter(has_text="Could not join")).to_have_count(0)
    expect(page.get_by_label(re.compile("^Thread from Approve"))).to_have_count(0)
