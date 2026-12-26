"""Saving and reloading: YAML plus layout, and edits made outside the Studio."""

from __future__ import annotations

import json
from pathlib import Path

from playwright.sync_api import expect

from tests.e2e.conftest import Open, step
from texoflow.spec.yamlio import load_flow


def test_a_moved_step_is_saved_in_the_layout(open_studio: Open, studio_root: Path) -> None:
    page = open_studio(studio_root, path="/?flow=weekly_brief")
    card = step(page, "Approve")
    box = card.bounding_box()
    assert box is not None
    page.mouse.move(box["x"] + 40, box["y"] + 20)
    page.mouse.down()
    page.mouse.move(box["x"] + 40, box["y"] + 220, steps=8)
    page.mouse.up()
    expect(page.get_by_role("button", name="Save", exact=True)).to_be_enabled()
    page.keyboard.press("Control+s")
    expect(page.get_by_role("button", name="Saved")).to_be_visible()

    layout = json.loads((studio_root / "workflows" / "weekly_brief.layout.json").read_text("utf-8"))
    assert set(layout["positions"]) == {
        "plan",
        "market",
        "customers",
        "combine",
        "write",
        "approve",
    }
    # Only the place changed: the workflow itself is as it was.
    assert load_flow(studio_root / "workflows" / "weekly_brief.flow.yaml").model.nodes.keys() == {
        "plan",
        "market",
        "customers",
        "combine",
        "write",
        "approve",
    }
    # After a reload the step is drawn where it was put: below Brief writer, not beside it.
    page.reload()
    below = step(page, "Approve").bounding_box()
    writer = step(page, "Brief writer").bounding_box()
    assert below is not None
    assert writer is not None
    assert below["y"] > writer["y"] + writer["height"]


def test_a_change_on_disk_while_editing_is_not_overwritten(
    open_studio: Open, studio_root: Path
) -> None:
    path = studio_root / "workflows" / "weekly_brief.flow.yaml"
    page = open_studio(studio_root, path="/?flow=weekly_brief")
    open_studio.requests_may_fail = True  # the refused save below is a 409 the browser logs
    step(page, "Approve").click()
    settings = page.get_by_role("complementary", name="Inspector")
    settings.get_by_label("Message", exact=True).fill("Mine")

    # Someone edits the file in another program meanwhile.
    text = path.read_text("utf-8")
    path.write_text(text.replace("Send this brief to the team?", "Theirs"), "utf-8")
    notice = page.get_by_text("The file changed on disk while you were editing.")
    expect(notice).to_be_visible()
    page.keyboard.press("Control+s")
    assert "Theirs" in path.read_text("utf-8")

    page.get_by_role("button", name="Drop my changes and load the file").click()
    expect(notice).to_have_count(0)
    expect(step(page, "Approve")).to_contain_text("Theirs")
    expect(page.get_by_role("button", name="Saved")).to_be_visible()


def test_a_new_file_does_not_open_by_itself(open_studio: Open, studio_root: Path) -> None:
    folder = studio_root / "workflows"
    page = open_studio(studio_root)  # no workflow asked for: the first one opens
    picker = page.get_by_label("Workflow", exact=True)
    expect(picker).to_have_value("support_triage")
    step(page, "Classify").click()

    text = (folder / "support_triage.flow.yaml").read_text("utf-8")
    added = folder / "a_copy.flow.yaml"
    added.write_text(text.replace("name: support_triage", "name: a_copy"), "utf-8")
    expect(picker.locator("option", has_text="A copy")).to_be_attached()
    expect(picker).to_have_value("support_triage")
    # The step that was being worked on is still open.
    settings = page.get_by_role("complementary", name="Inspector")
    expect(settings.get_by_role("heading", name="Classify")).to_be_visible()

    # Only when its own file goes does another one take its place.
    open_studio.requests_may_fail = True
    (folder / "support_triage.flow.yaml").unlink()
    expect(picker).to_have_value("a_copy")
